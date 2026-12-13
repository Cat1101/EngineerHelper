import re
from collections import defaultdict
from dataclasses import dataclass
from math import atan2, cos, degrees, radians, sin
from statistics import median

from .pdf_line_binding import VectorLines, bind_region
from .thread_labels import thread_callout

NUMBER = r"\d+(?:[,.]\d+)?"
FIT = r"(?:[A-Za-zА-Яа-я]{1,2}\d{1,2})?"
ANGLE = r"\d+°(?:\d+['′](?:\d+[\"″])?)?"
DEVIATION = rf"[+−-]{NUMBER}"
DIMENSION = re.compile(
    rf"(?:[⌀R] ?{NUMBER}{FIT}(?:max|min)?|{NUMBER}{FIT})"
    rf"(?:\s*±\s*{NUMBER}|\s*[+−-]\d+[,.]\d+|\s*\({DEVIATION}(?:/{DEVIATION})?\))?"
    r"\*{0,2}\d?"
)
HOLES = re.compile(rf"\d+\s*отв\.?\s*⌀\s*{NUMBER}{FIT}\*?")
QUANTITY = re.compile(r"\d+\s*отв\.?", re.IGNORECASE)
CHAMFER = re.compile(rf"{NUMBER}\s*[×xхXХ•]\s*{ANGLE}\*?")
ANGULAR = re.compile(rf"{ANGLE}(?:\s*±\s*(?:{ANGLE}|\d+['′]))?\*?")
SCALE = re.compile(rf"\(?{NUMBER}\s*:\s*{NUMBER}\)?")
SIGNED_ROW = re.compile(rf"(?:\(?{DEVIATION}\)?|0)")
PRIVATE_USE = re.compile(r"[\ue000-\uf8ff\ufffd]")
DRAWING_SYMBOLS = {"\uf0c7": "⌀", "\uf0c6": "⌀", "\uf0c5": "°"}
SPLINE = re.compile(
    rf"(?<![\d.,])({NUMBER})\s*[xх×]\s*([a-z]\d{{1,2}})"
    rf"\s*[xх×]\s*({NUMBER})\s*[xх×]\s*(\d{{1,2}}[a-z])\b",
    re.IGNORECASE,
)


def spline_signatures(text):
    return {
        tuple(value.replace(",", ".") for value in match.groups())
        for match in SPLINE.finditer(text)
    }


@dataclass(frozen=True)
class Glyph:
    text: str
    raw: str
    angle: int
    along: float
    baseline: float
    height: float
    box: tuple


@dataclass(frozen=True)
class Label:
    glyphs: tuple

    @property
    def text(self):
        return "".join(glyph.text for glyph in self.glyphs).strip()

    @property
    def raw(self):
        return "".join(glyph.raw for glyph in self.glyphs).strip()

    @property
    def height(self):
        return median(glyph.height for glyph in self.glyphs)

    @property
    def box(self):
        boxes = [glyph.box for glyph in self.glyphs]
        left, top, right, bottom = zip(*boxes)
        return min(left), min(top), max(right), max(bottom)


def project(char, page_top, page_height, symbol_fonts):
    a, b, _, _, x, y = char["matrix"]
    angle = round(degrees(atan2(b, a))) % 360
    dx, dy = cos(radians(angle)), sin(radians(angle))
    # PDF matrix coordinates rise upwards. Render boxes use the top-left origin.
    raw = char["text"]
    text = (
        DRAWING_SYMBOLS.get(raw, raw)
        if char["fontname"] in symbol_fonts
        else raw
    )
    return Glyph(
        text,
        raw,
        angle,
        x * dx + y * dy,
        -x * dy + y * dx,
        char["height"]
        if angle % 180 == 0
        else (char["width"] if angle % 90 == 0 else char["size"]),
        (
            char["x0"],
            char["top"] - page_top,
            char["x1"],
            min(page_height, char["bottom"] - page_top),
        ),
    )


def label_runs(glyphs):
    by_angle = defaultdict(list)
    for glyph in glyphs:
        by_angle[glyph.angle].append(glyph)
    output = []
    for group in by_angle.values():
        baselines = []
        for glyph in sorted(group, key=lambda item: item.baseline):
            if (
                not baselines
                or glyph.baseline - baselines[-1][0].baseline > 0.38
            ):
                baselines.append([])
            baselines[-1].append(glyph)
        for line in baselines:
            run = []
            for glyph in sorted(line, key=lambda item: item.along):
                if run and (
                    glyph.along - run[-1].along
                    > max(2.7, 0.9 * run[-1].height)
                    or abs(glyph.height - run[-1].height)
                    > 0.3 * run[-1].height
                ):
                    if any(item.text.strip() for item in run):
                        output.append(Label(tuple(run)))
                    run = []
                run.append(glyph)
            if any(item.text.strip() for item in run):
                output.append(Label(tuple(run)))
    return output


def split_chamfers(labels):
    for label in labels:
        start = 0
        for match in re.finditer(r"Фаска\s*", label.text, re.IGNORECASE):
            if len(label.raw) != len(label.glyphs):
                break
            if match.start() > start:
                yield Label(label.glyphs[start : match.start()])
            start = match.end()
        if start < len(label.glyphs):
            yield Label(label.glyphs[start:])


def suffix_quantity(anchor, labels):
    thread = thread_callout(anchor.text)
    if not thread or thread["count"]:
        return None
    first = anchor.glyphs[0]
    matches = [
        item
        for item in labels
        if QUANTITY.fullmatch(item.text)
        and item.glyphs[0].angle == first.angle
        and 1.15 * anchor.height
        <= first.baseline - item.glyphs[0].baseline
        <= 2 * anchor.height
        and abs(item.glyphs[0].along - first.along) < anchor.height
    ]
    return matches[0] if len(matches) == 1 else None


def related_deviations(anchor, labels):
    first, last = anchor.glyphs[0], anchor.glyphs[-1]
    return [
        item
        for item in labels
        if SIGNED_ROW.fullmatch(item.text)
        and item.glyphs[0].angle == first.angle
        and item.height <= 0.8 * anchor.height
        and abs(item.glyphs[0].baseline - first.baseline) < 1.2 * anchor.height
        and -0.5 * anchor.height
        < item.glyphs[0].along - last.along
        < 1.1 * anchor.height
    ]


def closing_bracket(anchor, rows, labels):
    if not anchor.text.endswith("(") or len(rows) != 2:
        return None
    first, last = anchor.glyphs[0], anchor.glyphs[-1]
    upper, lower = rows
    if not (
        upper.glyphs[0].baseline > first.baseline > lower.glyphs[0].baseline
        and all(row.text.startswith(("+", "-", "−")) for row in rows)
        and abs(upper.glyphs[0].along - lower.glyphs[0].along)
        < 0.5 * anchor.height
    ):
        return None
    end = max(row.glyphs[-1].along for row in rows)
    matches = [
        item
        for item in labels
        if item.text == ")"
        and item.glyphs[0].angle == first.angle
        and abs(item.glyphs[0].baseline - first.baseline) < 0.25
        and end <= item.glyphs[0].along <= end + anchor.height
        and item.glyphs[0].along > last.along
    ]
    return matches[0] if len(matches) == 1 else None


def classify(label):
    text = label.text
    if SCALE.fullmatch(text) or SIGNED_ROW.fullmatch(text):
        return None
    if SPLINE.fullmatch(text):
        return "other"
    if HOLES.fullmatch(text) or thread_callout(text):
        return "hole_diameter"
    if CHAMFER.fullmatch(text) or ANGULAR.fullmatch(text):
        return "angle"
    if DIMENSION.fullmatch(text):
        return "other" if text.startswith(("⌀", "R")) else "size"
    return None


def has_dimension_line(label, lines):
    glyph = label.glyphs[0]
    middle = (glyph.along + label.glyphs[-1].along) / 2
    return any(
        start <= middle <= end
        and end - start >= label.height * 1.65
        and -0.5 * label.height
        <= glyph.baseline - baseline
        <= 1.3 * label.height
        for start, end, baseline in lines.get(glyph.angle, ())
    )


def project_lines(page):
    result = defaultdict(list)
    for line in page.lines:
        if abs(line["y0"] - line["y1"]) < 0.05:
            result[0].append((line["x0"], line["x1"], line["y0"]))
            result[180].append((-line["x1"], -line["x0"], -line["y0"]))
        elif abs(line["x0"] - line["x1"]) < 0.05:
            result[90].append((line["y0"], line["y1"], -line["x0"]))
            result[270].append((-line["y1"], -line["y0"], line["x0"]))
    return result


def on_title_block(label, page):
    left, top, _, _ = label.box
    return (
        left >= page.bbox[0] + page.width * 0.77 and top >= page.height * 0.89
    )


def transcribe(labels):
    quantities = set()
    candidates = []
    for label in labels:
        kind = classify(label)
        prefix = label.text.rstrip("(")
        related = (
            related_deviations(label, labels)
            if label.text[:1] in "⌀R0123456789"
            else []
        )
        if (
            not kind
            and related
            and prefix != label.text
            and DIMENSION.fullmatch(prefix)
        ):
            kind = "other" if prefix.startswith(("⌀", "R")) else "size"
        if not kind:
            continue
        status = "extracted"
        raw = label.text
        parts = [label]
        if suffix := suffix_quantity(label, labels):
            parts.append(suffix)
            quantities.add(suffix)
            raw = f"{label.text} {suffix.text}"
        if related:
            parts.extend(related)
            ordered = sorted(
                related, key=lambda item: -item.glyphs[0].baseline
            )
            if bracket := closing_bracket(label, ordered, labels):
                parts.append(bracket)
                raw = f"{prefix}({ordered[0].text}/{ordered[1].text})"
            elif (
                len(ordered) == 1
                and ordered[0].text.startswith("(")
                and ordered[0].text.endswith(")")
            ):
                raw = f"{prefix}{ordered[0].text}"
            else:
                status = "needs_review"
        if PRIVATE_USE.search(raw) or any(
            unknown_neighbor(item, labels) for item in parts
        ):
            status = "needs_review"
        region = Label(tuple(glyph for item in parts for glyph in item.glyphs))
        candidates.append((label, region, raw, kind, status))
    return [record for record in candidates if record[0] not in quantities]


def unknown_neighbor(label, labels):
    first, last = label.glyphs[0], label.glyphs[-1]
    return any(
        PRIVATE_USE.search(other.text)
        and other.glyphs[0].angle == first.angle
        and abs(other.glyphs[0].baseline - first.baseline) < 0.5 * label.height
        and min(
            abs(other.glyphs[-1].along - first.along),
            abs(other.glyphs[0].along - last.along),
        )
        < 0.85 * label.height
        for other in labels
    )


def page_labels(page):
    characters = page.dedupe_chars(tolerance=0.35).chars
    symbol_fonts = {
        char["fontname"]
        for char in characters
        if char["text"] in DRAWING_SYMBOLS and char["fontname"] == "CIDFont+F2"
    }
    return label_runs(
        project(char, page.bbox[1], page.height, symbol_fonts)
        for char in characters
        if char["text"]
    )


def extract_sheet(pdf_path, page_number, raster_size, *, layout=None):
    import pdfplumber

    with pdfplumber.open(pdf_path) as document:
        page = document.pages[page_number - 1]
        labels = page_labels(page)
        if layout is not None:
            from .axial_profile import profile_lines
            from .pdf_requirements import requirement_groups
            from .pdf_views import detect_variants

            scale = raster_size[0] / page.width, raster_size[1] / page.height
            layout["requirements"] = requirement_groups(labels, scale)

            variants, issue = detect_variants(page, labels, layout["raster"])
            layout.update(variants=variants, issue=issue)
            layout["profile_lines"] = profile_lines(page, raster_size)
        labels = list(split_chamfers(labels))
        if any(
            on_title_block(label, page)
            and re.search(r"Масса|Масштаб", label.text, re.IGNORECASE)
            for label in labels
        ):
            labels = [
                label for label in labels if not on_title_block(label, page)
            ]
        lines = project_lines(page)
        vectors = VectorLines.from_page(page, raster_size)
        width, height = raster_size
        factor_x, factor_y = width / page.width, height / page.height
    regions = {}
    dimensions = []
    for index, (label, region, raw, kind, status) in enumerate(
        sorted(
            transcribe(labels),
            # Append new label types to preserve IDs in existing drafts.
            key=lambda record: (
                bool(SPLINE.fullmatch(record[2])),
                record[1].box[1],
                record[1].box[0],
            ),
        ),
        1,
    ):
        left, top, right, bottom = region.box
        box = [
            max(0, round(left * factor_x)),
            max(0, round(top * factor_y)),
            min(width, round(right * factor_x)),
            min(height, round(bottom * factor_y)),
        ]
        if box[0] >= box[2] or box[1] >= box[3]:
            continue
        if re.fullmatch(NUMBER, raw) and not has_dimension_line(label, lines):
            status = "needs_review"
        key = f"pdf{index}"
        regions[key] = {
            "id": key,
            "class": "dimension",
            "box": box,
            "angle": label.glyphs[0].angle,
        }
        if binding := bind_region(vectors, raw, kind, status, regions[key]):
            regions[key]["binding"] = binding
        elif (
            status == "needs_review"
            and kind == "size"
            and re.fullmatch(NUMBER, raw)
            and re.fullmatch(re.escape(raw) + DEVIATION, region.raw)
        ):
            # A separate tolerance glyph can leave the transcription uncertain
            # even when both arrowheads of the nominal size are unambiguous.
            candidate = bind_region(
                vectors, raw, kind, "extracted", regions[key]
            )
            if candidate:
                regions[key]["axial_candidate"] = {
                    **candidate,
                    "review_required": True,
                    "original": region.raw,
                }
        entry = {
            "raw": raw,
            "pdf_raw": region.raw,
            "region": key,
            "kind": kind,
            "source": "pdf_text",
            "text_status": status,
            "feature": "Привязку к элементу нужно проверить по выноске.",
        }
        if SPLINE.fullmatch(raw):
            entry["feature"] = "Обозначение шлицевого соединения"
        if status == "extracted" and (
            stack := re.search(rf"\(({DEVIATION})/({DEVIATION})\)$", raw)
        ):
            entry["deviations"] = {"upper": stack[1], "lower": stack[2]}
        dimensions.append(entry)
    return regions, dimensions
