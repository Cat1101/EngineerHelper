"""Evaluate length references chosen on the masked sheet, in millimetres."""

import re
from decimal import Decimal

from .plant_resources import check_text
from .route_plan import positive

LINEAR = re.compile(
    r"(\d+(?:[.,]\d+)?)"
    r"(?:\s*±\s*\d+(?:[.,]\d+)?|\([+−\d.,/ \-]+\))?\*?"
)


def length_candidates(evidence, stock):
    options = {}
    for key, record in evidence.items():
        if record.get("status") == "zone" or not record.get("box"):
            continue
        if key.startswith("text"):
            continue
        match = LINEAR.fullmatch(record["label"].strip())
        if not match:
            continue
        value = positive(match[1])
        if not value or (stock.get("length") and value > stock["length"]):
            continue
        options[key] = {
            "mm": value,
            "box": record["box"],
            "label": record["label"],
        }
    return options


def axial_length(raw, candidates):
    refs = raw.get("length_refs")
    reason = check_text(raw.get("length_basis"), 300)
    if not reason or not isinstance(refs, list) or len(refs) not in (1, 2):
        return None
    if not all(isinstance(key, str) and key in candidates for key in refs):
        return None
    values = [Decimal(str(candidates[key]["mm"])) for key in refs]
    length = values[0]
    if len(values) == 2:
        length = abs(length - values[1])
    if not length:
        return None
    return {
        "mm": float(length),
        "refs": refs,
        "formula": " − ".join(
            f"{key} ({value:g})" for key, value in zip(refs, values)
        ),
        "reason": reason,
    }


def check_length(step, raw, candidates, issues):
    step["length"] = None
    result = axial_length(raw, candidates)
    if not result:
        issues.append(
            "Не задана осевая длина ступени с привязкой к размерной линии"
        )
        return
    step["length"] = result["mm"]
    step["length_source"] = result
