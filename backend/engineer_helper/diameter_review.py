"""Ask for one consistent proposal across interrupted external diameter chains."""

import re
from collections import defaultdict
from copy import deepcopy
from math import isclose

from .finishing_allowance import allowance_issue
from .plant_resources import MODEL_ERRORS, check_text
from .route_plan import positive
from .time_coverage import CUTTING, final_interval
from .turning_schedule import OPTIONS

EXTRA_CUTS = {
    "торцевание": (
        r"\b(?:торцева\w*|подрез\w*\s+(?:\w+\s+)?торц\w*"
        r"|(?:точени\w*|точить)\s+торц\w*)"
    ),
    "фаски": r"\bфас(?:к\w*|ок)\b",
    "канавки": r"\bканав(?:к\w*|ок)\b",
    "радиусы": (
        r"(?:^|[.!?]\s+|\b(?:радиус\w*|галтел\w*|скруглен\w*)"
        r"(?:\s+выемк\w*)?[\s:(]+)[RР]\s*\d+(?:[.,]\d+)?\b"
    ),
}


def check_turning_scope(operation):
    """A longitudinal pass calculation cannot cover additional kinds of cuts."""
    if operation["kind"] != "turning":
        return
    fields = operation.get("calculation", {}).get("fields", {})
    steps = [
        step
        for setup in fields.get("setups", [])
        for step in setup["transitions"]
    ]
    if not steps or not all(step.get("cut") in OPTIONS for step in steps):
        return
    action = operation.get("action") or ""
    extras = [
        label
        for label, pattern in EXTRA_CUTS.items()
        if re.search(pattern, action, flags=re.IGNORECASE)
    ]
    if extras:
        operation["unpriced_work"] = extras


def conflicts(steps, start, target):
    expected = start
    issues = []
    final = positive(steps[-1].get("after")) if steps else None
    finishing_target = target
    if final and target[0] <= final <= target[1]:
        finishing_target = [final, final]
    for row in steps:
        before = positive(row.get("before"))
        after = positive(row.get("after"))
        if not before or not after or before <= after:
            issues.append(f"{row['key']} · нет положительного съёма")
        elif expected and not isclose(expected, before):
            issues.append(
                f"{row['key']} · разрыв от Ø{expected:g} до Ø{before:g}"
            )
        issue = allowance_issue(
            row.get("finishing_allowance"), finishing_target, before, after
        )
        if issue:
            issues.append(f"{row['key']} · {issue}")
        expected = after
    if not expected or not target[0] <= expected <= target[1]:
        issues.append("Не получен размер в допуске выноски")
    return issues


def chain_candidates(operations, requests, stock):
    start = positive(stock.get("diameter"))
    if not start or stock.get("form") != "round":
        return {}
    grouped = defaultdict(list)
    blocked = set()
    for request in requests:
        if request["kind"] not in CUTTING:
            continue
        number = request["number"]
        operation = operations[number]
        proposal = operation.get("proposal", {}).get("steps", {})
        for item in request["steps"]:
            ref = item["drawing_ref"]
            identity = item["surface_id"]
            pair = (identity, ref)
            if item.get("finishing_allowance"):
                target = final_interval(item["labels"].get(ref, ""))
                if allowance_issue(
                    item["finishing_allowance"], target, start, None
                ):
                    blocked.add(pair)
            if item.get("zones"):
                blocked.update(
                    (zone["surface_id"], zone["drawing_ref"])
                    for zone in item["zones"]
                )
                continue
            raw = (
                proposal.get(item["id"])
                if isinstance(proposal, dict)
                else None
            )
            if not isinstance(raw, dict) or not operation.get("calculation"):
                blocked.add(pair)
                continue
            label = item["labels"].get(ref, "")
            kind = request["kind"]
            if (
                not identity
                or not ref
                or not final_interval(label)
                or item.get("count") != 1
                or raw.get("internal")
                or kind not in {"turning", "grinding"}
                or (
                    kind == "turning"
                    and check_text(raw.get("cut"), 40) not in OPTIONS
                )
            ):
                blocked.add(pair)
                continue
            grouped[pair].append(
                {
                    "key": number + "/" + item["id"].replace(".", "/"),
                    "label": label,
                    "kind": kind,
                    "phase": item.get("turning_phase"),
                    **(
                        {"finishing_allowance": item["finishing_allowance"]}
                        if item.get("finishing_allowance")
                        else {}
                    ),
                    "before": positive(raw.get("before")),
                    "after": positive(raw.get("after")),
                    "mode_reference": check_text(
                        raw.get("mode_reference"), 600
                    ),
                    "hold": operation.get("hold"),
                }
            )
    candidates = {}
    for pair, steps in grouped.items():
        if pair in blocked or len(steps) < 2 or steps[0]["kind"] != "turning":
            continue
        target = final_interval(steps[0]["label"])
        errors = conflicts(steps, start, target)
        if errors:
            candidates["/".join(pair)] = {
                "stock_mm": start,
                "target_mm": list(target),
                "steps": steps,
                "errors": errors,
            }
    return candidates


def validated_chain(chain, proposal):
    if not isinstance(proposal, dict):
        return []
    expected = {step["key"] for step in chain["steps"]}
    if set(proposal) != expected:
        return []
    steps = []
    for original in chain["steps"]:
        key = original["key"]
        raw = proposal[key]
        if not isinstance(raw, dict):
            return []
        reason = check_text(raw.get("mode_reference"), 600)
        if not reason:
            return []
        steps.append(
            {
                "key": key,
                "before": positive(raw.get("before")),
                "after": positive(raw.get("after")),
                "mode_reference": reason,
                "finishing_allowance": original.get("finishing_allowance"),
            }
        )
    if conflicts(steps, chain["stock_mm"], chain["target_mm"]):
        return []
    return steps


def apply_chain(operations, steps, rebuild):
    """Commit a whole chain only after all updated steps survive parsing."""
    proposals = {}
    positions = {}
    for row in steps:
        number, i, j = row["key"].split("/")
        if number not in proposals:
            proposals[number] = deepcopy(operations[number]["proposal"])
        raw = proposals[number]["steps"][f"{i}.{j}"]
        positions[row["key"]] = (number, int(i) - 1, int(j) - 1)
        for key in ("before", "after", "mode_reference"):
            raw[key] = row[key]
    try:
        results = {
            number: rebuild(number, proposal)
            for number, proposal in proposals.items()
        }
        for row in steps:
            number, i, j = positions[row["key"]]
            setup = results[number]["fields"]["setups"][i]
            parsed = setup["transitions"][j]
            if any(
                positive(parsed.get(key)) != row[key]
                for key in ("before", "after")
            ):
                return False
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return False
    for number, proposal in proposals.items():
        op = operations[number]
        original_setups = op["calculation"]["fields"]["setups"]
        rebuilt = results[number]["fields"]["setups"]
        for i, setup in enumerate(rebuilt, 1):
            for j, step in enumerate(setup["transitions"], 1):
                if f"{number}/{i}/{j}" not in positions:
                    old = original_setups[i - 1]["transitions"][j - 1]
                    step["issues"] = list(
                        dict.fromkeys(
                            [*old.get("issues", []), *step.get("issues", [])]
                        )
                    )
        op.setdefault("original_proposal", op["proposal"])
        op["proposal"] = proposal
        op["calculation"] = results[number]
    return True


def reconcile_diameters(ask, operations, requests, stock, rebuild):
    for operation in operations.values():
        check_turning_scope(operation)
    chains = chain_candidates(operations, requests, stock)
    if not chains:
        return
    try:
        response = ask(
            {
                "stage": "diameter_review",
                "chains": chains,
                "material": stock.get("material"),
                "sequence": [
                    [op["number"], op["kind"], op.get("surface_ids", [])]
                    for op in operations.values()
                ],
            }
        )
    except MODEL_ERRORS:
        response = {}
    answers = response.get("chains") if isinstance(response, dict) else None
    if not isinstance(answers, dict):
        answers = {}
    for identity, chain in chains.items():
        proposed = validated_chain(chain, answers.get(identity))
        accepted = bool(proposed) and apply_chain(
            operations, proposed, rebuild
        )
        for row in chain["steps"]:
            number = row["key"].split("/")[0]
            log = operations[number].setdefault("diameter_review", {})
            log[identity] = {
                "issues": chain["errors"],
                "accepted": accepted,
                "proposal": answers.get(identity),
            }
