import json
import re
from copy import deepcopy
from difflib import SequenceMatcher

import numpy as np
import requests
from PIL import Image, ImageOps

from .line_ocr import crop_line
from .report import normalized


DIMENSION = re.compile(r"[⌀Øφ∅\dRrMmSs±+−\-][⌀Øφ∅\w±+−\-.,°×xХх*/ :()]{0,40}")
NUMBERED_LINE = re.compile(r"^\s*\d{1,2}[.)]\s+")
DIAMETER_SYMBOLS = str.maketrans(
    {"φ": "⌀", "ϕ": "⌀", "Ø": "⌀", "ø": "⌀", "∅": "⌀"}
)
FIT = re.compile(r"([⌀]?\d+(?:[,.]\d+)?)\s*([A-Za-z]+)(\d{1,2})")
ENGINEERING_TOKEN = re.compile(
    r"[±∓+−]\s*(?:[A-Za-zА-Яа-я]+\s*)?\d+(?:[.,:/\-]\d+)*"
    r"|[A-Za-zА-Яа-яЁё]*\d+(?:[.,:/\-]\d+)*|[±∓*]"
)


def dimension_readings(drawing, model):
    regions = [
        item
        for item in drawing.regions.values()
        if item["class"] == "dimension"
    ]
    gray = np.asarray(drawing.image.convert("L"))
    horizontal_heights = [
        item["box"][3] - item["box"][1]
        for item in regions
        if item["box"][2] - item["box"][0]
        > 1.4 * (item["box"][3] - item["box"][1])
    ]
    line_height = (
        float(np.median(horizontal_heights)) if horizontal_heights else 14.0
    )
    all_crops = []
    options = []
    for region in regions:
        box = region["box"]
        width, height = box[2] - box[0], box[3] - box[1]
        preferred = (
            90 if height > width * 1.25 and height > line_height * 1.25 else 0
        )
        rotations = (0, 90, -90) if height > width * 0.9 else (0,)
        for rotation in rotations:
            all_crops.append(crop_line(gray, box, rotation))
            options.append((region["id"], rotation, preferred))

    chosen = {}
    for (region, rotation, preferred), (raw, confidence) in zip(
        options, model.read("dimension", all_crops)
    ):
        raw = raw.strip().translate(DIAMETER_SYMBOLS)
        if not DIMENSION.fullmatch(raw) or not any(
            char.isdigit() for char in raw
        ):
            continue
        rank = confidence - (0.12 if rotation != preferred else 0)
        if region in chosen and rank <= chosen[region]["rank"]:
            continue
        chosen[region] = {
            "raw": raw,
            "confidence": confidence,
            "rotation": rotation,
            "rank": rank,
        }
    return chosen


def requirement_readings(drawing, model):
    regions = [
        item
        for item in drawing.regions.values()
        if item["class"] == "tech_requirement"
    ]
    regions.sort(key=lambda item: (item["box"][1], item["box"][0]))
    gray = np.asarray(drawing.image.convert("L"))
    crops = [crop_line(gray, item["box"]) for item in regions]
    return [
        {"raw": value.strip(), "region": item["id"], "confidence": confidence}
        for item, (value, confidence) in zip(
            regions, model.read("requirement", crops)
        )
    ]


def aggregate_requirements(lines):
    grouped = []
    for line in lines:
        notation = line["raw"]
        number = NUMBERED_LINE.match(notation)
        text = notation[number.end() :].strip() if number else notation
        if (
            grouped
            and not number
            and not grouped[-1]["raw"].endswith((".", "!", "?"))
        ):
            grouped[-1]["raw"] += " " + text
            grouped[-1]["evidence"].append(line["region"])
        else:
            grouped.append(
                {
                    "raw": text,
                    "region": line["region"],
                    "evidence": [line["region"]],
                }
            )
    return grouped


def previous_crop_readings(notes):
    _, marker, payload = notes.rpartition("Чтение вырезок:")
    if not marker:
        return {}
    try:
        return json.loads(payload).get("dimensions", {})
    except (ValueError, AttributeError):
        return {}


def select_dimension(reading, previous):
    new_fit = FIT.fullmatch(reading)
    old_fit = FIT.fullmatch(previous or "")
    if (
        new_fit
        and old_fit
        and new_fit[1] == old_fit[1]
        and new_fit[3] == old_fit[3]
    ):
        if new_fit[2] != old_fit[2]:
            return previous, "fit_conflict"
    return reading, "line_ocr"


def reconcile_dimensions(card, drawing, ocr, prior_readings):
    source = card["dimensions"]
    selected = []
    claimed = set()
    for region in drawing.regions.values():
        if region["class"] != "dimension":
            continue
        identifier = region["id"]
        reading = ocr.get(identifier)
        same_region = next(
            (
                i
                for i, item in enumerate(source)
                if i not in claimed and item["region"] == identifier
            ),
            None,
        )
        if not reading or reading["rank"] < 0.72:
            if same_region is not None:
                selected.append(source[same_region])
                claimed.add(same_region)
            continue
        raw, origin = select_dimension(
            reading["raw"], prior_readings.get(identifier)
        )
        if origin == "fit_conflict":
            card["review"].append(
                f"Сверить посадку в {identifier}: OCR «{reading['raw']}», Qwen «{raw}»."
            )
        candidate = {
            "raw": raw,
            "region": identifier,
            "kind": "other",
            "feature": "Размерная надпись с чертежа",
            "source": origin,
            "confidence": round(reading["confidence"], 4),
        }
        matched = same_region
        if matched is None:
            matched = next(
                (
                    i
                    for i, item in enumerate(source)
                    if i not in claimed
                    and normalized(item["raw"]) == normalized(raw)
                    and drawing.regions[item["region"]]["class"] != "dimension"
                ),
                None,
            )
        if matched is not None:
            claimed.add(matched)
            previous_item = source[matched]
            if normalized(previous_item["raw"]) == normalized(raw):
                candidate.update(
                    feature=previous_item["feature"],
                    kind=previous_item["kind"],
                )
        selected.append(candidate)
    if not selected:
        return source
    return selected


def engineered_tokens(text):
    return [
        re.sub(r"\s+", "", token) for token in ENGINEERING_TOKEN.findall(text)
    ]


def review_image(drawing, groups):
    crops = []
    for group in groups:
        boxes = [
            drawing.regions[region]["box"] for region in group["evidence"]
        ]
        left = min(box[0] for box in boxes)
        top = min(box[1] for box in boxes)
        right = max(box[2] for box in boxes)
        bottom = max(box[3] for box in boxes)
        crop = drawing.image.crop(
            (int(left) - 3, int(top) - 3, round(right) + 3, round(bottom) + 3)
        ).convert("L")
        crop = ImageOps.autocontrast(crop, cutoff=2)
        scale = min(4, 1760 / crop.width)
        crops.append(
            crop.resize(
                (
                    max(1, round(crop.width * scale)),
                    max(1, round(crop.height * scale)),
                ),
                Image.Resampling.BICUBIC,
            )
        )
    image = Image.new(
        "L",
        (
            max(piece.width for piece in crops) + 20,
            sum(piece.height + 8 for piece in crops) + 16,
        ),
        255,
    )
    top = 8
    for crop in crops:
        image.paste(crop, (10, top))
        top += crop.height + 8
    return image.convert("RGB")


def review_requirements(groups, legacy, drawing, reviewer):
    known = {normalized(item["raw"]) for item in legacy}
    uncertain = [
        item for item in groups if normalized(item["raw"]) not in known
    ]
    if not uncertain:
        return []
    lines = "\n".join(
        f"{i}={item['raw']}" for i, item in enumerate(uncertain, 1)
    )
    old = "\n".join(item["raw"] for item in legacy)
    question = (
        "Исправь только очевидные опечатки русского OCR по изображению. Сохрани "
        "ГОСТ, числа, размеры, ±, звёздочки, марки и регистр букв допуска. Строки в блоке OCR "
        "имеют номер в ответе, номера пунктов с изображения не переписывай. "
        "Верни строго строки 1=..., 2=... по порядку.\nOCR:\n"
        + lines
        + "\nНезависимый черновик с возможными ошибками (только для слов):\n"
        + old
    )
    content = reviewer.read_image(
        review_image(drawing, uncertain), question, 600
    )
    changes = []
    seen = set()
    for line in content.splitlines():
        parsed = re.fullmatch(r"\s*(\d+)\s*=\s*(.+)", line)
        if not parsed:
            continue
        index = int(parsed[1]) - 1
        if not 0 <= index < len(uncertain) or index in seen:
            continue
        seen.add(index)
        entry = uncertain[index]
        after = parsed[2].strip()
        before = entry["raw"]
        if normalized(after) == normalized(before):
            continue
        same_tokens = engineered_tokens(after) == engineered_tokens(before)
        similar = SequenceMatcher(None, before, after).ratio() >= 0.72
        accepted = same_tokens and similar
        changes.append(
            {
                "region": entry["region"],
                "before": before,
                "after": after,
                "accepted": accepted,
            }
        )
        if accepted:
            entry["raw"] = after
            entry["source"] = "ocr_qwen_review"
    return changes


def refine_card(card, drawing, model, notes="", reviewer=None):
    card = deepcopy(card)
    dimensions = dimension_readings(drawing, model)
    requirements = requirement_readings(drawing, model)
    card["dimensions"] = reconcile_dimensions(
        card, drawing, dimensions, previous_crop_readings(notes)
    )
    review_trace = []
    review_error = None
    if requirements and all(
        line["raw"] and line["confidence"] >= 0.73 for line in requirements
    ):
        original = card["requirements"]
        card["requirements"] = aggregate_requirements(requirements)
        if reviewer:
            try:
                review_trace = review_requirements(
                    card["requirements"], original, drawing, reviewer
                )
            except (
                OSError,
                ValueError,
                RuntimeError,
                requests.RequestException,
            ) as error:
                review_error = str(error)
        for change in review_trace:
            if not change["accepted"]:
                card["review"].append(
                    f"Сверить техтребование в {change['region']}. "
                    "OCR и Qwen расходятся в записи. В карточке сохранён текст OCR."
                )
        card["local_requirements"] = [
            item
            for item in original
            if drawing.regions[item["region"]]["class"]
            in {"roughness", "gdt_frame", "gdt_value", "general_roughness"}
        ]
    trace = {
        "dimensions": dimensions,
        "requirements": requirements,
        "requirement_review": review_trace,
    }
    if review_error:
        trace["requirement_review_error"] = review_error
    return card, trace
