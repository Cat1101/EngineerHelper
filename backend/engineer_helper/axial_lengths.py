"""Evaluate length references chosen on the masked sheet, in millimetres."""

import re
from decimal import Decimal
from itertools import islice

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
        binding = record.get("binding") or record.get("axial_candidate", {})
        if (
            binding.get("kind") == "linear"
            and len(binding.get("path", [])) == 2
        ):
            axis = 0 if binding["direction"] == "horizontal" else 1
            options[key]["axis"] = binding["direction"]
            if binding.get("review_required"):
                options[key]["review_required"] = binding["original"]
            options[key]["ends"] = sorted(
                point[axis] for point in binding["path"]
            )
    anchored = {key: item for key, item in options.items() if "ends" in item}
    return anchored or options


def opposite_datums(bound):
    """Derive a gap from an overall dimension and two distances from opposite ends."""
    for key, overall in bound:
        start, end = overall["ends"]
        left = []
        right = []
        for ref, item in bound:
            if ref == key or overall["axis"] != item["axis"]:
                continue
            first, last = item["ends"]
            if abs(first - start) <= 2 and last < end - 2:
                left.append((ref, item))
            if abs(last - end) <= 2 and first > start + 2:
                right.append((ref, item))
        for left_ref, first in left:
            for right_ref, last in right:
                ends = [first["ends"][1], last["ends"][0]]
                if ends[1] - ends[0] <= 2:
                    continue
                gap = (
                    Decimal(str(overall["mm"]))
                    - Decimal(str(first["mm"]))
                    - Decimal(str(last["mm"]))
                )
                if gap > 0:
                    yield {
                        "refs": [key, left_ref, right_ref],
                        "axis": overall["axis"],
                        "ends": ends,
                        "mm": float(gap),
                    }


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
    result.extend(islice(opposite_datums(bound), 256))
    return result


def axial_length(raw, candidates):
    refs = raw.get("length_refs")
    reason = check_text(raw.get("length_basis"), 300)
    if not reason or not isinstance(refs, list) or len(refs) not in (1, 2, 3):
        return None
    if not all(isinstance(key, str) and key in candidates for key in refs):
        return None
    if len(set(refs)) != len(refs):
        return None
    if len(refs) == 3 and not all("ends" in candidates[key] for key in refs):
        return None
    span = None
    if any("ends" in candidates[key] for key in refs):
        span = next(
            (
                item
                for item in axial_spans({key: candidates[key] for key in refs})
                if set(item["refs"]) == set(refs)
            ),
            None,
        )
        if not span:
            return None
    ordered = span["refs"] if span else refs
    if len(ordered) == 2:
        ordered = sorted(
            ordered, key=lambda key: candidates[key]["mm"], reverse=True
        )
    values = [Decimal(str(candidates[key]["mm"])) for key in ordered]
    length = values[0] - sum(values[1:])
    if not length:
        return None
    return {
        **({"axis": span["axis"], "ends": span["ends"]} if span else {}),
        "mm": float(length),
        "refs": refs,
        "formula": " − ".join(
            f"{key} ({value:g})" for key, value in zip(ordered, values)
        ),
        "review_required": [
            candidates[key]["review_required"]
            for key in refs
            if candidates[key].get("review_required")
        ],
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
