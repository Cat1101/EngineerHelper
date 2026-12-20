"""Compare archived values, recalculated fields and recorded model decisions."""

import argparse
import hashlib
import json
import subprocess
from copy import deepcopy
from pathlib import Path

from .route_estimates import action_inputs, collect_actions
from .time_acceptance import recheck_route
from .time_diagnostics import audit


def recorded_actions(operation):
    number = operation["number"]

    def ask(task):
        if task["stage"] != "actions" or set(task["operations"]) != {number}:
            raise ValueError("Нет записи для запроса")
        if task.get("repair"):
            raw = operation.get("action_review", {}).get("proposal")
        else:
            raw = operation["action_proposal"]
        if not isinstance(raw, dict):
            return {}
        # Replay only the requested keys. Keep the original payload intact.
        allowed = set(task["operations"][number]["actions"])
        allowed.update({"setup_plan", "alternatives"})
        return {
            number: {k: deepcopy(v) for k, v in raw.items() if k in allowed}
        }

    return ask


def replay_actions(operation, stock):
    if (
        not operation.get("action_proposal")
        or operation.get("approval")
        or operation.get("engineer_inputs")
        or not operation.get("calculation")
    ):
        return False
    candidate = deepcopy(operation)
    request = action_inputs(candidate)
    if not request:
        return False
    previous = candidate["calculation"]["fields"].get("actions", [])
    collect_actions(
        recorded_actions(operation),
        [candidate],
        stock,
        {operation["number"]: request},
    )
    fields = candidate["calculation"]["fields"]
    actions = {row["action"]: row for row in previous}
    for row in fields.get("actions", []):
        if row["action"] in actions and actions[row["action"]] != row:
            return False
        actions[row["action"]] = row
    if len(actions) == len(previous):
        return False
    fields["actions"] = list(actions.values())
    operation["calculation"] = candidate["calculation"]
    operation["action_issues"] = candidate.get("action_issues", [])
    return True


def compare(draft, details=False):
    def report(data):
        result = audit(data)
        return result if details else result["counts"]

    result = {"saved": report(draft)}
    for stage in ("fields", "proposals"):
        copy = deepcopy(draft)
        if stage == "proposals":
            result["recovered_actions"] = [
                op["number"]
                for op in copy["operations"]
                if replay_actions(op, copy["stock"])
            ]
        record = {"draft": copy, "standard": draft["standard"]}
        recheck_route(record)
        result[stage] = report(record["draft"])
        result[stage]["recheck"] = record["replay"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    version = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        cwd=Path(__file__).parent,
    ).stdout.strip()
    for path in args.paths:
        data = path.read_bytes()
        draft = json.loads(data)
        report = compare(draft, args.details)
        report.update(
            sha256=hashlib.sha256(data).hexdigest(),
            revision=version or "unknown",
            code_sha256=hashlib.sha256(
                b"".join(
                    p.read_bytes()
                    for p in sorted(Path(__file__).parent.glob("*.py"))
                )
            ).hexdigest(),
            parameter_version=draft.get("parameter_version"),
            model=draft.get("model"),
            calls=0,
        )
        print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
