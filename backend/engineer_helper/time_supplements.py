"""Link missing input diameters only within the same surface and callout."""

from .machining_time import calculate_operation
from .route_plan import positive
from .time_coverage import CUTTING, input_steps
from .time_holds import held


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
            if held(operation, step):
                for zone in step.get("zones") or [step]:
                    touched.add(zone.get("surface_id"))
                    previous.pop(zone.get("surface_id"), None)
                continue
            if zones := step.get("zones"):
                for zone in zones:
                    identity = zone["surface_id"]
                    touched.add(identity)
                    previous.pop(identity, None)
                    if (
                        step.get("issues")
                        or not positive(step.get("before"))
                        or not positive(step.get("after"))
                        or not step.get("mode_reference")
                    ):
                        continue
                    previous[identity] = (
                        positive(step["after"]),
                        "общий проход " + operation["number"],
                        (zone["drawing_ref"], False),
                    )
                continue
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
