"""Offer the model a read-only view of the local result."""

import re

from .plant_resources import MODEL_ERRORS, check_text


def explanation_text(value):
    text = check_text(value, 1200)
    if not text or re.search(r"https?://", text):
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return next(
        (
            part
            for part in sentences
            if not re.search(r"[\d%]", part) and 12 <= len(part) <= 300
        ),
        "",
    )


def reviewed_inputs(operation, row):
    result = operation["calculation"]
    fields = result["fields"]
    gaps = row["missing"]
    priority = [
        item
        for item in gaps
        if "цепочк" in item or "прокат" in item or "нет перехода" in item
    ]
    return {
        "number": row["number"],
        "title": row["title"],
        "status": row["status"],
        "totals": {
            key: row[key] for key in ("piece", "setup", "batch", "unit")
        },
        "batch_size": row["batch_size"],
        "missing": list(dict.fromkeys(priority + gaps))[:8],
        "warnings": row["warnings"][:4],
        "references": fields.get("time_basis", {}).get("references", [])[:5],
        "conditions": fields.get("conditions"),
        "steps": sum(len(setup["transitions"]) for setup in fields["setups"]),
    }


def explain_results(ask, draft):
    rows = draft["standard"]["rows"]
    requests = [
        reviewed_inputs(op, row)
        for op, row in zip(draft["operations"], rows)
        if op.get("calculation")
    ]
    if not requests:
        return
    try:
        answer = ask({"stage": "explain", "operations": requests})
    except MODEL_ERRORS:
        answer = {}
    if not isinstance(answer, dict):
        answer = {}
    for operation in draft["operations"]:
        if not operation.get("calculation"):
            continue
        comment = explanation_text(answer.get(operation["number"]))
        if comment:
            operation["explanation"] = comment
