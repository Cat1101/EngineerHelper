"""Find candidate shaft zones from dimension arrows and paired contour lines."""

import re
from collections import defaultdict
from statistics import median

from .axial_lengths import axial_spans, length_candidates
from .route_plan import positive

DIAMETER = re.compile(r"^[Ø⌀∅]\s*(\d+(?:[.,]\d+)?)")


def profile_lines(page, size):
    width, height = size
    sx, sy = width / page.width, height / page.height
    result = []
    for line in page.lines:
        if line["height"] > 0.1 or line["width"] * sx < width / 180:
            continue
        if not line.get("linewidth"):
            continue
        y = round((line["top"] - page.bbox[1]) * sy)
        result.append(
            (
                round(line["x0"] * sx),
                y,
                round(line["x1"] * sx),
                y + 1,
                line["linewidth"],
            )
        )
    return result


def shaft_axis(evidence):
    axes = []
    for key, item in evidence.items():
        binding = item.get("binding", {})
        match = DIAMETER.match(item["label"])
        if (
            not match
            or binding.get("kind") != "diameter"
            or binding.get("direction") != "vertical"
        ):
            continue
        diameter = positive(match[1])
        if not diameter:
            continue
        first, last = sorted(point[1] for point in binding["path"])
        axes.append(((first + last) / 2, (last - first) / diameter, key))
    groups = []
    for center, scale, _ in axes:
        group = [
            row
            for row in axes
            if abs(row[0] - center) <= 2
            and abs(row[1] - scale) <= 0.02 * scale
        ]
        if len(group) >= 2:
            groups.append(group)
    if not groups:
        return None
    best = max(groups, key=len)
    if any(len(group) == len(best) and group != best for group in groups):
        return None
    return {
        "center": median(row[0] for row in best),
        "width": max(
            abs(path[0][1] - path[1][1])
            for _, _, key in best
            for path in [evidence[key]["binding"]["path"]]
        ),
        "scale": median(row[1] for row in best),
        "refs": [row[2] for row in best],
    }


def symmetric_runs(lines, center):
    if not lines:
        return
    thin = min(line[4] for line in lines)
    by_height = defaultdict(list)
    for start, y, end, _, weight in lines:
        if weight > thin * 1.5:
            by_height[y].append((start, end))
    for y, intervals in by_height.items():
        if y >= center:
            continue
        opposite = round(2 * center - y)
        for start, end in intervals:
            for level in range(opposite - 2, opposite + 3):
                for left, right in by_height.get(level, []):
                    overlap = max(start, left), min(end, right)
                    if overlap[1] - overlap[0] > 4:
                        yield level - y, overlap


def matching_spans(spans, run, scale):
    choices = []
    for span in spans:
        left, right = span["ends"]
        if span["axis"] != "horizontal":
            continue
        if abs((right - left) - span["mm"] * scale) > max(
            3, (right - left) * 0.02
        ):
            continue
        if left > run[0] + 2 or right < run[1] - 2:
            continue
        excess = run[0] - left + right - run[1]
        if excess < (right - left) * 0.48:
            choices.append((excess, span))
    return [span for _, span in sorted(choices, key=lambda pair: pair[0])[:3]]


def axial_profile(evidence, lines):
    axis = shaft_axis(evidence)
    if not axis:
        return {}
    dimensions = length_candidates(evidence, {})
    spans = axial_spans(dimensions)
    runs = list(symmetric_runs(lines, axis["center"]))
    if not runs:
        return {}
    thin = min(line[4] for line in lines)
    zones = {}
    for key, item in evidence.items():
        match = DIAMETER.match(item["label"])
        if not match:
            continue
        nominal = positive(match[1])
        if not nominal:
            continue
        found = []
        for width, run in runs:
            if abs(nominal * axis["scale"] - width) > 2.5:
                continue
            middle = sum(run) / 2
            if any(
                left <= middle <= right
                and weight > thin * 1.5
                and width + 4
                < 2 * abs(y - axis["center"])
                <= axis["width"] + 3
                for left, y, right, _, weight in lines
            ):
                continue
            choices = matching_spans(spans, run, axis["scale"])
            if choices:
                found.append({"run": list(run), "spans": choices})
        if found:
            zones[key] = {"label": item["label"], "candidates": found[:4]}
    if len(zones) < 2:
        return {}
    return {"axis_refs": axis["refs"], "zones": zones, "review_required": True}
