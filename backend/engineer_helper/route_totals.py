"""One source of truth for browser, export, revisions and acceptance."""

from copy import deepcopy
from math import fsum

from .machining_time import calculate_operation
from .time_coverage import CUTTING, input_steps, route_coverage

MEASURES = {"piece": "Тшт", "setup": "Тпз", "batch": "Партия", "unit": "Тшт-к"}


def selected(operation, field):
    return [
        item.get("name") or item.get("text") or item["id"]
        for item in operation.get("sources", [])
        if item["id"] in operation.get(field, [])
    ]


def time_row(operation, gaps):
    number = operation["number"]
    result = operation.get("calculation", {})
    fields = result.get("fields", {})
    values = {row["name"]: row["value"] for row in result.get("summary", [])}
    missing = list(dict.fromkeys(gaps.get(number, [])))
    warnings = []
    machines = selected(operation, "machines")
    tools = selected(operation, "tools")
    if operation.get("machine_note"):
        machines.append(operation["machine_note"])
    if operation.get("tool_note"):
        tools.append(operation["tool_note"])
    if operation["kind"] in CUTTING:
        if not machines:
            warnings.append("Назначить станок и проверить габариты")
        if not fields.get("limits", {}).get("rpm_steps"):
            warnings.append("Подтвердить доступные режимы по паспорту станка")
        for (i, j), step, _ in input_steps(result):
            if not step.get("resource", {}).get(
                "tool_id"
            ) and not operation.get("tool_note"):
                warnings.append(
                    f"{i + 1}.{j + 1} · подтвердить инструмент или закупку"
                )
    if fields.get("scenario"):
        warnings.append("Подтвердить допущения по режимам, времени и партии")
    status = (
        "incomplete" if missing else "estimate" if warnings else "calculated"
    )
    return {
        "number": number,
        "title": operation.get("title", operation["kind"]),
        "machines": machines,
        "tools": tools,
        "batch_size": fields.get("batch_size"),
        **{
            key: values.get(name) if not missing else None
            for key, name in MEASURES.items()
        },
        "status": status,
        "missing": missing,
        "warnings": warnings,
    }


def final_checks(draft):
    operations = draft["operations"]
    problems = list(draft.get("stock", {}).get("missing", []))
    if not draft.get("surfaces"):
        problems.append("Нет карты поверхностей")
    if not operations or operations[-1]["kind"] != "inspection":
        problems.append("Нужен окончательный контроль")
    if any(op["kind"] == "blank" for op in operations[1:]):
        problems.append("Проверить место заготовительной операции")
    if draft.get("audit_status") != "reviewed":
        problems.append("Завершить сверку чертежа")
    if draft.get("findings") or draft.get("decisions_pending"):
        problems.append("Разрешить замечания чертежа и повторить проверку")
    heat = set()
    for op in operations:
        ids = set(op.get("surface_ids", []))
        text = op.get("action", "").casefold()
        if op["kind"] == "heat_treatment" and "азотир" in text:
            heat.update(ids)
        if op["kind"] in CUTTING and ids.intersection(heat):
            problems.append(
                f"{op['number']} · проверить остаточную глубину слоя"
            )
    for surface in draft.get("surfaces", []):
        if surface.get("nitriding_refs") and surface["id"] not in heat:
            problems.append(f"{surface['id']} · не назначено азотирование")
        for ref in surface.get("requirement_refs", []):
            label = draft.get("evidence", {}).get(ref, {}).get("label", "")
            if "покрыт" in label.casefold() and not any(
                "покрыт" in op.get("action", "").casefold()
                and surface["id"] in op.get("surface_ids", [])
                for op in operations
            ):
                problems.append(
                    f"{surface['id']} · сверить применимость покрытия"
                )
    return list(dict.fromkeys(problems))


def summarize(draft):
    coverage = route_coverage(draft)
    rows = [
        time_row(op, coverage["times"]["gaps"]) for op in draft["operations"]
    ]
    problems = final_checks(draft)
    if coverage["allowances"]["gaps"]:
        problems.append("Не все цепочки размеров подтверждены")
    valid = [row for row in rows if row["status"] != "incomplete"]
    excluded = [row["number"] for row in rows if row["status"] == "incomplete"]
    batches = {float(row["batch_size"]) for row in valid}
    if len(batches) > 1:
        problems.append("Согласовать одинаковый размер партии")
    sums = {}
    for key in MEASURES:
        compatible = key not in {"batch", "unit"} or len(batches) == 1
        sums[key] = (
            fsum(row[key] for row in valid) if valid and compatible else None
        )
    estimate = any(row["status"] == "estimate" for row in valid)
    partial = bool(excluded or problems or not valid)
    return {
        "coverage": coverage,
        "rows": rows,
        "issues": problems,
        "excluded": excluded,
        "partial": partial,
        "estimate": estimate,
        "totals": sums,
        "batch_size": next(iter(batches)) if len(batches) == 1 else None,
        "source_count": sum(row["status"] == "calculated" for row in rows),
    }


def finalize(draft):
    for operation in draft["operations"]:
        operation.pop("explanation", None)
    draft["standard"] = summarize(draft)
    return draft


def check_table_edits(previous, fields):
    if not fields.get("scenario"):
        return
    message = (
        "Изменение затрагивает табличные значения. Очистите допущения "
        "и укажите собственные данные с основанием."
    )
    if previous.get("time_basis") or previous.get("norms"):
        for key in ("service_rest_percent", "auxiliary"):
            if previous.get(key) is not None and previous[key] != fields.get(
                key
            ):
                raise ValueError(message)
    for old, new in zip(previous.get("setups", []), fields["setups"]):
        for key in ("setup_total", "prepare"):
            if old.get(key) is not None and old[key] != new.get(key):
                raise ValueError(message)
        for original, revised in zip(old["transitions"], new["transitions"]):
            protected = set()
            if original.get("length_source"):
                protected.update(
                    ("method", "surface_id", "length", "length_source")
                )
            if original.get("mode_table") or original.get("mode_candidate"):
                protected.update(
                    (
                        "method",
                        "surface_id",
                        "before",
                        "after",
                        "passes",
                        "speed",
                        "feed",
                        "diameter",
                        "rpm_steps",
                        "rpm_limit",
                        "mode_table",
                        "mode_candidate",
                        "cut",
                        "turning_class",
                    )
                )
            if (
                previous.get("time_basis")
                and previous.get("auxiliary") is not None
            ):
                protected.update(
                    (
                        "method",
                        "after",
                        "length",
                        "passes",
                        "count",
                        "parallel",
                    )
                )
            for key in protected:
                if original.get(key) != revised.get(key):
                    raise ValueError(message)


def update_time(payload):
    draft = deepcopy(payload["draft"])
    operations = draft["operations"]
    operation = next(
        (op for op in operations if op["number"] == payload["number"]), None
    )
    if not operation:
        raise ValueError("Неизвестная операция")
    fields = payload["fields"]
    if [len(row["transitions"]) for row in operation["setups"]] != [
        len(row["transitions"]) for row in fields["setups"]
    ]:
        raise ValueError("Обновите состав переходов")
    previous = operation.get("calculation", {}).get("fields", {})
    check_table_edits(previous, fields)
    operation["calculation"] = calculate_operation(fields)
    if fields.get("batch_size") != previous.get("batch_size"):
        for other in operations:
            if other is operation or not other.get("calculation"):
                continue
            inputs = other["calculation"]["fields"]
            inputs["batch_size"] = fields.get("batch_size")
            inputs["batch_reference"] = fields.get("batch_reference", "")
            other["calculation"] = calculate_operation(inputs)
    draft.pop("approval", None)
    draft["status"] = "draft"
    draft["edited"] = True
    return finalize(draft)
