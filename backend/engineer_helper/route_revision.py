"""Local revisions of one process draft. No model or catalog calls."""

from copy import deepcopy
from datetime import datetime, timezone

from .plant_resources import check_text
from .process_audit import route_gaps
from .process_draft import KINDS, NITRIDING_STEP, SURFACE_REMOVAL
from .revision_time import recalculate_revision, remap_calculation, same_steps
from .route_totals import finalize


def required(value, label, limit=500):
    text = check_text(value, limit)
    if not text:
        raise ValueError(f"{label} — укажите от 1 до {limit} знаков.")
    return text


def rows(value, label, limit):
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise ValueError(f"{label} — требуется от 1 до {limit} записей.")
    return value


def read_setups(raw):
    setups = []
    for item in rows(raw, "Установы", 20):
        transitions = [
            required(step, "Переход", 1000)
            for step in rows(item["transitions"], "Переходы", 40)
        ]
        setups.append(
            {
                "name": required(item["name"], "Установ", 200),
                "transitions": transitions,
            }
        )
    return setups


def editable_operation(operation):
    default = [{"name": "Установ 1", "transitions": [operation["action"]]}]
    return {
        "original": operation["number"],
        "kind": operation["kind"],
        "title": operation["title"],
        "setups": operation.get("setups", default),
        "surface_ids": operation.get("surface_ids", []),
        "machines": operation.get("machines", []),
        "tools": operation.get("tools", []),
        "machine_note": operation.get("machine_note", ""),
        "tool_note": operation.get("tool_note", ""),
    }


def selection(values, allowed, label):
    if not isinstance(values, list) or any(
        not isinstance(key, str) or key not in allowed for key in values
    ):
        raise ValueError(f"{label} — проверьте привязку к операции.")
    return list(dict.fromkeys(values))


def read_edit(row, previous, surfaces):
    kind = row["kind"]
    if kind not in KINDS:
        raise ValueError("Выберите вид операции.")
    edit = {
        "original": row.get("original"),
        "kind": kind,
        "title": required(row["title"], "Название", 140),
        "setups": read_setups(row["setups"]),
        "surface_ids": selection(row["surface_ids"], surfaces, "Поверхность"),
    }
    for field in ("machine_note", "tool_note"):
        text = row.get(field, "")
        edit[field] = required(text, "Ресурс") if text else ""
    for field, source_type in (("machines", "pdf"), ("tools", "xlsx")):
        allowed = {
            item["id"]
            for item in previous.get("sources", [])
            if item["kind"] == source_type
        }
        edit[field] = selection(row.get(field, []), allowed, "Ресурс")
    return edit


def remap_sources(operation):
    ids = {}
    for index, item in enumerate(operation["sources"], 1):
        key = f"{operation['number']}/S{index}"
        ids[item["id"]] = key
        item["id"] = key
    for field in ("machines", "tools"):
        operation[field] = [ids[key] for key in operation[field]]
    remap_calculation(operation, ids)
    assessment = operation.get("feasibility")
    if assessment:
        assessment["alternatives"] = [
            ids[key] for key in assessment["alternatives"] if key in ids
        ]


def refresh_links(draft, renumber):
    operations = draft["operations"]
    surfaces = draft.get("surfaces", [])
    for surface in surfaces:
        surface["operation_numbers"] = [
            op["number"]
            for op in operations
            if surface["id"] in op["surface_ids"]
        ]
    findings = []
    for issue in draft.get("findings", []):
        if issue["source"] == "route":
            continue
        issue["operation_numbers"] = [
            renumber[key]
            for key in issue["operation_numbers"]
            if key in renumber
        ]
        if issue["source"] == "drawing":
            issue["operation_numbers"] = [
                op["number"]
                for op in operations
                if set(op["surface_ids"]).intersection(issue["surface_ids"])
            ]
        findings.append(issue)

    nitriding = set()
    for op in operations:
        if op["kind"] == "heat_treatment" and NITRIDING_STEP.search(
            op["action"]
        ):
            nitriding.add(op["number"])
        elif nitriding and op["kind"] in SURFACE_REMOVAL:
            op.setdefault(
                "hold", "Сверить остаточный слой после азотирования."
            )
    findings.extend(
        route_gaps(surfaces, operations, nitriding_numbers=nitriding)
    )
    draft["findings"] = findings
    draft["audit_status"] = "partial"
    draft["sequence_check"] = (
        ""
        if operations[-1]["kind"] == "inspection"
        else "В конце маршрута отсутствует контрольная операция."
    )


def revision_event(payload, action):
    return {
        "action": action,
        "author": required(payload.get("author"), "Технолог", 120),
        "note": required(payload.get("note"), "Основание", 600),
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def assign_inventory(row, previous, inventory):
    source = row.get("inventory_source")
    if not source:
        return previous
    item = next(
        (item for item in inventory or () if item["source"] == source),
        None,
    )
    if not item or item["quantity"] <= 0:
        raise ValueError("Позиция недоступна. Повторите поиск на складе.")
    sources = list(previous.get("sources", []))
    sources.append({"kind": "xlsx", "id": "inventory", **item})
    return {**previous, "sources": sources}


def revise_route(payload, *, book=None, inventory=None):
    draft = deepcopy(payload["draft"])
    event = revision_event(payload, "Правка маршрута")
    blank = required(payload.get("blank"), "Заготовка", 600)
    originals = {op["number"]: op for op in draft["operations"]}
    surfaces = {row["id"]: row for row in draft.get("surfaces", [])}
    renumber = {}
    operations = []
    affected = blank != draft.get("blank", "")
    new_chain = affected
    event["before"] = {
        "blank": draft.get("blank", ""),
        "operations": [editable_operation(op) for op in originals.values()],
    }
    for index, row in enumerate(
        rows(payload["operations"], "Операции", 60), 1
    ):
        key = row.get("original")
        if key is not None and (key not in originals or key in renumber):
            raise ValueError("Неизвестная или повторная операция.")
        previous = originals.get(key, {})
        resources = assign_inventory(row, previous, inventory)
        edit = read_edit(row, resources, surfaces)
        number = f"{index * 5:03}"
        if key:
            renumber[key] = number
        changed = not previous or edit != editable_operation(previous)
        affected = affected or changed or key != number
        operation = {
            "checks": [],
            "drawing_refs": [],
            "sources": [],
            "queries": [],
            **resources,
            **edit,
            "number": number,
        }
        operation.pop("original")
        if not same_steps(previous, operation):
            new_chain = True
            operation["action"] = " ".join(
                step
                for setup in edit["setups"]
                for step in setup["transitions"]
            )
            operation["drawing_refs"] = list(
                dict.fromkeys(
                    ref
                    for identity in edit["surface_ids"]
                    for ref in surfaces[identity]["dimension_refs"]
                )
            )
        if affected:
            operation.pop("time_decision", None)
            new_chain = new_chain or key != number
            recalculate_revision(
                previous,
                operation,
                new_chain=new_chain,
                book=book,
                stock=draft.get("stock")
                if blank == draft.get("blank")
                else None,
            )
            operation.pop("feasibility", None)
            operation["needs_review"] = True
        remap_sources(operation)
        operations.append(operation)
    if not affected and len(operations) == len(originals):
        raise ValueError("Маршрут не изменился.")
    if blank != draft.get("blank", ""):
        draft["stock"] = {
            "status": "incomplete",
            "missing": ["Перепроверить изменённую заготовку"],
        }
    draft.update(
        operations=operations, blank=blank, status="draft", edited=True
    )
    if approval := draft.pop("approval", None):
        event["withdrawn_approval"] = approval
    refresh_links(draft, renumber)
    event["after"] = {
        "blank": blank,
        "operations": [editable_operation(op) for op in operations],
    }
    draft.setdefault("history", []).append(event)
    return finalize(draft)
