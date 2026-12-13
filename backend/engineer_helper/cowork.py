from typing import Literal

from mcp.types import ToolAnnotations

from . import cowork_store as ledger
from .plant_catalog import operation_resources, resource_id
from .rules import round_stock_check
from .thread_labels import normalize_thread_text, thread_callout
from .work import encoded, timestamp


def register(server, account, store, docs, catalog, origin):
    def asset_id(machine):
        if machine.get("inventory_number"):
            return resource_id("unit", machine["inventory_number"].casefold())
        return resource_id(
            "group", machine["shop"].casefold(), machine["model"].casefold()
        )

    def machine_view(db, machine):
        asset = asset_id(machine)
        revision, updates = ledger.effective(db, asset)
        source = machine["source"]
        url = next(
            (
                f"{origin}/api/plant-document?id={key}#page={source['page']}"
                for key, path in docs.paths.items()
                if path.name == source["document"]
            ),
            None,
        )
        return {
            **machine,
            "asset": asset,
            "scope": "unit" if machine.get("inventory_number") else "group",
            "revision": revision,
            "availability": "unknown",
            "url": url,
            **{field: entry["value"] for field, entry in updates.items()},
            "confirmed_changes": updates,
        }

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    )
    def find_works(title: str) -> list:
        """Найти доступные работы по части названия."""
        return [
            w
            for w in store.list(account(), "")
            if title.casefold() in w["title"].casefold()
        ]

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    )
    def read_callouts(work_id: str, version: int, query: str = "") -> dict:
        """Прочитать размеры и ID привязок выбранной версии."""
        data = store.get(account(), work_id, version)
        rows = data["snapshot"]["card"]["dimensions"]
        query = normalize_thread_text(query).strip()
        return {
            "page": data["work"]["page"],
            "version": version,
            "dimensions": [
                r for r in rows if query in normalize_thread_text(r["raw"])
            ],
        }

    def dimension(snapshot, region):
        rows = [
            r
            for r in snapshot["card"]["dimensions"]
            if r.get("region") == region and region
        ]
        if len(rows) != 1:
            raise ValueError("Уточните однозначную выноску и версию работы.")
        return rows[0]

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    )
    def readiness(work_id: str, version: int) -> dict:
        """Проверки исходных данных для маршрута и выбранной операции."""
        data = store.get(account(), work_id, version)
        snapshot = data["snapshot"]
        card = snapshot["card"]
        findings = []

        def issue(source, decision, question, region=None):
            findings.append(
                {
                    "source": source,
                    "decision": decision,
                    "question": question,
                    "region": region,
                    "page": data["work"]["page"],
                }
            )

        for row in card["dimensions"]:
            if (
                not row.get("feature")
                or not row.get("region")
                or row.get("text_status") == "needs_review"
                or "проверить" in str(row.get("feature", "")).lower()
                or row.get("confidence") == "low"
                or "свер" in str(row.get("feature", "")).lower()
            ):
                issue(
                    row["raw"],
                    "Выбор обрабатываемой поверхности",
                    "С каким элементом чертежа связана подпись и верно ли она прочитана?",
                    row.get("region"),
                )
        for note in card.get("review", []):
            issue("Замечание карточки", "Подготовка маршрута", note)
        inputs = {
            "Марка материала": card["title"].get("material_grade"),
            "Заготовка": card.get("stock"),
        }
        for key, value in inputs.items():
            if not value or isinstance(value, dict) and not value.get("raw"):
                issue(
                    key,
                    "Выбор заготовки и режима",
                    "Какое значение указано в чертеже?",
                )
        check = snapshot.get("stock_check") or round_stock_check(card)
        if (
            isinstance(check, dict)
            and check.get("message")
            and check.get("status") != "not_applicable"
        ):
            issue(
                "Проверка заготовки",
                "Выбор припуска",
                check["message"],
                next(iter(check.get("evidence", [])), None),
            )
        op = snapshot.get("operation") or {}
        for missing in op.get("missing", []):
            issue(
                "Карточка операции",
                "Подготовка переходов",
                missing,
                (op.get("dimension") or {}).get("region"),
            )
        return {
            "findings": findings,
            "checked": snapshot.get("review_state", {}),
            "operation_stale": snapshot.get("operation_stale", False),
        }

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    )
    def find_equipment(query: str) -> list:
        """Найти записи по модели, участку или инвентарному номеру."""
        with store.connect() as db:
            return [
                machine_view(db, m)
                for m in catalog.machines or ()
                if query.casefold()
                in " ".join(
                    (m["model"], m["shop"], m.get("inventory_number", ""))
                ).casefold()
            ]

    def resources(db, snapshot, region):
        row = dimension(snapshot, region)
        if not thread_callout(row["raw"]):
            return {
                "raw": row["raw"],
                "feature": row.get("feature"),
                "region": region,
                "machines": [],
                "tools": [],
                "checks": [
                    "Какой переход и оборудование инженер выбрал для этой поверхности?"
                ],
            }
        result = operation_resources(row, catalog)
        result["machines"] = [machine_view(db, m) for m in result["machines"]]
        for tool in result["tools"]:
            tool["url"] = (
                f"{origin}/api/plant-inventory?id={tool['source']['file_id']}"
            )
        return result

    def current_card_operation(snapshot, region):
        operation = snapshot.get("operation") or {}
        callout = operation.get("dimension") or {}
        if callout.get("region") == region and not snapshot.get(
            "operation_stale"
        ):
            return operation
        return {}

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    )
    def find_resources(work_id: str, version: int, region: str) -> dict:
        """Получить кандидатов, источники и ранее сохранённый выбор по выноске."""
        data = store.get(account(), work_id, version)
        with store.connect() as db:
            saved = data["cowork_operations"].get(region)
            return {
                **resources(db, data["snapshot"], region),
                "saved": saved,
                "card_operation": current_card_operation(
                    data["snapshot"], region
                )
                or None,
            }

    @server.tool(
        annotations=ToolAnnotations(
            destructiveHint=False, idempotentHint=True, openWorldHint=False
        )
    )
    def save_operation(
        work_id: str,
        revision: int,
        region: str,
        request_id: str,
        proposal: str = "",
        asset: str = "",
        tool_id: str = "",
    ) -> dict:
        """Явно сохранить предложение либо выбранные ресурсы в карточке."""
        actor = account()
        args = [work_id, revision, region, proposal, asset, tool_id]
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            work = store.record(db, actor, work_id)

            def apply():
                store.check_change(actor, work, "save", revision)
                version = work["version"]
                snapshot = store.version(db, work_id, version)
                available = resources(db, snapshot, region)
                if len(proposal) > 8000 or not any(
                    (proposal.strip(), asset, tool_id)
                ):
                    raise ValueError(
                        "Укажите выбор или текст операции до 8000 знаков."
                    )
                prev = ledger.operations(db, work_id, version).get(region, {})
                machine = next(
                    (m for m in available["machines"] if m["asset"] == asset),
                    None,
                )
                tool = next(
                    (t for t in available["tools"] if t["id"] == tool_id), None
                )
                if (
                    asset
                    and (not machine or machine["availability"] == "repair")
                    or tool_id
                    and not tool
                ):
                    raise ValueError(
                        "Проверьте доступность и выбранные ресурсы."
                    )
                card_operation = current_card_operation(snapshot, region)
                if (
                    not machine
                    and not prev.get("machine")
                    and card_operation.get("machine")
                ):
                    chosen = card_operation["machine"]
                    machine = next(
                        (
                            item
                            for item in available["machines"]
                            if item["id"] == chosen.get("id")
                        ),
                        chosen,
                    )
                if (
                    not tool
                    and not prev.get("tool")
                    and card_operation.get("tool")
                ):
                    chosen = card_operation["tool"]
                    tool = next(
                        (
                            item
                            for item in available["tools"]
                            if item["id"] == chosen.get("id")
                        ),
                        chosen,
                    )
                value = {
                    "raw": available["raw"],
                    "region": region,
                    "source_version": version
                    if proposal.strip()
                    else prev.get("source_version", version),
                    "author": actor.payload()
                    if proposal.strip()
                    else prev.get("author", actor.payload()),
                    "proposal": proposal.strip() or prev.get("proposal", ""),
                    "machine": machine or prev.get("machine"),
                    "tool": tool or prev.get("tool"),
                }
                db.execute(
                    "INSERT INTO versions VALUES(?,?,?)",
                    (work_id, version + 1, encoded(snapshot)),
                )
                ledger.carry_operations(
                    db,
                    work_id,
                    version + 1,
                    snapshot,
                    snapshot,
                    replace=region,
                )
                db.execute(
                    "INSERT INTO cowork_operation VALUES(?,?,?,?)",
                    (work_id, version + 1, region, encoded(value)),
                )
                at = timestamp()
                db.execute(
                    "UPDATE work SET version=version+1,revision=revision+1,updated_at=? WHERE id=?",
                    (at, work_id),
                )
                store.event(
                    db,
                    work_id,
                    version + 1,
                    "save",
                    actor,
                    at,
                    comment="Предложение GigaCowork · " + available["raw"],
                    reference={"version": version + 1, "region": region},
                )
                return {"version": version + 1, "revision": revision + 1}

            return ledger.once(db, actor, request_id, args, apply)

    @server.tool(
        annotations=ToolAnnotations(
            destructiveHint=False, idempotentHint=True, openWorldHint=False
        )
    )
    def prepare_change(
        asset: str,
        revision: int,
        field: Literal["availability", "characteristic"],
        value: str,
        basis: str,
        source: str,
        request_id: str,
    ) -> dict:
        """Подготовить конкретное изменение и ссылку для подтверждения старшим."""
        actor = account()
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            machine = next(
                (
                    machine_view(db, m)
                    for m in catalog.machines or ()
                    if asset_id(m) == asset
                ),
                None,
            )
            if not machine or not all(
                v.strip() and len(v) <= 2000 for v in (value, basis, source)
            ):
                raise ValueError(
                    "Уточните оборудование, основание и источник."
                )
            if field == "availability" and (
                machine["scope"] != "unit"
                or value not in ("available", "repair")
            ):
                raise ValueError(
                    "Для available/repair необходим конкретный инвентарный объект."
                )
            data = {
                "model": machine["model"],
                "shop": machine["shop"],
                "inventory_number": machine.get("inventory_number"),
                "record": machine["source"],
                "field": field,
                "before": machine.get(field),
                "after": value,
                "basis": basis,
                "source": source,
            }
            result = ledger.once(
                db,
                actor,
                request_id,
                [asset, revision, field, value, basis, source],
                lambda: ledger.prepare(db, actor, asset, revision, data),
            )
            return {
                **result,
                "review_url": origin
                + "/cowork-review.html?id="
                + result["id"],
            }

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    )
    def affected_works(asset: str) -> dict:
        """Найти текущие операции с выбранным оборудованием и возможные старые совпадения."""
        actor = account()
        hits = []
        possible = []
        machine = next(
            (m for m in catalog.machines or () if asset_id(m) == asset), None
        )
        if not machine:
            raise ValueError("Уточните запись оборудования.")
        for work in store.list(actor, ""):
            data = store.get(actor, work["id"])
            snap = data["snapshot"]
            for region, op in data["cowork_operations"].items():
                if (op.get("machine") or {}).get("asset") == asset and any(
                    r.get("region") == region and r["raw"] == op["raw"]
                    for r in snap["card"]["dimensions"]
                ):
                    hits.append(
                        {
                            **data["work"],
                            "operation": op["raw"],
                            "region": region,
                            "reason": "Выбран ресурс " + asset,
                        }
                    )
            old = snap.get("operation") or {}
            selected = old.get("machine") or {}
            if selected.get("id") == machine["id"] and not snap.get(
                "operation_stale"
            ):
                hits.append(
                    {
                        **data["work"],
                        "operation": old.get("dimension"),
                        "reason": "Выбранная запись каталога совпадает по ID",
                    }
                )
            elif selected.get("model") == machine["model"]:
                possible.append(
                    {
                        **data["work"],
                        "operation": old.get("dimension"),
                        "reason": "Совпадение модели в прежней карточке",
                    }
                )
        return {"selected": hits, "possible": possible}
