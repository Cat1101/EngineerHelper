"""Count every required callout once, even when the planner omitted it."""

from collections import defaultdict

from .parameters import permitted, status_of
from .time_coverage import CUTTING, input_steps
from .time_holds import held


def measured_steps(draft):
    planned = defaultdict(set)
    observed = {}
    for operation in draft["operations"]:
        if operation["kind"] not in CUTTING:
            continue
        number = operation["number"]
        for i, group in enumerate(operation.get("work", []), 1):
            for j, step in enumerate(group, 1):
                for zone in step.get("zones") or [step]:
                    planned[zone.get("drawing_ref")].add(f"{number}/{i}/{j}")
        calculation = operation.get("calculation", {})
        graph = calculation.get("parameters", {})
        for (i, j), step, _ in input_steps(calculation):
            key = f"{number}/{i + 1}/{j + 1}"
            prefix = f"step.{i + 1}.{j + 1}."
            for zone in step.get("zones") or [step]:
                planned[zone.get("drawing_ref")].add(key)
            if held(operation, step) or step.get("issues"):
                continue
            observed[key] = {
                name: graph.get(prefix + name, {"status": "incomplete"})
                for name in ("before", "after", "main")
            }
    return planned, observed


def verified_chains(coverage):
    chains = defaultdict(set)
    for reviews in coverage["chains"].values():
        for review in reviews:
            if not review["issues"]:
                for step in review["steps"]:
                    chains[step["drawing_ref"]].add(step["key"])
    return chains


def confidence(keys, observed, names):
    if not keys or not keys.issubset(observed):
        return "incomplete"
    inputs = [observed[key][name] for key in keys for name in names]
    return status_of(inputs)


def independent_coverage(record, spec):
    draft = record.get("draft", {})
    if not draft.get("parameter_version"):
        return None
    standard = record["standard"]
    planned, observed = measured_steps(draft)
    coverage = standard["coverage"]
    chains = verified_chains(coverage)
    mode_gaps = set(coverage["modes"]["gaps"])
    slots = []
    for label, ref in zip(
        spec["labels"], record["evaluation"]["refs"], strict=True
    ):
        keys = planned.get(ref, set()) if ref else set()
        bindings = record["evaluation"].get("bindings", {}).get(ref)
        complete = bindings is None or (
            bool(bindings) and all(item["count_matches"] for item in bindings)
        )
        allowance = "incomplete"
        mode = "incomplete"
        if complete and keys and keys == chains.get(ref):
            allowance = confidence(keys, observed, ("before", "after"))
        if complete and keys and not mode_gaps.intersection(keys):
            mode = confidence(keys, observed, ("main",))
        slots.append(
            {
                "label": label,
                "ref": ref,
                "steps": sorted(keys),
                "allowances": allowance,
                "modes": mode,
            }
        )
    totals = {}
    for mode in ("sources", "assistant"):
        totals[mode] = {
            name: sum(
                permitted({"status": slot[name]}, mode) for slot in slots
            )
            for name in ("allowances", "modes")
        }
        for name in ("piece", "setup"):
            totals[mode][name] = standard["modes"][mode]["coverage"][name]
    return {
        "callouts": slots,
        "operations": len(draft["operations"]),
        "totals": totals,
    }
