"""Constrain an autonomous round-stock revision to the missing diameter."""

import re

from .finishing_allowance import declared_allowance
from .plant_resources import check_text
from .route_plan import positive, stock_review
from .surfaces import known_ids
from .time_coverage import final_interval


def stock_request(plan, surfaces, evidence, sources):
    stock = stock_review(plan, evidence, sources)
    if (
        stock["form"] != "round"
        or not stock["diameter"]
        or not stock["length"]
    ):
        return None
    requirements = []
    for row in plan["operations"]:
        if row.get("kind") != "turning" or row.get("turning_phase") != "rough":
            continue
        action = check_text(row.get("action"), 800)
        if not re.search(r"\bнаружн", action, re.IGNORECASE):
            continue
        allowance = declared_allowance(action) or {}
        for key in known_ids(row.get("surface_ids"), surfaces, limit=100):
            refs = surfaces[key]["dimension_refs"]
            if not refs:
                continue
            label = evidence[refs[0]]["label"]
            target = final_interval(label)
            if target:
                requirements.append(
                    {
                        "surface": key,
                        "ref": refs[0],
                        "label": label,
                        "exclusive_min_mm": target[0]
                        + allowance.get("min_diameter_mm", 0),
                    }
                )
    if not any(
        row["exclusive_min_mm"] >= stock["diameter"] for row in requirements
    ):
        return None
    return {"current": stock, "requirements": requirements}


def revise_stock(plan, request, proposal, evidence, sources, variant):
    """Retain the grade, length, references and work. Recompute mass from scratch."""
    previous = request["current"]
    event = {"before": previous, "proposal": proposal, "accepted": False}
    if not isinstance(proposal, dict) or set(proposal) != {
        "diameter",
        "reason",
        "tolerance",
    }:
        return event
    diameter = positive(proposal["diameter"])
    reason = check_text(proposal["reason"], 400)
    tolerance = check_text(proposal["tolerance"], 150)
    if not diameter or not reason or not tolerance:
        return event
    if variant and variant.conflicts(reason + " " + tolerance):
        return event
    if any(
        diameter <= row["exclusive_min_mm"] + 1e-8
        for row in request["requirements"]
    ):
        return event
    dimensions = f"Ø{diameter:g} × {previous['length']:g} мм"
    updated = {
        **plan["stock"],
        "diameter": diameter,
        "dimensions": dimensions,
        "basis": reason,
        "tolerance": tolerance,
        "mass_kg": None,
        "mass_basis": "",
    }
    checked = stock_review({"stock": updated}, evidence, sources)
    event["after"] = checked
    if checked["within_limits"] is not True or checked["missing"]:
        return event
    if previous["mass_kg"] and not checked["mass_kg"]:
        return event
    old = re.escape(f"{previous['diameter']:g}").replace(r"\.", "[.,]")
    pattern = re.compile(rf"([Ø⌀∅]\s*){old}(?!\d|[.,]\d)")
    changes = []
    for row in plan["operations"]:
        action = check_text(row.get("action"), 800)
        if pattern.search(action):
            if row["kind"] != "blank":
                return event
            changes.append((row, pattern.sub(rf"\g<1>{diameter:g}", action)))
    for row, action in changes:
        row["action"] = action
    plan["stock"] = updated
    plan["blank"] = f"{previous['material']} · круг {dimensions}. {reason}"
    event["accepted"] = True
    return event
