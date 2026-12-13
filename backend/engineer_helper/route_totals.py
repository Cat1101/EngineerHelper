"""One source of truth for browser, export, revisions and acceptance."""

from copy import deepcopy
from math import fsum

from .batch_setups import batch_checks
from .machining_time import calculate_operation
from .parameter_details import annotate_parameters, record_edits
from .parameters import MODES, permitted, status_of
from .time_coverage import CUTTING, input_steps, route_coverage
from .time_parameters import OUTPUTS, numeric, trace_operation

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
    warnings = batch_checks(fields)
    if operation.get("conditional_repairs"):
        warnings.append(
            "Заварка дефектов литья в Тшт не включена. При обнаружении дефектов "
            "требуется отдельная оценка ремонта."
        )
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


def traced_row(operation, row, evidence, version):
    if not operation.get("calculation"):
        row["states"] = {key: "incomplete" for key in MEASURES}
        return
    graph = trace_operation(operation, evidence, row["missing"])
    if version == 2:
        annotate_parameters(operation, graph, evidence)
    if operation["kind"] in CUTTING and any(
        not message.startswith("Подтвердить допущения")
        for message in row["warnings"]
    ):
        for key in ("main", "piece", "batch", "unit"):
            if graph[key]["status"] == "calculated":
                graph[key]["status"] = "estimate"
                graph[key]["verify"] = "Сверить станок и инструмент"
    row["states"] = {key: graph[key]["status"] for key in MEASURES}
    row["states"]["batch_size"] = graph["order.batch_size"]["status"]
    for metric in operation["calculation"]["summary"]:
        for key, label in OUTPUTS.items():
            if metric["name"] == label:
                metric["status"] = graph[key]["status"]
    row["status"] = status_of([graph[key] for key in MEASURES])
    for key in MEASURES:
        row[key] = (
            graph[key]["value"] if permitted(graph[key], "assistant") else None
        )
    for name, item in graph.items():
        if name in {
            "operation.service",
            "operation.rest",
            "operation.supplements",
        } and (
            operation["calculation"]["fields"].get("service_rest_percent")
            and item.get("origin") == "derived"
        ):
            continue
        for issue in item["issues"]:
            message = f"{name} · {issue}"
            if message not in row["missing"]:
                row["missing"].append(message)
    for target in operation["calculation"]["fields"].get(
        "blocked_by_source", []
    ):
        row["missing"].append(f"{target} · согласуйте выбор применимой карты")
    operation["calculation"]["status"] = row["status"]


def mode_totals(rows, mode, problems):
    values = {}
    coverage = {}
    excluded = {}
    for key in MEASURES:
        selected_rows = [
            row
            for row in rows
            if permitted({"status": row["states"][key]}, mode)
        ]
        if (
            key in {"batch", "unit"}
            and len({numeric(row["batch_size"]) for row in selected_rows}) > 1
        ):
            selected_rows = []
        values[key] = (
            fsum(row[key] for row in selected_rows) if selected_rows else None
        )
        coverage[key] = len(selected_rows)
        included = {row["number"] for row in selected_rows}
        excluded[key] = [
            row["number"] for row in rows if row["number"] not in included
        ]
    return {
        "totals": values,
        "coverage": coverage,
        "excluded": excluded,
        "partial": bool(problems or not rows or any(excluded.values())),
    }


def component_totals(operations, mode):
    """Keep independent components separate from the totals for piece time."""
    result = {}
    for key in ("main", "operation.auxiliary"):
        values = {}
        estimated = False
        for operation in operations:
            graph = operation.get("calculation", {}).get("parameters", {})
            item = graph.get(key)
            if item and permitted(item, mode) and item["value"] is not None:
                values[operation["number"]] = item["value"]
                estimated = estimated or item["status"] == "estimate"
        result[key] = {
            "values": values,
            "total": fsum(values.values()) if values else None,
            "status": "incomplete"
            if not values
            else "estimate"
            if estimated
            else "calculated",
        }
    return result


def summarize(draft):
    coverage = route_coverage(draft)
    rows = [
        time_row(op, coverage["times"]["gaps"]) for op in draft["operations"]
    ]
    problems = final_checks(draft)
    if coverage["allowances"]["gaps"]:
        problems.append("Не все цепочки размеров подтверждены")
    if draft.get("parameter_version"):
        for operation, row in zip(draft["operations"], rows):
            traced_row(
                operation,
                row,
                draft.get("evidence", {}),
                draft["parameter_version"],
            )
            if row["status"] == "incomplete":
                coverage["times"]["gaps"][row["number"]] = row["missing"]
        coverage["times"]["complete"] = sum(
            row["status"] != "incomplete" for row in rows
        )
    valid = [row for row in rows if row["status"] != "incomplete"]
    excluded = [row["number"] for row in rows if row["status"] == "incomplete"]
    batches = {numeric(row["batch_size"]) for row in valid}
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
    result = {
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
    if draft.get("parameter_version"):
        modes = {
            mode: mode_totals(rows, mode, problems) for mode in sorted(MODES)
        }
        result["modes"] = modes
        for mode, data in modes.items():
            data["components"] = component_totals(draft["operations"], mode)
        result["totals"] = modes["assistant"]["totals"]
        result["partial"] = modes["assistant"]["partial"]
        result["estimate"] = any(
            "estimate" in row["states"].values() for row in rows
        )
    return result


def finalize(draft):
    for operation in draft["operations"]:
        operation.pop("explanation", None)
    draft["standard"] = summarize(draft)
    return draft


SCENARIO_INPUTS = (
    "blocked_by_source",
    "assumptions",
    "source_inputs",
    "time_basis",
    "actions",
    "action_scenarios",
    "machine_table",
    "norms",
    "assume_p3",
)


def has_scenario_data(fields):
    if any(fields.get(key) for key in SCENARIO_INPUTS):
        return True
    return any(
        step.get("mode_table")
        or step.get("mode_candidate")
        or step.get("assumptions")
        for setup in fields["setups"]
        for step in setup["transitions"]
    )


def check_table_edits(previous, fields):
    if not fields.get("scenario"):
        if has_scenario_data(fields):
            raise ValueError(
                "Очистите допущения перед вводом собственных значений"
            )
        return
    message = (
        "Изменение затрагивает табличные значения. Очистите допущения "
        "и укажите собственные данные с основанием."
    )
    if any(previous.get(key) != fields.get(key) for key in SCENARIO_INPUTS):
        raise ValueError(message)
    if (
        previous.get("time_basis")
        or previous.get("norms")
        or previous.get("source_inputs")
    ):
        for key in ("service_rest_percent", "auxiliary"):
            if previous.get(key) is not None and previous[key] != fields.get(
                key
            ):
                raise ValueError(message)
    pairs = zip(previous.get("setups", []), fields["setups"])
    for i, (old, new) in enumerate(pairs, 1):
        basis = previous.get("time_basis", {})
        if (
            basis.get("shared_setup") or basis.get("batch_setups")
        ) and old.get("setup_id") != new.get("setup_id"):
            raise ValueError(message)
        for key in ("setup_total", "prepare", "finish"):
            if old.get(key) is not None and old[key] != new.get(key):
                raise ValueError(message)
        steps = zip(old["transitions"], new["transitions"])
        for j, (original, revised) in enumerate(steps, 1):
            protected = {"assumptions", *original.get("assumptions", {})}
            if any(
                source["scope"] == f"step.{i}.{j}"
                for source in previous.get("source_inputs", {}).values()
            ):
                protected.update(original)
            if original.get("length_source"):
                protected.update(
                    ("method", "surface_id", "length", "length_source")
                )
            if original.get("mode_table") or original.get("mode_candidate"):
                protected.update(
                    (
                        "method",
                        "surface_id",
                        "drawing_ref",
                        "zones",
                        "turning_phase",
                        "internal",
                        "before",
                        "after",
                        "passes",
                        "speed",
                        "feed",
                        "diameter",
                        "rpm_steps",
                        "rpm_min",
                        "rpm_limit",
                        "diameter_limit",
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
    if fields != previous:
        if draft.get("parameter_version") == 2:
            record_edits(operation, previous, fields)
        fields.pop("action_scenarios", None)
        operation.pop("action_proposal", None)
        operation.pop("action_issues", None)
        operation.pop("action_review", None)
        operation.pop("batch_proposal", None)
    operation["calculation"] = calculate_operation(fields)
    if fields.get("batch_size") != previous.get("batch_size"):
        for other in operations:
            if other is operation or not other.get("calculation"):
                continue
            inputs = other["calculation"]["fields"]
            if draft.get("parameter_version") == 2:
                edited = set(other.get("engineer_inputs", []))
                other["engineer_inputs"] = sorted(
                    edited | {"order.batch_size"}
                )
            inputs.pop("action_scenarios", None)
            other.pop("action_proposal", None)
            other.pop("action_issues", None)
            other.pop("action_review", None)
            other.pop("batch_proposal", None)
            inputs["batch_assumption"] = fields.get(
                "batch_assumption", fields.get("scenario", False)
            )
            inputs["batch_size"] = fields.get("batch_size")
            inputs["batch_reference"] = fields.get("batch_reference", "")
            other["calculation"] = calculate_operation(inputs)
    draft.pop("approval", None)
    draft["status"] = "draft"
    draft["edited"] = True
    return finalize(draft)
