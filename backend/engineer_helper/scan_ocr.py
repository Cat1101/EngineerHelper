import re
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .grouped_callouts import GROUPED_CALLOUT
from .line_ocr import crop_line
from .ocr_refinement import dimension_readings


NUMERIC_CLASSES = {"dimension", "deviation", "hole_callout", "gdt_value"}
SCAN_NUMBER = re.compile(
    r"(?:\d+\s*(?:отв\.?|x|×)\s*)?"
    r"[⌀Øφ∅RrMm±+−-]?\s*\d+(?:[.,]\d+)?"
    r"[\dA-Za-zА-Яа-я⌀±+−\-.,°×xХх*/ :()]{0,32}"
)
BASE_NUMBER = re.compile(
    r"[⌀Øφ∅]?[0-9]+(?:[.,][0-9]+)?[A-Za-zА-Яа-я]{0,4}[0-9]{0,2}"
)
DEVIATION = re.compile(r"[+−-]?[0-9]+(?:[.,][0-9]+)?")
VIEW_SCALE = re.compile(
    r"\(?\s*\d+(?:[.,]\d+)?\s*[:∶：]\s*\d+(?:[.,]\d+)?\s*\)?"
)
DIAMETER = str.maketrans({"φ": "⌀", "ϕ": "⌀", "Ø": "⌀", "ø": "⌀", "∅": "⌀"})


@dataclass(frozen=True)
class Sign:
    left: int
    top: int
    width: int
    height: int
    symbol: str

    @property
    def center_y(self):
        return self.top + self.height / 2


def intersection_ratio(first, second):
    left = max(first[0], second[0])
    top = max(first[1], second[1])
    right = min(first[2], second[2])
    bottom = min(first[3], second[3])
    intersection = max(0, right - left) * max(0, bottom - top)
    first_area = (first[2] - first[0]) * (first[3] - first[1])
    second_area = (second[2] - second[0]) * (second[3] - second[1])
    smaller = min(first_area, second_area)
    larger = max(first_area, second_area)
    if not smaller:
        return 0
    if larger > 2.4 * smaller:
        return 0
    return intersection / smaller


def add_scan_regions(original, new):
    regions = [dict(item) for item in original]
    for candidate in sorted(new, key=lambda item: -item["confidence"]):
        comparable = [
            item
            for item in regions
            if item["class"] == candidate["class"]
            or candidate["class"] == "scan_text"
            and item["class"] in NUMERIC_CLASSES
        ]
        duplicate = next(
            (
                item
                for item in comparable
                if intersection_ratio(item["box"], candidate["box"]) >= 0.72
            ),
            None,
        )
        if duplicate is None:
            regions.append(candidate)
        elif "polygon" in candidate and "polygon" not in duplicate:
            duplicate["polygon"] = candidate["polygon"]
    return regions


def tiled_text(files, weights, device, overview_weights=None):
    from ultralytics import YOLO

    candidates = {path.name: [] for path in files}
    scans = [str(path) for path in files]
    model = YOLO(weights)
    for tile, size in ((704, 1280), (416, 1024)):
        print(f"YOLO · поиск размеров, фрагмент {tile}px", flush=True)
        results = model.predict(
            scans,
            imgsz=size,
            tile=tile,
            tile_overlap=0.28,
            batch=1,
            conf=0.18,
            max_det=3000,
            stream=True,
            verbose=False,
            device=device,
        )
        for result in results:
            records = candidates[Path(result.path).name]
            for (
                left,
                top,
                right,
                bottom,
                score,
                label,
            ) in result.boxes.data.cpu().tolist():
                name = result.names[int(label)]
                if name in NUMERIC_CLASSES:
                    records.append(
                        {
                            "task": "text",
                            "class": name,
                            "origin": "eskd_tile",
                            "box": [left, top, right, bottom],
                            "confidence": score,
                        }
                    )
    del model
    if overview_weights is None:
        return candidates

    model = YOLO(overview_weights)
    for tile, size in ((False, 1280), (704, 1024)):
        print(
            f"YOLO26-Text · {'фрагменты' if tile else 'полный лист'}",
            flush=True,
        )
        results = model.predict(
            scans,
            imgsz=size,
            tile=tile,
            tile_overlap=0.28,
            batch=1,
            conf=0.2,
            max_det=3000,
            stream=True,
            verbose=False,
            device=device,
        )
        for result in results:
            if result.obb is None:
                continue
            records = candidates[Path(result.path).name]
            width, height = result.orig_shape[1], result.orig_shape[0]
            coords = result.obb.xyxy.cpu().tolist()
            polygons = result.obb.xyxyxyxy.cpu().tolist()
            confidence = result.obb.conf.cpu().tolist()
            for box, polygon, score in zip(coords, polygons, confidence):
                x1, y1, x2, y2 = box
                if x2 - x1 < 3 or y2 - y1 < 3:
                    continue
                records.append(
                    {
                        "task": "text",
                        "class": "scan_text",
                        "origin": "scene_text",
                        "box": [
                            max(0, x1),
                            max(0, y1),
                            min(width, x2),
                            min(height, y2),
                        ],
                        "polygon": polygon,
                        "confidence": score,
                    }
                )
    return candidates


def normalize_scan_diameter(text):
    return re.sub(r"^[ФΦ](?=\s*\d)", "⌀", text).strip().translate(DIAMETER)


def is_view_scale(text):
    return bool(VIEW_SCALE.fullmatch(text.strip()))


class PaddleScanReader:
    def __init__(self, path):
        from ultralytics.solutions.ocr import TextRecognizer

        if not Path(path).is_file():
            raise FileNotFoundError(path)
        self.recognizer = TextRecognizer(
            str(Path(path).resolve()), device="cpu"
        )

    def read(self, kind, crops):
        images = []
        indices = []
        readings = [("", 0.0)] * len(crops)
        for index, crop in enumerate(crops):
            if not crop.size:
                continue
            extra_width = max(crop.shape[0] - crop.shape[1], 0)
            padded = cv2.copyMakeBorder(
                crop, 2, 2, 2, 2 + extra_width, cv2.BORDER_CONSTANT, value=245
            )
            images.append(cv2.cvtColor(padded, cv2.COLOR_GRAY2BGR))
            indices.append(index)
        if not images:
            return readings
        for index, (text, score) in zip(indices, self.recognizer(images)):
            readings[index] = (normalize_scan_diameter(text), score)
        return readings


def rectified_crop(gray, polygon):
    points = np.float32(polygon)
    dimensions = [
        np.linalg.norm(points[(i + 1) % 4] - start)
        for i, start in enumerate(points)
    ]
    if dimensions[1] > dimensions[0]:
        points = np.roll(points, -1, axis=0)
        dimensions = dimensions[1:] + dimensions[:1]
    width = max(2, round(max(dimensions[0], dimensions[2])))
    height = max(2, round(max(dimensions[1], dimensions[3])))
    target = np.float32(
        [[2, 2], [width + 1, 2], [width + 1, height + 1], [2, height + 1]]
    )
    transform = cv2.getPerspectiveTransform(points, target)
    return cv2.warpPerspective(
        gray, transform, (width + 4, height + 4), borderValue=250
    )


def sign_shape(mask):
    height, width = mask.shape
    if width >= 2.0 * height and height <= 8:
        if mask.mean() >= 0.32:
            return "-"
    if min(width, height) >= 5 and 0.55 <= width / height <= 1.7:
        horizontal = mask.mean(axis=1)
        vertical = mask.mean(axis=0)
        y = int(np.argmax(horizontal))
        x = int(np.argmax(vertical))
        if (
            horizontal[y] >= 0.67
            and vertical[x] >= 0.60
            and 0.16 < y / height < 0.84
            and 0.16 < x / width < 0.84
        ):
            return "+"
    return None


def has_deviation_digits(components, upper, lower):
    gap = lower.center_y - upper.center_y
    start = max(upper.left + upper.width, lower.left + lower.width)
    digits = [
        top + height / 2
        for left, top, width, height, area in components
        if left >= start - 1
        and gap * 0.45 <= height <= gap * 1.65
        and width >= 3
        and area >= height
    ]
    return all(
        any(abs(center - sign.center_y) <= gap * 0.47 for center in digits)
        for sign in (upper, lower)
    )


def stacked_geometry(gray):
    height, width = gray.shape
    if height < 17 or width < 32 or width / height < 1.33:
        return None
    binary = cv2.threshold(
        gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU
    )[1]
    _, labels, components, _ = cv2.connectedComponentsWithStats(
        binary, connectivity=8
    )
    signs = []
    for index, (left, top, w, h, area) in enumerate(components[1:], 1):
        if not (
            width * 0.16 < left < width * 0.72
            and 3 <= w <= width * 0.24
            and 1 <= h < height * 0.42
            and area >= 6
        ):
            continue
        symbol = sign_shape(labels[top : top + h, left : left + w] == index)
        if symbol:
            signs.append(Sign(int(left), int(top), int(w), int(h), symbol))
    pairs = []
    for upper in signs:
        for lower in signs:
            distance = lower.center_y - upper.center_y
            alignment = abs(upper.left - lower.left)
            if (
                alignment > max(3, width * 0.065)
                or not height * 0.20 < distance < height * 0.68
            ):
                continue
            if upper.top + upper.height > lower.top + 2:
                continue
            if not has_deviation_digits(components[1:], upper, lower):
                continue
            pairs.append((alignment, upper.left, upper.top, upper, lower))
    if not pairs:
        return None
    _, _, _, upper, lower = min(pairs, key=lambda item: item[:3])
    split = round((upper.center_y + lower.center_y) / 2)
    start = min(upper.left, lower.left)
    prefix_end = start
    end = width
    wraps = []
    height_gap = lower.center_y - upper.center_y
    for left, top, w, h, _ in components[1:]:
        if (
            h < height_gap * 0.82
            or top > upper.center_y + height_gap * 0.25
            or top + h < lower.center_y - height_gap * 0.25
        ):
            continue
        if w > height * 0.34:
            continue
        if width * 0.82 < left < width - 2:
            wraps.append("right")
        if start - height * 0.30 < left < start and left > width * 0.25:
            prefix_end = min(prefix_end, int(left) + 2)
            wraps.append("left")
    if end - start < 13 or prefix_end <= 4:
        return None
    return upper, lower, split, prefix_end, end, len(set(wraps)) == 2


def read_deviation(text, sign):
    text = re.sub(r"\s+", "", text).translate(
        str.maketrans({"−": "-", "–": "-"})
    )
    if not DEVIATION.fullmatch(text):
        return None
    if text.startswith(("+", "-")):
        return text if text[0] == sign else None
    return sign + text


def extract_stacks(gray, regions, single):
    candidates = []
    for region in regions:
        key = region["id"]
        line = single.get(key, {})
        raw = line.get("raw", "")
        if "±" in raw or is_view_scale(raw):
            continue
        box = region["box"]
        rotation = line.get("rotation", 0)
        if line.get("rectified") and box[3] - box[1] > (box[2] - box[0]) * 1.3:
            rotation = 90
        gray_crop = crop_line(gray, box, rotation)
        geometry = stacked_geometry(gray_crop) if gray_crop.size else None
        if geometry is None and region["class"] == "dimension":
            left, top, right, bottom = box
            pad = min(9, max(3, round(min(right - left, bottom - top) / 4)))
            if rotation in (-90, 90):
                box = (left - pad, top, right + pad, bottom)
            else:
                box = (left, top - pad, right, bottom + pad)
            gray_crop = crop_line(gray, box, rotation)
            geometry = stacked_geometry(gray_crop) if gray_crop.size else None
        if geometry is None:
            continue
        upper, lower, split, prefix_end, end, parenthesized = geometry
        start = min(upper.left, lower.left)
        crops = (
            gray_crop[:, :prefix_end],
            gray_crop[: split + 1, max(0, start - 1) : end],
            gray_crop[max(0, split - 1) :, max(0, start - 1) : end],
        )
        candidates.append(
            (key, crops, upper.symbol, lower.symbol, parenthesized, rotation)
        )
    return candidates


def read_stacked_dimensions(gray, regions, single, reader, cyrillic_reader):
    candidates = extract_stacks(gray, regions, single)
    texts = reader.read(
        "dimension", [crop for item in candidates for crop in item[1]]
    )
    prefixes = (
        cyrillic_reader.read(
            "dimension", [item[1][0] for item in candidates if item[4]]
        )
        if cyrillic_reader
        else []
    )
    alternatives = iter(prefixes)
    stacks = {}
    for index, (
        key,
        _,
        sign_upper,
        sign_lower,
        parenthesized,
        rotation,
    ) in enumerate(candidates):
        (nominal, base_score), (upper, upper_score), (lower, lower_score) = (
            texts[index * 3 : index * 3 + 3]
        )
        nominal = nominal.strip().strip("(").translate(DIAMETER)
        confirmed_prefix = not parenthesized or not re.search(
            r"[A-Za-zА-Яа-я]", nominal
        )
        if cyrillic_reader and parenthesized:
            alternative, score = next(alternatives)
            alternative = alternative.strip().strip("(").translate(DIAMETER)
            if (
                re.search(r"[А-Яа-я]", alternative)
                and BASE_NUMBER.fullmatch(alternative)
                and score >= 0.62
            ):
                nominal, base_score = alternative, score
                confirmed_prefix = True
        upper = read_deviation(upper, sign_upper)
        lower = read_deviation(lower, sign_lower)
        if nominal and not BASE_NUMBER.fullmatch(nominal):
            nominal = ""
        confidence = min(base_score, upper_score, lower_score)
        stack = {
            "nominal": nominal,
            "upper": upper,
            "lower": lower,
            "confidence": confidence,
            "rotation": rotation,
            "nominal_needs_review": not confirmed_prefix,
        }
        if (
            nominal
            and upper
            and lower
            and confirmed_prefix
            and confidence >= 0.65
        ):
            tail = upper + "/" + lower
            stack["raw"] = nominal + (f"({tail})" if parenthesized else tail)
        stacks[key] = stack
    return stacks


def read_scan_dimensions(drawing, reader, cyrillic_reader=None, stacked=True):
    regions = [
        item
        for item in drawing.regions.values()
        if item["class"] in NUMERIC_CLASSES or item["class"] == "scan_text"
    ]
    from .vision import Drawing

    numeric = Drawing(
        drawing.path, [{**region, "class": "dimension"} for region in regions]
    )
    values = dimension_readings(numeric, reader)
    gray = np.asarray(drawing.image.convert("L"))
    oriented = [
        (index, rectified_crop(gray, item["polygon"]))
        for index, item in enumerate(regions, 1)
        if item.get("polygon")
    ]
    texts = reader.read(
        "dimension",
        [crop for _, crop in oriented]
        + [cv2.rotate(crop, cv2.ROTATE_180) for _, crop in oriented],
    )
    for options, (index, _) in zip(
        zip(texts[: len(oriented)], texts[len(oriented) :]), oriented
    ):
        raw, confidence = max(options, key=lambda item: item[1])
        key = f"r{index}"
        if (
            SCAN_NUMBER.fullmatch(raw)
            and confidence > values.get(key, {}).get("rank", 0) + 0.025
        ):
            values[key] = {
                "raw": raw,
                "confidence": confidence,
                "rank": confidence,
                "rotation": 0,
                "rectified": True,
            }
    values = {
        region["id"]: values[f"r{index}"]
        for index, region in enumerate(regions, 1)
        if f"r{index}" in values
    }
    if not stacked:
        return values
    for key, stack in read_stacked_dimensions(
        gray, regions, values, reader, cyrillic_reader
    ).items():
        value = values.setdefault(key, {})
        value["stack"] = stack
        if stack.get("raw"):
            value.update(
                raw=stack["raw"],
                rank=stack["confidence"],
                rotation=stack["rotation"],
                confidence=stack["confidence"],
            )
    return values


def eligible_scan_regions(regions, readings, threshold=0.72):
    for region_id, region in regions.items():
        kind = region["class"]
        if kind in NUMERIC_CLASSES:
            yield region
            continue
        if kind != "scan_text":
            continue
        reading = readings.get(region_id, {})
        raw = reading.get("raw", "")
        if (
            reading.get("rank", 0) >= threshold
            and SCAN_NUMBER.fullmatch(raw)
            and not is_view_scale(raw)
            and not re.search(r"[A-Za-zА-Яа-я]{4,}", raw)
        ):
            yield region


def near_dimension_arrow(box, arrows):
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    x, y = (left + right) / 2, (top + bottom) / 2
    span = max(width, height)
    for ax, ay, vertical in arrows:
        if vertical:
            if left - width <= ax <= right + width and abs(ay - y) <= span * 2:
                return True
        elif top - height <= ay <= bottom + height and abs(ax - x) <= span * 2:
            return True
    return False


def parallel_line_rotation(gray, box):
    # Extension lines can run just outside a tight text box.
    left, top, right, bottom = map(round, box)
    margin = round(min(right - left, bottom - top) / 3)
    if margin < 5:
        return None
    height, width = gray.shape
    pad = max(2, margin // 4)
    rows = slice(max(0, top - pad), min(height, bottom + pad))
    columns = slice(max(0, left - pad), min(width, right + pad))
    sides = (
        gray[rows, max(0, left - margin) : left],
        gray[rows, right : min(width, right + margin)],
        gray[max(0, top - margin) : top, columns].T,
        gray[bottom : min(height, bottom + margin), columns].T,
    )
    for rotation, band in zip((90, 90, 0, 0), sides):
        if band.shape[1] < margin:
            continue
        strokes = np.flatnonzero((band < 140).mean(axis=1) >= 0.85)
        if (
            len(strokes) >= 2
            and strokes[-1] - strokes[0] >= band.shape[0] * 0.5
        ):
            return rotation
    return None


def measurement_scan_regions(drawing, readings):
    protected = [
        region
        for region in drawing.regions.values()
        if region["class"]
        in {
            "table",
            "title_block",
            "specification",
            "technical_requirements",
            "side_columns",
            "roughness",
            "general_roughness",
            "tolerance_frame_grid",
        }
    ]
    dimension_boxes = [
        region["box"]
        for region in drawing.regions.values()
        if region["class"] in NUMERIC_CLASSES
    ]
    arrows = []
    if readings is None:
        for item in drawing.regions.values():
            if item["class"] == "arrow":
                left, top, right, bottom = item["box"]
                arrows.append(
                    (
                        (left + right) / 2,
                        (top + bottom) / 2,
                        bottom - top > right - left,
                    )
                )
    if readings is None:
        gray = np.asarray(drawing.image.convert("L"))
        candidates = (
            region
            for region in drawing.regions.values()
            if region["class"] in NUMERIC_CLASSES
            or region["class"] == GROUPED_CALLOUT
            or region["class"] == "scan_text"
            and (
                near_dimension_arrow(region["box"], arrows)
                or region["confidence"] >= 0.60
                and parallel_line_rotation(gray, region["box"]) is not None
            )
        )
    else:
        candidates = eligible_scan_regions(drawing.regions, readings)
    for region in candidates:
        x1, y1, x2, y2 = region["box"]
        x, y = (x1 + x2) / 2, (y1 + y2) / 2
        if any(
            block["box"][0] <= x <= block["box"][2]
            and block["box"][1] <= y <= block["box"][3]
            and not (
                readings is None
                and block["class"] == "technical_requirements"
                and near_dimension_arrow(region["box"], arrows)
            )
            for block in protected
        ):
            continue
        if region["class"] == "scan_text" and any(
            left <= x <= right and top <= y <= bottom
            for left, top, right, bottom in dimension_boxes
        ):
            continue
        yield region


def accepted_reading(reading):
    raw = reading.get("raw", "")
    if is_view_scale(raw):
        return False
    if reading.get("stack"):
        return bool(reading["stack"].get("raw"))
    return bool(raw) and reading.get("rank", 0) >= 0.72


def dimensions_for_card(
    drawing, readings, existing, *, prefer_qwen=False, excluded=()
):
    from .scan_card_skill import feature_for

    old_dimensions = {item["region"]: item for item in existing}
    values = []
    for region in measurement_scan_regions(drawing, readings):
        key = region["id"]
        if key in excluded:
            continue
        recognition = readings.get(key, {})
        previous = old_dimensions.get(key)
        stack = recognition.get("stack", {})
        if prefer_qwen and previous:
            if not stack.get("raw") or "/" in previous["raw"]:
                values.append(previous)
                continue
        if prefer_qwen and not stack.get("raw"):
            continue
        if not accepted_reading(recognition):
            continue
        raw = recognition["raw"]
        feature, kind = feature_for(raw)
        values.append(
            {
                "raw": raw,
                "region": key,
                "source": "pp_ocr_v6",
                "kind": kind,
                "feature": feature,
                "confidence": recognition["confidence"],
            }
        )
        if stack.get("raw"):
            values[-1]["deviations"] = stack
    return values
