"""Recalculate only the inputs that still apply after a local route edit."""

from copy import deepcopy

from .machining_time import calculate_operation
from .time_coverage import CUTTING
from .transition_resources import apply_machine


def same_steps(previous, operation):
    return all(
        previous.get(field) == operation.get(field)
        for field in ("kind", "surface_ids", "setups")
    )


def different_resource(previous, operation):
    return any(
        previous.get(key, default) != operation.get(key, default)
        for key, default in (
            ("machines", []),
            ("tools", []),
            ("machine_note", ""),
            ("tool_note", ""),
        )
    )


def unset(row, names):
    for name in names:
        row.pop(name, None)


def reset_resource_inputs(fields):
    unset(
        fields,
        (
            "auxiliary",
            "actions",
            "action_scenarios",
            "source_inputs",
            "service",
            "rest",
            "service_rest_percent",
            "piece_reference",
            "norms",
            "limits",
            "machine_id",
            "machine_table",
            "supplement",
            "time_basis",
            "conditions",
            "assume_p3",
            "zero_reason",
        ),
    )
    for setup in fields["setups"]:
        unset(
            setup,
            (
                "prepare",
                "finish",
                "setup_reference",
                "zero_reason",
                "setup_id",
                "setup_total",
            ),
        )
        for step in setup["transitions"]:
            unset(
                step,
                (
                    "speed",
                    "feed",
                    "rpm_limit",
                    "rpm_min",
                    "rpm_steps",
                    "feed_limit",
                    "stroke_mm",
                    "diameter_limit",
                    "resource",
                    "teeth",
                    "minutes",
                    "cycle",
                    "load",
                    "passes",
                    "mode_reference",
                    "zero_reason",
                    "parallel",
                    "turning_class",
                    "cut",
                    "mode_table",
                    "mode_candidate",
                ),
            )
            if step["method"] in CUTTING:
                step.update(approach=None, overrun=None)
            if step["method"] in {
                "grinding",
                "milling",
                "splines",
                "drilling",
            }:
                step.pop("diameter", None)


def recalculate_revision(previous, operation, *, new_chain, book, stock):
    old = operation.pop("calculation", None)
    if not same_steps(previous, operation):
        operation.pop("work", None)
        return
    for group in operation.get("work", []):
        for item in group:
            item["operation"] = operation["number"]
    if not old or not old.get("fields"):
        return
    fields = deepcopy(old["fields"])
    if new_chain:
        reset_resource_inputs(fields)
        for setup in fields["setups"]:
            for step in setup["transitions"]:
                if step["method"] in CUTTING:
                    unset(step, ("before", "mode_reference", "before_origin"))
    if not new_chain and different_resource(previous, operation):
        reset_resource_inputs(fields)
        if (
            not operation.get("machine_note")
            and len(operation["machines"]) == 1
        ):
            fields["piece_reference"] = ""
            for setup in fields["setups"]:
                setup["setup_reference"] = ""
            apply_machine(operation, {}, fields, book, stock)
    operation["calculation"] = calculate_operation(fields)


def remap_calculation(operation, ids):
    fields = operation.get("calculation", {}).get("fields", {})
    if fields.get("machine_id"):
        fields["machine_id"] = ids.get(fields["machine_id"])
    for setup in fields.get("setups", []):
        for step in setup["transitions"]:
            resource = step.get("resource")
            if not resource:
                continue
            resource["tool_id"] = ids.get(resource.get("tool_id"))
            resource["rejected"] = {
                ids[key]: reason
                for key, reason in resource.get("rejected", {}).items()
                if key in ids
            }
