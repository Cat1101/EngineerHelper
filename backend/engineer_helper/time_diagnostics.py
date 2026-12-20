"""Offline coverage and root causes from the saved dependency graph."""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from .missing_parameters import gap_groups
from .parameters import MODES, permitted
from .time_coverage import CUTTING, input_steps, planned_steps
from .time_holds import held
from .time_parameters import OUTPUTS


def dependencies(graph, key, path=()):
    if key in path:
        return {key}
    node = graph.get(key, {})
    if node.get("status", "incomplete") != "incomplete":
        return set()
    roots = set()
    for parent in node.get("depends", []):
        roots.update(dependencies(graph, parent, (*path, key)))
    if not roots or any(
        reason != "Нет значения" for reason in node.get("issues", [])
    ):
        roots.add(key)
    return roots


def local_recovery(operation, stock):
    """Report only fields actually restored by validating the stored reply."""
    if not operation.get("action_issues") or not operation.get(
        "action_proposal"
    ):
        return set()
    from .time_replay import replay_actions

    trial = deepcopy(operation)
    if not replay_actions(trial, stock):
        return set()
    result = set()
    original = operation["calculation"]["fields"]
    candidate = trial["calculation"]["fields"]
    if (
        original.get("auxiliary") is None
        and candidate.get("auxiliary") is not None
    ):
        result.add("operation.auxiliary")
    for index, (old, new) in enumerate(
        zip(original["setups"], candidate["setups"], strict=True), 1
    ):
        for name in ("prepare", "finish", "setup_total"):
            if old.get(name) is None and new.get(name) is not None:
                result.add(f"setup.{index}.{name}")
    return result


def scope_details(operation, metrics):
    setups = []
    transitions = {
        (i, j): step
        for (i, j), step, _ in input_steps(operation.get("calculation", {}))
    }
    for i, setup in enumerate(operation.get("setups", [])):
        prefix = f"setup.{i + 1}."
        row = {
            "name": setup.get("name"),
            "parameters": [k for k in metrics if k.startswith(prefix)],
            "steps": [],
        }
        for j, name in enumerate(setup["transitions"]):
            step = transitions.get((i, j), {})
            prefix = f"step.{i + 1}.{j + 1}."
            row["steps"].append(
                {
                    "name": name,
                    "drawing_ref": step.get("drawing_ref"),
                    "surface": step.get("surface_id"),
                    "method": step.get("method"),
                    "hold": held(operation, step),
                    "parameters": [k for k in metrics if k.startswith(prefix)],
                    "mode_gap": step.get("mode_gap"),
                    "rejected": step.get("rejected_inputs", {}),
                }
            )
        setups.append(row)
    return setups


def diagnose(operation, draft):
    graph = operation.get("calculation", {}).get("parameters", {})
    targets = {
        f"{scope}.{name}"
        for group in gap_groups(
            operation, draft.get("stock", {}), draft.get("evidence", {})
        )
        for scope, task in group.items()
        for name in task["missing"]
    }
    keys = dict.fromkeys([*graph, *OUTPUTS, "operation.auxiliary"])
    for i, j in planned_steps(operation):
        keys.setdefault(f"step.{i + 1}.{j + 1}.main")
        if f"setup.{i + 1}.setup_total" not in graph:
            for field in ("prepare", "finish"):
                keys.setdefault(f"setup.{i + 1}.{field}")
    for key in targets:
        keys.setdefault(key)
    recovered = local_recovery(operation, draft.get("stock", {}))
    metrics = {}
    causes = {}
    for key in keys:
        roots = sorted(dependencies(graph, key))
        item = graph.get(key, {})
        metrics[key] = {
            "status": item.get("status", "incomplete"),
            "value": item.get("value") if not roots else None,
            "causes": roots,
            "depends": item.get("depends", []),
            "unit": item.get("unit"),
            "origin": item.get("origin"),
        }
        for root in roots:
            node = graph.get(root, {})
            causes[root] = {
                "issues": node.get("issues")
                or [operation.get("hold") or "Нет расчёта"],
                "next": "Запросить уточнение и проверить ответ"
                if root in targets
                else (
                    node.get("verify")
                    or "Проверить исходные данные перехода и источник"
                ),
                "review": "Qwen" if root in targets else "технолог",
            }
    for key in recovered.intersection(causes):
        causes[key].update(
            review="Python",
            next="Перепроверить сохранённое предложение действий без вызова модели",
            issues=operation["action_issues"],
        )
    return {
        "setups": scope_details(operation, metrics),
        "metrics": metrics,
        "causes": causes,
        "targets": sorted(targets),
        "hold": operation.get("hold"),
        "actions": operation.get("action_issues", []),
        "unpriced": operation.get("unpriced_work", []),
        "direct_issues": operation.get("direct_issues", []),
        "stop": operation.get("parameter_stop"),
    }


def audit(draft):
    operations = draft["operations"]
    details = {op["number"]: diagnose(op, draft) for op in operations}
    counts = {"operations": len(operations)}
    resolved = {
        decision.get("issue") for decision in draft.get("decisions", [])
    }
    conflicts = {
        number
        for item in draft.get("findings", [])
        if item["kind"] == "conflict" and item.get("title") not in resolved
        for number in item["operation_numbers"]
    }
    counts["holds"] = sum(bool(op.get("hold")) for op in operations)
    counts["conflicts"] = len(conflicts.intersection(details))
    for mode in sorted(MODES):

        def available(metric, mode=mode):
            return metric["value"] is not None and permitted(metric, mode)

        complete = {
            key: {
                number
                for number, row in details.items()
                if available(row["metrics"][key])
            }
            for key in ("piece", "setup", "operation.auxiliary", "main")
        }
        counts[mode] = {key: len(rows) for key, rows in complete.items()}
        counts[mode]["both"] = len(complete["piece"] & complete["setup"])
        counts[mode]["disputed_piece"] = len(complete["piece"] & conflicts)
        cutting = [
            details[op["number"]]["metrics"]
            for op in operations
            if op["kind"] in CUTTING
        ]
        steps = [
            value
            for row in cutting
            for key, value in row.items()
            if key.startswith("step.")
            and key.endswith(".main")
            and key.count(".") == 3
        ]
        counts[mode]["cutting"] = [
            sum(available(row["piece"]) for row in cutting),
            len(cutting),
        ]
        counts[mode]["steps"] = [sum(map(available, steps)), len(steps)]
    counts["target_operations"] = sum(
        bool(row["targets"]) and row["metrics"]["piece"]["value"] is None
        for row in details.values()
    )
    return {"counts": counts, "details": details}


def transport_report(directory):
    """Read Trace metadata beside a local draft without exposing request text."""
    path = directory / "calls.json"
    if not path.exists():
        return None
    calls = json.loads(path.read_bytes())
    failures = []
    priced = []
    for index, call in enumerate(calls, 1):
        amount = call.get("usage", {}).get("cost_rub")
        if amount is not None:
            priced.append(float(amount))
        if call.get("http") == 200:
            continue
        row = {
            "index": index,
            "http": call.get("http"),
            "seconds": call.get("seconds"),
        }
        request_path = directory / f"call-{index:02}.request.json"
        if request_path.is_file():
            try:
                payload = json.loads(request_path.read_bytes())
                body = payload["messages"][-1]["content"]
                task = json.loads(
                    body[0]["text"] if isinstance(body, list) else body
                )
                row["stage"] = task.get("stage")
                operations = task.get("operations", {})
                if isinstance(operations, list):
                    operations = [op["number"] for op in operations]
                numbers = set(operations)
                if task.get("number"):
                    numbers.add(task["number"])
                for chain in task.get("chains", {}).values():
                    numbers.update(
                        step["key"].split("/")[0] for step in chain["steps"]
                    )
                row["numbers"] = sorted(numbers)
            except (
                KeyError,
                ValueError,
                TypeError,
                IndexError,
                AttributeError,
            ):
                row["stage"] = "unknown"
        failures.append(row)
    return {
        "requests": len(calls),
        "failures": failures,
        "known_rub": round(sum(priced), 8),
        "unpriced": len(calls) - len(priced),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    for path in args.paths:
        report = audit(json.loads(path.read_bytes()))
        if trace := transport_report(path.parent):
            report["counts"]["transport"] = trace
        print(
            json.dumps(
                report if args.details else report["counts"],
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
