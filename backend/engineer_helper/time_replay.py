"""Compare archived values, recalculated fields and recorded model decisions."""

import argparse
import hashlib
import json
import subprocess
from copy import deepcopy
from pathlib import Path

from .route_estimates import action_inputs, collect_actions, estimate_route
from .route_totals import summarize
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


class ArchiveModel:
    """Return stored payloads by stage, operation and original step addresses."""

    def __init__(self, draft):
        self.rows = {op["number"]: op for op in draft["operations"]}
        self.missing = []
        self.used = []
        self.offsets = {}

    def answer(self, task, number):
        op = self.rows[number]
        stage = task["stage"]
        if stage in {"estimate", "estimate_tapping"}:
            history = op.get("estimate_history", [])
            index = int("corrections" in task)
            if index < len(history):
                return history[index].get("proposal")
            return None if index else op.get("proposal")
        if stage == "fill_missing_parameters":
            events = op.get("parameter_review", [])
            for index in range(self.offsets.get(number, 0), len(events)):
                event = events[index]
                if not set(event.get("targets", {})).intersection(
                    task["targets"]
                ):
                    continue
                self.offsets[number] = index + 1
                return event.get("reply")
            return None
        if stage == "direct_work" and op.get("direct_review"):
            review = op["direct_review"]
            if (
                not review.get("accepted")
                and op.get("direct_proposal")
                and op["direct_proposal"] != review.get("previous")
            ):
                return None if task.get("repair") else op["direct_proposal"]
            return review.get("answer" if task.get("repair") else "previous")
        if stage in {"actions", "direct_work"}:
            name = "action" if stage == "actions" else "direct"
            if task.get("repair"):
                return op.get(name + "_review", {}).get("proposal")
            return op.get(name + "_proposal")
        if stage == "batch_plan":
            return op.get("batch_proposal")
        return None

    def __call__(self, task):
        stage = task["stage"]
        if stage == "diameter_review":
            chains = {}
            for key, chain in task["chains"].items():
                number = chain["steps"][0]["key"].split("/")[0]
                record = (
                    self.rows[number].get("diameter_review", {}).get(key, {})
                )
                if record.get("proposal") is None:
                    self.missing.append(f"{stage}/{key}")
                else:
                    self.used.append(f"{stage}/{key}")
                    chains[key] = deepcopy(record["proposal"])
            return {"chains": chains}
        if stage == "fill_missing_parameters":
            numbers = [task["number"]]
        elif isinstance(task.get("operations"), list):
            numbers = [item["number"] for item in task["operations"]]
        else:
            numbers = list(task.get("operations", {}))
        answer = {}
        if not numbers:
            self.missing.append(stage)
        for number in numbers:
            raw = self.answer(task, number)
            record = f"{stage}/{number}"
            if raw is None:
                self.missing.append(record)
            else:
                self.used.append(record)
                answer[number] = deepcopy(raw)
        if stage == "fill_missing_parameters":
            return answer.get(task["number"], {})
        return answer


def replay_route(draft):
    model = ArchiveModel(draft)
    copy = deepcopy(draft)
    for op in copy["operations"]:
        if op.get("approval") or op.get("engineer_inputs"):
            return None, {"skipped": "Согласованные или ручные поля"}
        if op.get("original_setups"):
            op["setups"] = op["original_setups"]
        for name in (
            "calculation",
            "proposal",
            "direct_proposal",
            "action_proposal",
            "action_review",
            "direct_review",
            "diameter_review",
            "estimate_history",
            "parameter_review",
            "retrieval",
            "action_issues",
            "direct_issues",
            "parameter_gaps",
        ):
            op.pop(name, None)
    estimate_route(
        model,
        copy["operations"],
        copy.get("surfaces", []),
        copy.get("evidence", {}),
        copy.get("blank", ""),
        copy.get("stock", {}),
        None,
        None,
    )
    copy["standard"] = summarize(copy)
    return copy, {"used": model.used, "missing": model.missing}


def compare(draft, details=False):
    def report(data):
        result = audit(data)
        return result if details else result["counts"]

    result = {"saved": report(draft)}
    replayed, log = replay_route(draft)
    result["archive_log"] = log
    if replayed:
        result["raw_route"] = report(replayed)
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
