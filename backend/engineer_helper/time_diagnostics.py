"""Offline coverage and root causes from the saved dependency graph."""

import argparse
import json
from pathlib import Path

from .missing_parameters import gap_groups
from .parameters import MODES, permitted
from .time_coverage import CUTTING, planned_steps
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
    metrics = {}
    causes = {}
    for key in keys:
        roots = sorted(dependencies(graph, key))
        item = graph.get(key, {})
        metrics[key] = {
            "status": item.get("status", "incomplete"),
            "value": item.get("value") if not roots else None,
            "causes": roots,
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
    return {
        "metrics": metrics,
        "causes": causes,
        "targets": sorted(targets),
        "hold": operation.get("hold"),
        "actions": operation.get("action_issues", []),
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    for path in args.paths:
        report = audit(json.loads(path.read_bytes()))
        print(
            json.dumps(
                report if args.details else report["counts"],
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
