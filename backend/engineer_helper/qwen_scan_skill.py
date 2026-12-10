import re
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .grouped_callouts import GROUPED_CALLOUT, covered, resolved_callout
from .line_ocr import crop_line
from .qwen import parse_response
from .scan_ocr import (
    BASE_NUMBER,
    DEVIATION,
    SCAN_NUMBER,
    extract_stacks,
    is_view_scale,
    normalize_scan_diameter,
    parallel_line_rotation,
)
from .thread_labels import thread_callout
from .vision import encode_image, is_vertical


SKILL_FILE = Path(__file__).parent / "skills/qwen-scan-dimensions/SKILL.md"
BATCH_SIZE = 6
PUNCTUATION_BATCH_SIZE = 4
SMALL_SIDE = 24
SMALL_SIZE = re.compile(r"[⌀Rr]?\d+(?:[.,]\d+)?(?:[×xXхХ]\d+(?:[.,]\d+)?)?°?")
PUNCTUATION = frozenset(".,°")
SIZE_SYMBOLS = str.maketrans("xXхХr", "××××R")
STACKED_TEXT = re.compile(r"[+−-]\d+(?:[.,]\d+)?\s*/\s*[+−-]\d")


@lru_cache(maxsize=1)
def skill_instructions():
    _, _, body = SKILL_FILE.read_text(encoding="utf-8").split("---", 2)
    main = body.partition("## Повторное чтение")[0].strip()
    thread_notes = SKILL_FILE.with_name("references") / "threaded-holes.md"
    return f"{main}\n\n{thread_notes.read_text(encoding='utf-8').strip()}"


@lru_cache(maxsize=1)
def punctuation_instructions():
    path = SKILL_FILE.parent / "references/punctuation.md"
    return path.read_text(encoding="utf-8").strip()


def enlarged_image(pixels):
    image = Image.fromarray(pixels)
    scale = min(6, 780 / max(image.size))
    if scale > 1:
        image = image.resize(
            (round(image.width * scale), round(image.height * scale)),
            Image.Resampling.BICUBIC,
        )
    return encode_image(image, png=True)


def ask(client, parts, max_tokens, *, instructions=None):
    messages = [
        {"role": "system", "content": instructions or skill_instructions()},
        {"role": "user", "content": parts},
    ]
    for _ in range(2):
        answer = client.complete(messages, max_tokens=max_tokens)
        try:
            values = parse_response(answer.get("content") or "")
        except ValueError:
            continue
        if isinstance(values, dict):
            return values
    return {}


def read_batch(client, overview, gray, regions, rotations):
    ids = []
    types = {region["id"]: region["class"] for region in regions}
    parts = [
        {"type": "text", "text": "Перепиши размерные подписи по ID вырезок."},
        *overview,
    ]
    for region in regions:
        key = region["id"]
        left, top, right, bottom = region["box"]
        padding = min(9, max(4, round(min(right - left, bottom - top) / 4)))
        crop = crop_line(gray, region["box"], rotations[key], padding=padding)
        if crop.size:
            ids.append(key)
            parts.append({"type": "text", "text": f"Вырезка {key}"})
            parts.append(enlarged_image(crop))
            if region["class"] == "scan_text" and rotations[key] == 0:
                margin = (bottom - top) * 1.15
                context = crop_line(
                    gray, (left - margin, top, right + margin, bottom)
                )
                parts.append(
                    {"type": "text", "text": f"Соседние символы {key}"}
                )
                parts.append(enlarged_image(context))
    if not ids:
        return {}
    values = ask(client, parts, 720)
    readings = {}
    for key in ids:
        raw = values.get(key)
        if isinstance(raw, str):
            raw = normalize_scan_diameter(raw.strip())
            if types[key] == GROUPED_CALLOUT and not resolved_callout(raw):
                continue
            if is_view_scale(raw) or (
                (SCAN_NUMBER.fullmatch(raw) or thread_callout(raw))
                and raw.count("(") == raw.count(")")
            ):
                readings[key] = raw
    return readings


def signed_row(value, nominal, sign):
    if not isinstance(value, str):
        return None
    value = normalize_scan_diameter(value.strip())
    if value.startswith(nominal):
        tail = value[len(nominal) :].lstrip()
        if tail.startswith(("(", "+", "-", "−", "–")):
            value = tail.strip("()")
    value = (
        re.sub(r"\s+", "", value.strip("() "))
        .replace("−", "-")
        .replace("–", "-")
    )
    if DEVIATION.fullmatch(value):
        return sign + value.lstrip("+-")
    return None


def read_stack(client, drawing, overview, candidate):
    key, crops, upper_sign, lower_sign, wrapped, _ = candidate
    parts = [
        {
            "type": "text",
            "text": (
                "Перепиши одну двухстрочную подпись в отдельные поля "
                "nominal, upper, lower. Числа и знаки читай на строках "
                "после общей вырезки."
            ),
        },
        *overview,
        *drawing.image_parts(key, enlarge=True),
    ]
    for label, crop in zip(
        ("Номинал", "Верхняя строка", "Нижняя строка"), crops
    ):
        if crop.size:
            parts.append({"type": "text", "text": label})
            parts.append(enlarged_image(crop))
    values = ask(client, parts, 300)
    nominal = values.get("nominal")
    if not isinstance(nominal, str):
        return None
    nominal = normalize_scan_diameter(nominal.strip().strip("()"))
    if not BASE_NUMBER.fullmatch(nominal):
        return None
    upper = signed_row(values.get("upper"), nominal, upper_sign)
    lower = signed_row(values.get("lower"), nominal, lower_sign)
    if upper and lower:
        deviations = f"{upper}/{lower}"
        return nominal + (f"({deviations})" if wrapped else deviations)
    return None


def punctuation_marks(text):
    letters = []
    marks = set()
    for character in text:
        if character in PUNCTUATION:
            marks.add((len(letters), "." if character == "," else character))
        else:
            letters.append(character.translate(SIZE_SYMBOLS))
    return "".join(letters), marks


def restores_punctuation(old, new):
    if not SMALL_SIZE.fullmatch(new):
        return False
    old_letters, old_marks = punctuation_marks(old)
    new_letters, new_marks = punctuation_marks(new)
    return old_letters == new_letters and old_marks < new_marks


def punctuation_view(gray, region, rotation):
    left, top, right, bottom = region["box"]
    polygon = region.get("polygon")
    if polygon and rotation == 0:
        x, y = zip(*polygon)
        if 0.7 * (right - left) <= max(x) - min(x) <= 1.2 * (right - left):
            left, right = min(x) + 1, max(x) - 1
            top, bottom = min(top, min(y)), max(bottom, max(y))
            original = crop_line(gray, (left, top, right, bottom), rotation)
            expanded = crop_line(
                gray, (left, top - 2, right, bottom + 3), rotation
            )
        else:
            polygon = None
    elif rotation:
        polygon = None
    if not polygon:
        original = crop_line(gray, region["box"], rotation)
        expanded = crop_line(
            gray, (left - 3, top - 3, right + 3, bottom + 3), rotation
        )
    if not original.size or not expanded.size:
        return None
    first = Image.fromarray(original)
    second = ImageOps.autocontrast(Image.fromarray(expanded), cutoff=1)
    second = second.point(
        [round(255 * (value / 255) ** 1.55) for value in range(256)]
    )
    scale = min(9, 660 / max(second.size))
    first = first.resize(
        (round(first.width * scale), round(first.height * scale)),
        Image.Resampling.BICUBIC,
    )
    second = second.resize(
        (round(second.width * scale), round(second.height * scale)),
        Image.Resampling.NEAREST,
    )
    image = Image.new(
        "L", (second.width + 20, first.height + second.height + 36), 255
    )
    image.paste(first, ((image.width - first.width) // 2, 8))
    image.paste(second, (10, first.height + 28))
    return encode_image(image, png=True)


def review_punctuation(client, gray, regions, rotations, readings):
    checks = []
    for region in regions:
        left, top, right, bottom = region["box"]
        key = region["id"]
        old = readings.get(key, "")
        if min(
            right - left, bottom - top
        ) > SMALL_SIDE or not SMALL_SIZE.fullmatch(old):
            continue
        if sum(character.isdigit() for character in old) < 2:
            continue
        if ("." in old or "," in old) and not re.search(r"[×xXхХ]", old):
            continue
        if old.endswith("°"):
            continue
        view = punctuation_view(gray, region, rotations[key])
        if view:
            checks.append((key, view))
    for start in range(0, len(checks), PUNCTUATION_BATCH_SIZE):
        batch = checks[start : start + PUNCTUATION_BATCH_SIZE]
        parts = [{"type": "text", "text": "Перепроверь пунктуацию по ID."}]
        for key, view in batch:
            parts.extend(({"type": "text", "text": f"Вырезка {key}"}, view))
        values = ask(
            client, parts, 400, instructions=punctuation_instructions()
        )
        for key, _ in batch:
            raw = values.get(key)
            if isinstance(raw, str):
                raw = normalize_scan_diameter(raw.strip())
                if restores_punctuation(readings[key], raw):
                    readings[key] = raw


def read_scan_dimensions(client, drawing, ids):
    regions = [drawing.regions[key] for key in ids]
    gray = np.asarray(drawing.image.convert("L"))
    rotations = {
        region["id"]: 90 if is_vertical(region["box"]) else 0
        for region in regions
    }
    for region in regions:
        if region["class"] == "scan_text":
            rotation = parallel_line_rotation(gray, region["box"])
            if rotation is not None:
                rotations[region["id"]] = rotation
    overview = drawing.image_parts("sheet")
    readings = {}
    for start in range(0, len(regions), BATCH_SIZE):
        batch = regions[start : start + BATCH_SIZE]
        readings.update(read_batch(client, overview, gray, batch, rotations))
    lines = {
        key: {"rotation": rotation, "raw": readings.get(key, "")}
        for key, rotation in rotations.items()
    }
    candidates = extract_stacks(
        gray,
        [region for region in regions if region["class"] != GROUPED_CALLOUT],
        lines,
    )
    stack_ids = {candidate[0] for candidate in candidates}
    readings = {
        key: raw
        for key, raw in readings.items()
        if not is_view_scale(raw)
        and (key in stack_ids or not STACKED_TEXT.search(raw))
    }
    for candidate in candidates:
        raw = read_stack(client, drawing, overview, candidate)
        if raw:
            key = candidate[0]
            if "(" not in raw and "(" in lines[key]["raw"]:
                raw = (
                    re.sub(r"([+-]\d+(?:[.,]\d+)?/)", r"(\1", raw, count=1)
                    + ")"
                )
            readings[key] = raw
            x1, y1, x2, y2 = drawing.regions[key]["box"]
            margin = min(9, max(3, round(min(x2 - x1, y2 - y1) / 4)))
            stack_box = (x1 - margin, y1 - margin, x2 + margin, y2 + margin)
            for other in regions:
                other_id = other["id"]
                if other_id == key or not DEVIATION.fullmatch(
                    readings.get(other_id, "")
                ):
                    continue
                left, top, right, bottom = other["box"]
                overlap_width = max(
                    0, min(right, stack_box[2]) - max(left, stack_box[0])
                )
                overlap_height = max(
                    0, min(bottom, stack_box[3]) - max(top, stack_box[1])
                )
                if overlap_width * overlap_height >= 0.75 * (right - left) * (
                    bottom - top
                ):
                    readings.pop(other_id)
    review_punctuation(client, gray, regions, rotations, readings)
    grouped = [
        region
        for region in regions
        if region["class"] == GROUPED_CALLOUT
        and resolved_callout(readings.get(region["id"], ""))
    ]
    for region in grouped:
        for fragment in regions:
            if fragment["class"] == "scan_text" and covered(
                fragment["box"], region["box"], 0.85
            ):
                readings.pop(fragment["id"], None)
    return readings
