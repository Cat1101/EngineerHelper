import re

import cv2
import numpy as np

from .qwen_scan_skill import ask
from .scan_card_skill import instructions


TOLERANCES = {
    "coaxiality": "Допуск соосности",
    "runout": "Допуск биения",
    "total_runout": "Допуск полного биения",
    "perpendicularity": "Допуск перпендикулярности",
    "parallelism": "Допуск параллельности",
    "flatness": "Допуск плоскостности",
    "position": "Позиционный допуск",
    "circularity": "Допуск круглости",
}
TOLERANCE_VALUE = re.compile(r"[⌀Ø∅φФ]?\s*\d+(?:[.,]\d+)?")
ROUGHNESS = re.compile(r"(Ra|Rz)\s*(\d+(?:[.,]\d+)?)", re.I)


def dark_drawing(drawing):
    return (np.asarray(drawing.image).max(axis=2) < 140).astype(np.uint8)


def grid_sides(dark):
    height, width = dark.shape
    vertical = cv2.morphologyEx(
        dark, cv2.MORPH_OPEN, np.ones((max(10, height // 70), 1), np.uint8)
    )
    components = cv2.connectedComponentsWithStats(vertical)[2]
    groups = []
    for left, top, thickness, length, _ in components[1:]:
        if not (
            height * 0.012 < length < height * 0.075
            and thickness <= max(3, width // 175)
        ):
            continue
        x = int(left + thickness // 2)
        bottom = int(top + length - 1)
        group = next(
            (
                items
                for items in groups
                if abs(items[0][1] - top) <= 3
                and abs(items[0][2] - bottom) <= 3
            ),
            None,
        )
        if group is None:
            group = []
            groups.append(group)
        group.append((x, int(top), bottom))
    return groups


def add_tolerance_frames(drawing):
    dark = dark_drawing(drawing)
    blocked = [
        region["box"]
        for region in drawing.regions.values()
        if region["class"]
        in {
            "title_block",
            "table",
            "specification",
            "technical_requirements",
            "side_columns",
        }
    ]
    for group in grid_sides(dark):
        sides = sorted(group)
        left, top, bottom = sides[0]
        right = sides[-1][0]
        width, height = right - left, bottom - top
        if (
            len(sides) < 3
            or not 1.6 * height <= width <= 12 * height
            or width > drawing.image.width * 0.4
        ):
            continue
        x, y = (left + right) / 2, (top + bottom) / 2
        if any(x1 <= x <= x2 and y1 <= y <= y2 for x1, y1, x2, y2 in blocked):
            continue
        if not all(
            dark[max(0, edge - 2) : edge + 3, left : right + 1]
            .max(axis=0)
            .mean()
            > 0.93
            for edge in (top, bottom)
        ):
            continue
        key = f"r{len(drawing.regions)}"
        drawing.regions[key] = {
            "id": key,
            "class": "tolerance_frame_grid",
            "task": "layout",
            "box": [left, top, right + 1, bottom + 1],
            "confidence": 1.0,
        }


def read_annotations(client, drawing):
    regions = [
        item
        for item in drawing.regions.values()
        if item["class"]
        in {"tolerance_frame_grid", "general_roughness", "roughness_mark"}
    ]
    result = {"geometric_tolerances": [], "roughness": []}
    for start in range(0, len(regions), 6):
        batch = regions[start : start + 6]
        parts = [
            part
            for item in batch
            for part in drawing.image_parts(item["id"], enlarge=True)
        ]
        readings = ask(
            client,
            parts,
            650,
            instructions=instructions("machining-annotations.md"),
        )
        for item in batch:
            append_annotation(result, item, readings.get(item["id"]), drawing)
    return result


def concentric_circles(drawing, box):
    left, top, right, bottom = map(round, box)
    inner_right = min(right, left + bottom - top) - 3
    symbol = drawing.image.crop((left + 3, top + 3, inner_right, bottom - 3))
    mask = (np.asarray(symbol.convert("L")) < 160).astype(np.uint8)
    contours, hierarchy = cv2.findContours(
        mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
    )
    if hierarchy is None:
        return False
    for index in range(len(contours)):
        chain = []
        while index >= 0:
            chain.append(cv2.boundingRect(contours[index]))
            index = hierarchy[0][index][2]
        if len(chain) >= 4 and all(
            0.75 <= width / height <= 1.33 for _, _, width, height in chain[:4]
        ):
            return True
    return False


def append_annotation(result, region, reading, drawing):
    if not isinstance(reading, dict):
        return
    raw = reading.get("value")
    if not isinstance(raw, str):
        return
    raw = raw.strip()
    if region["class"] == "tolerance_frame_grid":
        code = (
            "coaxiality"
            if concentric_circles(drawing, region["box"])
            else reading.get("kind")
        )
        if (
            not isinstance(code, str)
            or code not in TOLERANCES
            or not TOLERANCE_VALUE.fullmatch(raw)
        ):
            return
        datums = reading.get("datums")
        if not isinstance(datums, list):
            return
        datums = [
            value.strip().replace("A", "А")
            for value in datums
            if isinstance(value, str)
            and re.fullmatch(r"[A-ZА-Я]", value.strip())
        ]
        raw = " | ".join(
            [raw.translate(str.maketrans("Ø∅φФ", "⌀⌀⌀⌀")), *datums]
        )
        result["geometric_tolerances"].append(
            {"region": region["id"], "raw": raw, "feature": TOLERANCES[code]}
        )
    else:
        found = ROUGHNESS.fullmatch(raw)
        if found:
            result["roughness"].append(
                {"region": region["id"], "raw": f"{found[1]} {found[2]}"}
            )
