"""Versioned engineer decisions and server-side replacement of selected cells."""

from copy import deepcopy
from datetime import datetime, timezone

from .knowledge_search import safe_hit
from .knowledge_tables import choose_cell, lookup_table
from .machining_time import calculate_operation
from .route_knowledge import (
    TARGETS,
    apply_choice,
    context_for,
    missing_targets,
)
from .route_totals import MEASURES, finalize, summarize, update_time


def revise_inputs(payload):
    revision = update_time(payload)
    if not revision.get("parameter_version"):
        return revision
    info = decision_info(
        {
            "author": payload.get("author") or "Технолог",
            "reason": payload.get("reason") or "Правка исходных параметров",
        }
    )
    return save_decision(
        payload["draft"], revision, payload["number"], "edit", info
    )


def find_operation(draft, number):
    for operation in draft["operations"]:
        if operation["number"] == number:
            return operation
    raise ValueError("Неизвестная операция")


def decision_info(payload):
    author = payload.get("author", "").strip()
    reason = payload.get("reason", "").strip()
    if not author or not reason or len(author) > 120 or len(reason) > 600:
        raise ValueError("Укажите автора и основание решения")
    return {
        "author": author,
        "reason": reason,
        "at": datetime.now(timezone.utc).isoformat(),
    }


def changes(before, after):
    return {
        key: {"before": before.get(key), "after": after.get(key)}
        for key in MEASURES
        if before.get(key) != after.get(key)
    }


def save_decision(original, revised, number, action, info):
    before = summarize(deepcopy(original))
    after = revised["standard"]
    event = {
        **info,
        "number": number,
        "action": action,
        "version": len(original.get("time_history", [])) + 1,
        "operations": {},
        "totals": changes(before["totals"], after["totals"]),
        "previous": {},
    }
    for old, new in zip(before["rows"], after["rows"], strict=True):
        key = old["number"]
        old_inputs = (
            find_operation(original, key).get("calculation", {}).get("fields")
        )
        operation = find_operation(revised, key)
        new_inputs = operation.get("calculation", {}).get("fields")
        if old_inputs != new_inputs or old != new or key == number:
            event["operations"][key] = changes(old, new)
            event["previous"][key] = old_inputs
            operation.pop("time_decision", None)
    if original.get("approval"):
        event["withdrawn_approval"] = original["approval"]
    revised.setdefault("time_history", []).append(event)
    return revised


def replaceable(fields):
    result = set(missing_targets(fields))
    for key in fields.get("source_inputs", {}):
        if key in TARGETS:
            result.add(key)
    return result


def candidates(store, operation, stock, target):
    if not store or target not in replaceable(
        operation["calculation"]["fields"]
    ):
        raise ValueError("Для этого параметра нельзя заменить источник")
    unit, _ = TARGETS[target]
    context = context_for(operation, stock)
    result = lookup_table(store, target, unit, context)
    return {
        key: [safe_hit(cell) for cell in result[key][:5]]
        for key in ("matches", "unknown", "rejected")
    }


def edition_changes(store, draft):
    if not store:
        raise ValueError("Справочники не подключены")
    current = {item["document_id"]: item for item in store.editions()}
    changes = []
    for operation in draft["operations"]:
        fields = operation.get("calculation", {}).get("fields", {})
        for key, parameter in fields.get("source_inputs", {}).items():
            saved = parameter["source"]
            original = store.fragment(saved["id"])
            active = current.get(original["document_id"])
            if active and active["id"] == original["revision"]:
                continue
            matches = []
            if active and key in TARGETS:
                options = candidates(
                    store, operation, draft.get("stock", {}), key
                )
                matches = [
                    hit
                    for hit in options["matches"]
                    if hit["revision"] == active["id"]
                ]
            changes.append(
                {
                    "number": operation["number"],
                    "parameter": key,
                    "old": safe_hit(original),
                    "matches": matches,
                    "edition": active["edition"] if active else None,
                }
            )
    return {"changes": changes}


def replace_source(store, operation, stock, payload):
    if not payload.get("id"):
        raise ValueError("Выберите применимую строку из выдачи")
    target = payload["parameter"]
    offered = candidates(store, operation, stock, target)
    unit, scope = TARGETS[target]
    selected = choose_cell(
        store,
        target,
        scope,
        unit,
        {"evidence_id": payload["id"]},
        [item["id"] for item in offered["matches"]],
        context_for(operation, stock),
    )
    fields = operation["calculation"]["fields"]
    old = fields.get("source_inputs", {}).get(target)
    if old:
        if old["source"]["id"] == payload["id"]:
            raise ValueError("Эта ячейка уже выбрана")
        if target == "setup_total":
            fields["setups"][0].pop(target, None)
        else:
            fields.pop(target, None)
            source = old["source"]
            text = f"{source['metadata']['title']} · {source['table']} · {source['row']}/{source['column']}"
            fields["piece_reference"] = (
                fields.get("piece_reference", "").replace(text, "").strip(" ·")
            )
    apply_choice(fields, selected)
    fields.pop("action_scenarios", None)
    operation["calculation"] = calculate_operation(fields)


def decide_time(payload, store=None):
    original = payload["draft"]
    if payload["action"] == "changes":
        return edition_changes(store, original)
    if (
        not original.get("parameter_version")
        or original.get("decisions_pending")
        or original.get("status") == "stale"
    ):
        raise ValueError("Требуется актуальный расчёт")
    draft = deepcopy(original)
    number = payload["number"]
    operation = find_operation(draft, number)
    action = payload["action"]
    stock = draft.get("stock", {})
    if action == "candidates":
        return candidates(store, operation, stock, payload["parameter"])
    info = decision_info(payload)
    if action == "source":
        replace_source(store, operation, stock, payload)
    elif action in {"accept", "reject"}:
        if (
            not operation.get("calculation", {})
            .get("fields", {})
            .get("scenario")
        ):
            raise ValueError("Не найден сценарий для решения")
        if action == "reject":
            operation.pop("calculation")
    else:
        raise ValueError("Неизвестное действие")
    draft.pop("approval", None)
    draft.update(status="draft", edited=True)
    save_decision(original, finalize(draft), number, action, info)
    operation["time_decision"] = {
        **info,
        "action": action,
        "version": len(draft["time_history"]),
    }
    return draft
