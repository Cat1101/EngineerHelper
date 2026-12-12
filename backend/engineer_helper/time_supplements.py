"""Recover only missing components. Existing numeric fields remain immutable."""

from copy import deepcopy

from .machining_time import calculate_operation
from .plant_resources import MODEL_ERRORS, check_text
from .route_plan import positive
from .time_coverage import CUTTING, input_steps


def chain_inputs(operations, stock):
    previous = {}
    touched = set()
    for operation in operations:
        if operation["kind"] not in CUTTING:
            continue
        result = operation.get("calculation")
        if not result:
            for identity in operation.get("surface_ids", []):
                touched.add(identity)
                previous.pop(identity, None)
            continue
        fields = result["fields"]
        changed = False
        for _, step, _ in input_steps(result):
            identity = step.get("surface_id")
            if not identity:
                continue
            first = identity not in touched
            touched.add(identity)
            origin = previous.pop(identity, None)
            if step.get("issues") or step["method"] not in {
                "turning",
                "boring",
                "grinding",
            }:
                continue
            inside = step["method"] == "boring" or (
                step["method"] == "grinding" and step.get("internal") is True
            )
            key = (step.get("drawing_ref"), inside)
            if (
                first
                and step["method"] == "turning"
                and stock.get("form") == "round"
            ):
                origin = (
                    positive(stock.get("diameter")),
                    "диаметр проката",
                    key,
                )
            if (
                origin
                and origin[0]
                and origin[2] == key
                and step.get("before") is None
            ):
                after = positive(step.get("after"))
                if after and (
                    origin[0] < after if inside else origin[0] > after
                ):
                    step["before"] = origin[0]
                    step["mode_reference"] = (
                        f"Исходный размер из сценария · {origin[1]}. "
                        + step.get("mode_reference", "")
                    )[:600]
                    changed = True
            if positive(step.get("before")) and step.get("mode_reference"):
                previous[identity] = (
                    positive(step.get("after")),
                    "операция " + operation["number"],
                    key,
                )
        if changed:
            operation["calculation"] = calculate_operation(fields)


def missing_components(operation):
    result = operation.get("calculation")
    if not result or not result["missing"]:
        return None
    data = result["fields"]
    keys = ["auxiliary"]
    if not data.get("service_rest_percent"):
        keys.extend(["service", "rest"])
    fields = [key for key in keys if data.get(key) is None]
    for i, setup in enumerate(data["setups"], 1):
        for key in ("prepare", "finish"):
            if setup.get(key) is None:
                fields.append(f"{key}_{i}")
    if not fields:
        return None
    return {
        "number": operation["number"],
        "kind": operation["kind"],
        "action": operation.get("action"),
        "fields": fields,
        "main_minutes": result["summary"][0]["value"],
        "auxiliary_minutes": data.get("auxiliary"),
        "setups": [row["name"] for row in operation.get("setups", [])],
        "basis": data.get("piece_reference"),
    }


def apply_supplement(operation, request, row):
    if not isinstance(row, dict):
        return
    reason = check_text(row.get("reason"), 350)
    if not reason:
        return
    data = deepcopy(operation["calculation"]["fields"])
    applied = []
    for field in request["fields"]:
        value = positive(row.get(field))
        if not value:
            continue
        name, _, suffix = field.partition("_")
        target = data["setups"][int(suffix) - 1] if suffix else data
        if target.get(name) is not None:
            continue
        target[name] = value
        applied.append(field)
    if applied:
        data["supplement"] = {"fields": applied, "reason": reason}
        data["scenario"] = True
        operation["calculation"] = calculate_operation(data)


def supplement_times(operations, stock, ask):
    chain_inputs(operations, stock or {})
    by_number = {op["number"]: op for op in operations}
    pending = [row for op in operations if (row := missing_components(op))]
    for start in range(0, len(pending), 8):
        group = pending[start : start + 8]
        task = {"stage": "supplement", "operations": group}
        try:
            answer = ask(task)
        except MODEL_ERRORS:
            continue
        if not isinstance(answer, dict):
            continue
        for request in group:
            number = request["number"]
            apply_supplement(by_number[number], request, answer.get(number))
