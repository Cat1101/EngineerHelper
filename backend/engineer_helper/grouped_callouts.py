import re
from statistics import median

from .thread_labels import thread_callout

GROUPED_CALLOUT = "grouped_callout_crop"
HOLE_DIAMETER = re.compile(
    r"[1-9][0-9]{0,3}\s*отв\.?\s*⌀\s*[0-9]+(?:[.,][0-9]+)?(?:\s*[A-Za-z]+[0-9]+)?",
    re.IGNORECASE,
)


def align(first, second):
    reference_box = first["box"]
    candidate_box = second["box"]
    reference = reference_box[3] - reference_box[1]
    height = candidate_box[3] - candidate_box[1]
    reference_center = (reference_box[1] + reference_box[3]) / 2
    candidate_center = (candidate_box[1] + candidate_box[3]) / 2
    return (
        0.65 * reference <= height <= 1.55 * reference
        and abs(reference_center - candidate_center) <= 0.325 * reference
    )


def covered(first, second, threshold):
    left, top, right, bottom = first
    x1, y1, x2, y2 = second
    area = (right - left) * (bottom - top)
    overlap = max(0, min(right, x2) - max(left, x1)) * max(
        0, min(bottom, y2) - max(top, y1)
    )
    return area > 0 and overlap >= threshold * area


def propose_lines(regions):
    text = sorted(
        (
            region
            for region in regions
            if region["class"] == "scan_text"
            and region["confidence"] >= 0.45
            and region["box"][2] - region["box"][0]
            >= 0.5 * (region["box"][3] - region["box"][1])
        ),
        key=lambda region: (region["box"][0], region["box"][1]),
    )
    existing = [
        region["box"]
        for region in regions
        if region["class"] in {"dimension", "hole_callout"}
    ]
    proposals = []
    for index, first in enumerate(text):
        x1, y1, x2, y2 = first["box"]
        height = y2 - y1
        right = x2
        members = [first]
        for region in text[index + 1 :]:
            left, _, end, _ = region["box"]
            if left - right > height:
                break
            if end - x1 > 11 * height or end <= right + 0.22 * height:
                continue
            if align(first, region):
                members.append(region)
                right = end
        if len(members) < 3 or right - x1 < 4.2 * height:
            continue
        top = min(item["box"][1] for item in members)
        bottom = max(item["box"][3] for item in members)
        box = [x1, top, right, bottom]
        if any(covered(box, area, 0.83) for area in existing):
            continue
        if any(covered(box, item["box"], 0.86) for item in proposals):
            continue
        proposals.append(
            {
                "class": GROUPED_CALLOUT,
                "box": box,
                "confidence": median(item["confidence"] for item in members),
                "task": "text",
            }
        )
    return sorted(proposals, key=lambda item: -item["confidence"])[:40]


def resolved_callout(raw):
    thread = thread_callout(raw)
    return bool((thread and thread["count"]) or HOLE_DIAMETER.fullmatch(raw))
