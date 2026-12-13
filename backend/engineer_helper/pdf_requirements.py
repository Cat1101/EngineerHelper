"""Reassemble numbered drawing notes without renumbering PDF references."""

import re

from .drawing_variants import overlaps, project_box

NUMBERED = re.compile(r"^\d{1,3}[.)](?!\d)")
WORDS = re.compile(r"[а-яёa-z]{2}", re.IGNORECASE)
SUBITEM = re.compile(r"^[а-яa-z]\)", re.IGNORECASE)


def _continuation(first, previous, line):
    left, top, _, _ = line.box
    height = first.height
    indent = (left - first.box[0]) / height
    gap = (top - previous.box[3]) / height
    if not (-0.4 <= gap <= 0.65 and 0.7 <= line.height / height <= 1.4):
        return False
    if NUMBERED.match(line.text) or not WORDS.search(line.text):
        return False
    if SUBITEM.match(line.text) or SUBITEM.match(previous.text):
        return -0.3 <= indent <= 2.5
    return abs(indent) <= 0.4


def _with_exponent(line, nearby):
    # A raised digit can precede its own baseline in PDF reading order.
    if not re.search(r"\b[дсмк]?м$", line.text, re.IGNORECASE):
        return [line], line.text
    _, top, right, _ = line.box
    for digit in nearby:
        if (
            digit.text in ("2", "3")
            and digit.height < 0.85 * line.height
            and abs(digit.box[0] - right) < 0.45 * line.height
            and 0 < top - digit.box[1] < 0.7 * line.height
        ):
            return [line, digit], line.text + {"2": "²", "3": "³"}[digit.text]
    return [line], line.text


def _tolerances(first, lines):
    """Read stacked tolerance fractions only if both components are present."""
    members = [first]
    parts = [first.text]
    height = first.height
    top = first.box[1]
    while parts[-1].endswith("±"):
        right = members[-1].box[2]
        nearby = [
            item for item in lines if abs(item.box[0] - right) < 0.45 * height
        ]
        upper = [
            item
            for item in nearby
            if re.fullmatch(r"[IAА][TТ]\d{1,2}", item.text)
            and 0.3 < (top - item.box[1]) / height < 1
        ]
        lower = [
            item
            for item in nearby
            if item.text == "2" and 0.2 < (item.box[1] - top) / height < 0.8
        ]
        if len(upper) != 1 or len(lower) != 1:
            return [], []
        members.extend(upper + lower)
        parts.append(upper[0].text + "/2")
        tail = [
            item
            for item in lines
            if item.text.startswith(",")
            and item.text.endswith("±")
            and abs(item.box[1] - top) < 0.2 * height
            and abs(item.box[0] - upper[0].box[2]) < height
            and item.box[2] > right + height
        ]
        if len(tail) == 1:
            members.extend(tail)
            parts.append(tail[0].text)
    return members, parts


def _readable(parts):
    text = " ".join(" ".join(parts).split()).replace("\uf03e", ">")
    text = re.sub(r"\.(?=[А-ЯЁ])", ". ", text)
    return re.sub(r"\s*,(?=[а-яё])", ", ", text)


def requirement_groups(labels, scale):
    """Return full text, highlight and source lines for each wrapped note."""
    lines = sorted(
        (
            line
            for line in labels
            if line.glyphs[0].angle == 0 and line.height > 0
        ),
        key=lambda line: (line.box[1], line.box[0]),
    )
    groups = []
    for index, first in enumerate(lines):
        if not NUMBERED.match(first.text):
            continue
        members = [first]
        parts = [first.text]
        if first.text.endswith("±"):
            members, parts = _tolerances(first, lines)
            if not members:
                continue
        elif not WORDS.search(first.text):
            continue
        previous = first
        for pos in range(index + 1, len(lines)):
            line = lines[pos]
            if line.box[1] > previous.box[3] + 0.65 * first.height:
                break
            if not -0.4 <= (line.box[0] - first.box[0]) / first.height <= 2.5:
                continue
            if line.box[1] < previous.box[1] + 0.5 * first.height:
                continue
            if not _continuation(first, previous, line):
                break
            fragments, text = _with_exponent(line, lines[index:pos])
            members.extend(fragments)
            parts.append(text)
            previous = line
        if len(parts) < 2:
            continue
        sources = [
            {
                "label": item.text,
                "box": [
                    round(edge * scale[i % 2])
                    for i, edge in enumerate(item.box)
                ],
            }
            for item in members
        ]
        left, top, right, bottom = zip(*(item["box"] for item in sources))
        groups.append(
            {
                "box": [min(left), min(top), max(right), max(bottom)],
                "label": _readable(parts),
                "lines": sources,
            }
        )
    return groups


def visible_groups(groups, size, variant):
    masks = (
        [project_box(box, size) for box in variant.masks] if variant else []
    )
    return [
        group
        for group in groups
        if not any(overlaps(group["box"], mask) for mask in masks)
    ]


def line_key(item):
    return item["label"], tuple(item["box"])
