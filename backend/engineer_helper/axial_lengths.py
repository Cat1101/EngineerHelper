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
        binding = record.get("binding", {})
        if (
            binding.get("kind") == "linear"
            and len(binding.get("path", [])) == 2
        ):
            axis = 0 if binding["direction"] == "horizontal" else 1
            options[key]["axis"] = binding["direction"]
            options[key]["ends"] = sorted(
                point[axis] for point in binding["path"]
            )
    return options


def axial_spans(candidates):
    """Offer exact differences only for aligned dimensions from a shared datum."""
    result = []
    bound = [(key, item) for key, item in candidates.items() if "ends" in item]
    for i, (key, first) in enumerate(bound):
        result.append(
            {
                "refs": [key],
                "axis": first["axis"],
                "ends": first["ends"],
                "mm": first["mm"],
            }
        )
        for other, second in bound[:i]:
            if first["axis"] != second["axis"]:
                continue
            for index in (0, 1):
                if abs(first["ends"][index] - second["ends"][index]) > 2:
                    continue
                ends = sorted(
                    [first["ends"][1 - index], second["ends"][1 - index]]
                )
                difference = abs(
                    Decimal(str(first["mm"])) - Decimal(str(second["mm"]))
                )
                if not difference or ends[1] - ends[0] <= 2:
                    continue
                result.append(
                    {
                        "refs": [key, other],
                        "axis": first["axis"],
                        "ends": ends,
                        "mm": float(difference),
                    }
                )
    return result


def axial_length(raw, candidates):
    refs = raw.get("length_refs")
    reason = check_text(raw.get("length_basis"), 300)
    if not reason or not isinstance(refs, list) or len(refs) not in (1, 2):
        return None
    if not all(isinstance(key, str) and key in candidates for key in refs):
        return None
    span = None
    if any("ends" in candidates[key] for key in refs):
        span = next(
            (
                item
                for item in axial_spans(candidates)
                if set(item["refs"]) == set(refs)
            ),
            None,
        )
        if not span:
            return None
    values = [Decimal(str(candidates[key]["mm"])) for key in refs]
    length = values[0]
    if len(values) == 2:
        length = abs(length - values[1])
    if not length:
        return None
    return {
        **({"axis": span["axis"], "ends": span["ends"]} if span else {}),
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
