"""Separate mixed turning operations without dropping any original work."""

import re
from copy import deepcopy

from .diameter_review import EXTRA_CUTS
from .plant_resources import MODEL_ERRORS, check_text
from .stock_revision import revise_stock, stock_request
from .surfaces import known_ids
from .time_coverage import TARGET, decimal, final_interval

FIXTURES = {
    "chuck": "Патрон",
    "soft_jaws": "Патрон с мягкими кулачками",
    "collet": "Цанга",
}


def assignment_issues(groups, cylinders):
    seen = set()
    errors = []
    if not isinstance(groups, list):
        groups = []
    for index, group in enumerate(groups, 1):
        if not isinstance(group, dict):
            errors.append(f"Установ {index} · нет данных")
            continue
        cuts = set(known_ids(group.get("surface_ids"), cylinders, limit=100))
        grips = set(known_ids(group.get("clamped_ids"), cylinders, limit=100))
        if grips:
            issue = grip_mismatch(
                cylinders, grips, check_text(group.get("name"), 200)
            )
            if issue:
                errors.append(f"Установ {index} · {issue}")
        if not grips:
            errors.append(f"Установ {index} · не указаны зоны зажима")
        for identity in sorted(cuts.intersection(grips)):
            errors.append(
                f"Установ {index} · одновременно зажим и обработка {identity}"
            )
        for identity in sorted(cuts.intersection(seen)):
            errors.append(f"Установ {index} · повторная обработка {identity}")
        seen.update(cuts)
    if missing := sorted(set(cylinders).difference(seen)):
        errors.append("Не назначена обработка " + ", ".join(missing))
    return errors


def scope_request(raw, surfaces, evidence):
    if raw.get("kind") != "turning":
        return None
    ids = known_ids(raw.get("surface_ids"), surfaces, limit=100)
    if len(ids) < 2 or ids != raw["surface_ids"]:
        return None
    cylinders = {}
    for key in ids:
        refs = surfaces[key]["dimension_refs"]
        if not refs or not final_interval(evidence[refs[0]]["label"]):
            return None
        cylinders[key] = {
            "label": evidence[refs[0]]["label"],
            "name": surfaces[key].get("name"),
        }
    action = check_text(raw.get("action"), 800)
    clauses = re.split(
        r"(?<=[.!?])\s+(?=[А-ЯЁA-Z])|(?<=[,;])\s+"
        r"(?=(?i:торцева|подрез|фаск|канавк|радиус|галтел|скруглен))",
        action,
    )
    extras = {}
    main = []
    for i, clause in enumerate(clauses, 1):
        if any(
            re.search(pattern, clause, re.IGNORECASE)
            for pattern in EXTRA_CUTS.values()
        ):
            if re.search(r"ступен|цилиндр|продольн", clause, re.IGNORECASE):
                return None
            extras[str(i)] = clause
        else:
            main.append(clause)
    if (
        not extras
        or not main
        or not re.search(
            r"ступен|цилиндр|продольн", " ".join(main), re.IGNORECASE
        )
    ):
        return None
    refs = known_ids(raw.get("drawing_refs"), evidence, limit=32)
    used = {ref for key in ids for ref in surfaces[key]["dimension_refs"]}
    remaining = {
        key: evidence[key]["label"] for key in refs if key not in used
    }
    if not remaining:
        return None
    request = {
        "longitudinal": " ".join(main),
        "cylinders": cylinders,
        "fixtures": FIXTURES,
        "work": extras,
        "drawing": remaining,
        "initial_issues": assignment_issues(raw.get("setups"), cylinders),
        "phase": raw.get("turning_phase"),
    }
    if raw.get("common_pass"):
        request["common_pass"] = {
            "basis": check_text(raw.get("common_basis"), 300),
            "minimum_after_mm": max(
                final_interval(item["label"])[0] for item in cylinders.values()
            ),
        }
    return request


def grip_mismatch(cylinders, clamped, name):
    # A fixture description must not assign a different diameter to the jaws.
    grip = re.search(
        r"(?:зажим|закреп\w*|патрон\w*)[^.;]{0,40}?[⌀Ø∅]\s*(\d+(?:[.,]\d+)?)",
        name,
        re.IGNORECASE,
    )
    if grip:
        names = {
            decimal(match[1])
            for key in clamped
            if (match := TARGET.search(cylinders[key]["label"]))
        }
        if decimal(grip[1]) not in names:
            labels = ", ".join(
                key + " " + cylinders[key]["label"] for key in sorted(clamped)
            )
            return f"Зажим за Ø{grip[1]} противоречит выбранным зонам {labels}"
    return ""


def clamping(group, cylinders, ids, name):
    clamped = known_ids(group.get("clamped_ids"), cylinders, limit=100)
    if not clamped or clamped != group["clamped_ids"]:
        return None
    if set(clamped).intersection(ids) or grip_mismatch(
        cylinders, clamped, name
    ):
        return None
    return clamped


def fixture_name(group, cylinders):
    """Render the contact zone without treating a drawing size as stock size."""
    fixture = group.get("fixture")
    if not isinstance(fixture, str) or fixture not in FIXTURES:
        return ""
    if set(group) != {"fixture", "clamped_ids", "surface_ids"}:
        return ""
    ids = known_ids(group["clamped_ids"], cylinders, limit=1)
    if len(ids) != 1 or ids != group["clamped_ids"]:
        return ""
    key = ids[0]
    return f"{FIXTURES[fixture]} · зажим в зоне {key} ({cylinders[key]['label']} по чертежу)"


def expand_setups(proposal, cylinders):
    """Unpack an explicit two-grip strategy selected by the planner."""
    groups = proposal.get("setups")
    if not isinstance(groups, list) or not groups:
        return []
    if "strategy" not in proposal:
        return groups
    if proposal["strategy"] != "defer_grip" or len(groups) != 2:
        return []
    checked = []
    for group in groups:
        if not isinstance(group, dict) or set(group) != {"fixture", "grip"}:
            return []
        grip = group["grip"]
        if not isinstance(grip, str) or grip not in cylinders:
            return []
        checked.append({"fixture": group["fixture"], "clamped_ids": [grip]})
    held = groups[0]["grip"]
    checked[0]["surface_ids"] = [key for key in cylinders if key != held]
    checked[1]["surface_ids"] = [held]
    return checked


def setup_groups(proposal, cylinders, variant):
    groups = expand_setups(proposal, cylinders)
    seen = set()
    checked = []
    for group in groups:
        if not isinstance(group, dict):
            return []
        name = (
            fixture_name(group, cylinders)
            if "fixture" in group
            else check_text(group.get("name"), 200)
        )
        ids = known_ids(group.get("surface_ids"), cylinders, limit=100)
        if not name or (variant and variant.conflicts(name)):
            return []
        if not ids or ids != group["surface_ids"] or seen.intersection(ids):
            return []
        clamped = clamping(group, cylinders, ids, name)
        if not clamped:
            return []
        seen.update(ids)
        setup = {"name": name, "surface_ids": ids, "clamped_ids": clamped}
        if "fixture" in group:
            setup["fixture"] = group["fixture"]
        checked.append(setup)
    return checked if seen == set(cylinders) else []


def angles(text):
    numbers = re.findall(
        r"(\d+(?:[.,]\d+)?)\s*[xх×•*]\s*(\d+)\s*°", text, flags=re.IGNORECASE
    )
    return {(size.replace(",", "."), angle) for size, angle in numbers}


def contact_sizes(operation):
    """Track the nominal workpiece diameter at each planned grip, before its cuts."""
    review = operation.get("scope_review", {})
    groups = review.get("setups", [])
    fields = operation.get("calculation", {}).get("fields", {})
    setups = fields.get("setups", [])
    if not groups or len(groups) != len(setups):
        return []
    current = {}
    for setup in setups:
        for step in setup["transitions"]:
            key = step.get("surface_id")
            if not key or key in current or step.get("zones"):
                return []
            current[key] = step.get("before")
    contacts = []
    for group, setup in zip(groups, setups, strict=True):
        cuts = {step["surface_id"] for step in setup["transitions"]}
        held = group["clamped_ids"]
        if cuts != set(group["surface_ids"]) or cuts.intersection(held):
            return []
        contacts.append(
            {
                "fixture": group.get("fixture"),
                "diameters_mm": {key: current.get(key) for key in held},
                "cuts": sorted(cuts),
            }
        )
        for step in setup["transitions"]:
            current[step["surface_id"]] = step.get("after")
    return contacts


def moved_callouts_match(action, refs, drawing):
    labels = " ".join(drawing[ref] for ref in refs)
    if angles(action) != angles(labels):
        return False
    for pattern in (
        r"\b[RР]\s*(\d+(?:[.,]\d+)?)",
        r"[⌀Ø∅]\s*(\d+(?:[.,]\d+)?)",
    ):
        required = {
            decimal(value)
            for value in re.findall(pattern, action, re.IGNORECASE)
        }
        actual = {
            decimal(value)
            for value in re.findall(pattern, labels, re.IGNORECASE)
        }
        if not required.issubset(actual):
            return False
    explicit = set(re.findall(r"\b(?:pdf|text|sheet)\d+\b", action))
    return explicit.issubset(refs)


def replacement_reason(proposal):
    """Require an explicit, unambiguous decision and keep its justification."""
    flags = [
        proposal[key]
        for key in ("replace_common_pass", "common_pass_replaced")
        if key in proposal
    ]
    if not flags or any(value is not True for value in flags):
        return ""
    if "common_pass_reason" in proposal or "common_pass_replaced" in proposal:
        return check_text(proposal.get("common_pass_reason"), 600)
    return check_text(proposal.get("reason"), 600)


def separate_work(raw, request, proposal, variant):
    if not isinstance(proposal, dict):
        return None
    if "common_pass" in request and not replacement_reason(proposal):
        return None
    reason = check_text(proposal.get("reason"), 600)
    work = proposal.get("work")
    groups = setup_groups(proposal, request["cylinders"], variant)
    if (
        not reason
        or proposal.get("independent") is not True
        or re.search(
            r"\bнеразделим|\bне обрабатывается\b", reason, re.IGNORECASE
        )
        or not groups
        or not isinstance(work, dict)
        or set(work) != set(request["work"])
    ):
        return None
    before = []
    after = []
    moved = set()
    for key, action in request["work"].items():
        row = work[key]
        if not isinstance(row, dict):
            return None
        setup = check_text(row.get("setup"), 200)
        refs = known_ids(row.get("drawing_refs"), request["drawing"], limit=32)
        position = row.get("position")
        if (
            position not in ("before", "after")
            or not refs
            or refs != row["drawing_refs"]
            or not setup
            or (variant and variant.conflicts(setup))
        ):
            return None
        if not moved_callouts_match(action, refs, request["drawing"]):
            return None
        moved.update(refs)
        selected = before if position == "before" else after
        selected.append(
            {
                "kind": "turning",
                "action": action,
                "drawing_refs": refs,
                "surface_ids": [],
                "setup": setup,
                "checks": [
                    "Уточнить отдельный переход и режим обработки",
                    reason,
                ],
                "searches": raw.get("searches", []),
                "separate_cut": True,
            }
        )
    longitudinal = {
        **raw,
        "action": request["longitudinal"],
        "setups": groups,
        "setup": groups[0]["name"],
        "drawing_refs": [
            key
            for key in raw["drawing_refs"]
            if isinstance(key, str) and key not in moved
        ],
        "scope_review": {
            "original": raw["action"],
            "reason": reason,
            "setups": groups,
            "strategy": proposal.get("strategy"),
        },
    }
    if "common_pass" in request:
        longitudinal["common_pass"] = False
        longitudinal.pop("common_basis", None)
        longitudinal["scope_review"]["replaced_common_pass"] = {
            **request["common_pass"],
            "reason": replacement_reason(proposal),
        }
    return [*before, longitudinal, *after]


def bind_extra_surfaces(operations, surfaces):
    by_ref = {
        surface["dimension_refs"][0]: surface["id"]
        for surface in surfaces
        if len(surface["dimension_refs"]) == 1
    }
    for op in operations:
        if not op.pop("separate_cut", False):
            continue
        for key in op["drawing_refs"]:
            if key not in by_ref:
                identity = f"S{len(surfaces) + 1:02}"
                surfaces.append(
                    {
                        "id": identity,
                        "name": op["action"][:140],
                        "source": "qwen",
                        "status": "needs_review",
                        "dimension_refs": [key],
                        "tolerance_refs": [],
                        "roughness_refs": [],
                        "requirement_refs": [],
                        "nitriding_refs": [],
                        "exclusion": "",
                    }
                )
                by_ref[key] = identity
            op["surface_ids"].append(by_ref[key])
        op["scope_hold"] = (
            "Подтвердить привязку и методику отдельного перехода"
        )


def review_grips(ask, requests, proposals):
    """Retry only inconsistent clamping IDs, never change the proposed cuts."""
    pending = {}
    for key, request in requests.items():
        proposal = proposals.get(key)
        if (
            not isinstance(proposal, dict)
            or proposal.get("independent") is not True
        ):
            continue
        groups = proposal.get("setups")
        if "strategy" in proposal:
            continue
        cylinders = request["cylinders"]
        issues = assignment_issues(groups, cylinders)
        if issues and all("Зажим за Ø" in message for message in issues):
            pending[key] = {
                "cylinders": cylinders,
                "setups": groups,
                "issues": issues,
            }
    if not pending:
        return proposals
    try:
        answer = ask({"stage": "grip_review", "operations": pending})
    except MODEL_ERRORS:
        return proposals
    choices = answer.get("operations") if isinstance(answer, dict) else None
    if not isinstance(choices, dict):
        return proposals
    result = dict(proposals)
    for key, request in pending.items():
        revised = deepcopy(proposals[key])
        groups = revised["setups"]
        ids = choices.get(key)
        if not isinstance(ids, list) or len(ids) != len(groups):
            continue
        for group, selected in zip(groups, ids, strict=True):
            group["clamped_ids"] = selected
        if not assignment_issues(groups, request["cylinders"]):
            revised["grip_review"] = {
                "previous": request["setups"],
                "issues": request["issues"],
            }
            result[key] = revised
    return result


def rejection_reasons(request, proposal):
    cylinders = request["cylinders"]
    assigned = expand_setups(proposal, cylinders)
    issues = assignment_issues(assigned, cylinders)
    if "common_pass" in request and not replacement_reason(proposal):
        issues.append("Не подтверждена замена общего прохода")
    work = proposal.get("work")
    if isinstance(work, dict):
        for key, action in request["work"].items():
            row = work.get(key)
            references = (
                row.get("drawing_refs") if isinstance(row, dict) else None
            )
            refs = known_ids(references, request["drawing"], limit=32)
            if (
                not refs
                or refs != references
                or not moved_callouts_match(action, refs, request["drawing"])
            ):
                issues.append(f"Проверить выноски работы {key} · {action}")
    return issues or ["Проверить зажим и обоснование разделения работ"]


def review_warnings(answer):
    rows = answer.get("checks") if isinstance(answer, dict) else None
    if not isinstance(rows, list):
        return []
    warnings = []
    for row in rows[:8]:
        if isinstance(row, dict):
            title = check_text(row.get("issue"), 180)
            detail = check_text(row.get("detail"), 800)
            message = " · ".join(filter(None, (title, detail)))
        else:
            message = check_text(row, 800)
        if message:
            warnings.append(message)
    return warnings


def review_turning_plan(
    ask,
    plan,
    surfaces,
    evidence,
    variant,
    maximum,
    *,
    audit=None,
    sources=None,
    revision=None,
):
    operations = plan["operations"]
    by_id = {row["id"]: row for row in surfaces}
    requests = {}
    for i, raw in enumerate(operations, 1):
        request = scope_request(raw, by_id, evidence)
        if request:
            requests[str(i)] = request
    stock = stock_request(plan, by_id, evidence, sources) if sources else None
    if len(operations) >= maximum:
        requests.clear()
    if not requests and not stock:
        return plan
    task = {"stage": "turning_scope", "operations": requests}
    if stock:
        task["stock"] = stock
    try:
        answer = ask(task)
    except MODEL_ERRORS:
        answer = {}
    proposals = answer.get("operations") if isinstance(answer, dict) else None
    if not isinstance(proposals, dict):
        proposals = {}
    if revision is None:
        proposals = review_grips(ask, requests, proposals)
    expanded = []
    available = maximum - len(operations)
    for i, original in enumerate(operations, 1):
        raw = deepcopy(original)
        for key in ("scope_review", "scope_hold", "separate_cut"):
            raw.pop(key, None)
        identity = str(i)
        request = requests.get(identity)
        split = None
        proposal = proposals.get(identity)
        if request and len(request["work"]) <= available:
            split = separate_work(raw, request, proposal, variant)
        if request and not split and audit is not None:
            problems = ["Нет согласованной схемы разделения работ"]
            if len(request["work"]) > available:
                problems = [
                    "Недостаточно места в маршруте для разделения работ"
                ]
            elif isinstance(proposal, dict):
                problems = rejection_reasons(request, proposal)
            audit[len(expanded)] = {
                "initial": request["initial_issues"],
                "rejected": problems,
                "proposal": proposal,
            }
        if split:
            if proposal.get("grip_review"):
                for row in split:
                    if "scope_review" in row:
                        row["scope_review"]["grip_review"] = proposal[
                            "grip_review"
                        ]
            bind_extra_surfaces(split, surfaces)
            available -= len(split) - 1
            expanded.extend(split)
        else:
            expanded.append(raw)
    result = {**plan, "operations": expanded}
    result.pop("scope_warnings", None)
    if warnings := review_warnings(answer):
        result["scope_warnings"] = warnings
    if revision is not None:
        revision["before"] = deepcopy(operations)
        if stock:
            proposal = (
                answer.get("stock") if isinstance(answer, dict) else None
            )
            revision["stock"] = revise_stock(
                result, stock, proposal, evidence, sources, variant
            )
        revision["after"] = deepcopy(expanded)
    return result
