"""Associate execution-table cells with numbered drawing views."""

import re
from dataclasses import dataclass
from itertools import pairwise

import cv2
import numpy as np
from PIL import Image

from .drawing_variants import REFERENCE_SIZE, DrawingVariant

FIGURE = re.compile(r"(?:рис(?:унок)?\.?|fig\.?)\s*(\d+)\b", re.IGNORECASE)
DESIGNATION = re.compile(
    r"обозначение|исполнение|designation|variant", re.IGNORECASE
)
DRAWING = re.compile(r"рис(?:унок)?\.?|fig\.?", re.IGNORECASE)
EXECUTION = re.compile(
    r"(?:исполнение|variant)\s*[-№]?\s*(\d+)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Row:
    name: str
    figure: str
    fields: tuple[str, ...]


def center(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def inside(point, box):
    x, y = point
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def table_grid(page, header):
    """Use the ruled header to find columns and each column's own spans."""
    x, y = center(header.box)
    tolerance = header.height * 0.22
    horizontal = []
    vertical = []
    for edge in page.lines + page.rect_edges:
        box = (edge["x0"], edge["top"], edge["x1"], edge["bottom"])
        if edge["height"] < tolerance and edge["width"] > header.height:
            horizontal.append(box)
        if edge["width"] < tolerance and edge["height"] > header.height:
            vertical.append(box)
    above = [
        line for line in horizontal if line[0] < x < line[2] and line[1] < y
    ]
    if not above:
        return None
    top_line = max(above, key=lambda line: line[1])
    top = top_line[1]
    columns = sorted(
        {
            round(line[0], 2)
            for line in vertical
            if line[1] <= top + tolerance
            and line[3] > y
            and top_line[0] - tolerance <= line[0] <= top_line[2] + tolerance
        }
    )
    if len(columns) < 3 or not columns[0] < x < columns[1]:
        return None
    spans = []
    for left, right in pairwise(columns):
        levels = sorted(
            {
                round(line[1], 2)
                for line in horizontal
                if line[0] <= left + tolerance
                and line[2] >= right - tolerance
                and line[1] >= top - tolerance
            }
        )
        cells = []
        for start, end in pairwise(levels):
            if end - start <= tolerance:
                continue
            if not all(
                any(
                    abs(line[0] - border) <= tolerance
                    and line[1] <= start + tolerance
                    and line[3] >= end - tolerance
                    for line in vertical
                )
                for border in (left, right)
            ):
                break
            cells.append((left, start, right, end))
        if not cells:
            return None
        spans.append(cells)
    return spans


def read_rows(page, labels, header):
    grid = table_grid(page, header)
    if not grid:
        return None

    def value(cell):
        parts = [label for label in labels if inside(center(label.box), cell)]
        parts.sort(key=lambda item: item.box[1])
        lines = []
        for part in parts:
            if (
                not lines
                or part.box[1] - lines[-1][0].box[1] > header.height * 0.6
            ):
                lines.append([])
            lines[-1].append(part)
        return " ".join(
            "".join(
                item.text
                for item in sorted(line, key=lambda item: item.box[0])
            )
            for line in lines
        )

    names = [value(column[0]) for column in grid]
    figures = [i for i, name in enumerate(names) if DRAWING.fullmatch(name)]
    if len(figures) != 1:
        return None
    figure_index = figures[0]
    rows = []
    for cell in grid[0][1:]:
        y = center(cell)[1]
        fields = []
        for column in grid:
            matches = [box for box in column[1:] if box[1] < y < box[3]]
            if len(matches) != 1:
                return None
            fields.append(value(matches[0]))
        number = re.fullmatch(
            r"(?:рис\.?|fig\.?)?\s*(\d+)", fields[figure_index], re.IGNORECASE
        )
        if not number or not fields[0]:
            return None
        details = tuple(
            f"{name} — {text}"
            for i, (name, text) in enumerate(zip(names, fields))
            if i not in (0, figure_index) and text
        )
        rows.append(Row(fields[0], number[1], details))
    table = (grid[0][0][0], grid[0][0][1], grid[-1][0][2], grid[0][-1][3])
    return rows, table


def drawing_components(raster):
    """Group touching contours, leaders and nearby inscriptions, skipping the frame."""
    with Image.open(raster) as source:
        small = source.convert("L").resize(
            REFERENCE_SIZE, Image.Resampling.BOX
        )
    ink = (np.asarray(small) < 210).astype(np.uint8)
    joined = cv2.dilate(ink, np.ones((9, 9), dtype=np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(joined)
    width, height = REFERENCE_SIZE
    return [
        (int(x), int(y), int(x + w), int(y + h))
        for x, y, w, h, area in stats[1:]
        if w > 0.07 * width
        and h > 0.06 * height
        and area > 2500
        and w < 0.95 * width
        and h < 0.95 * height
    ]


def locate_views(captions, components):
    views = {}
    for number, caption in captions.items():
        x, y = center(caption)
        candidates = [
            box
            for box in components
            if box[0] - 15 <= x <= box[2] + 15
            and box[1] - REFERENCE_SIZE[1] * 0.15 <= y <= box[3] + 30
        ]
        if len(candidates) != 1 or candidates[0] in views.values():
            return {}
        views[number] = candidates[0]
    return views


def section_masks(annotations, components, views, selected):
    """A section belongs to one view only when its matching letters do."""
    masks = []
    for label, box in annotations:
        section = re.match(r"^([A-ZА-Я])\s*[-–—]\s*\1(?:\s*\(|$)", label)
        if not section:
            continue
        owners = {
            figure
            for figure, view in views.items()
            if any(
                text == section[1] and inside(center(mark), view)
                for text, mark in annotations
            )
        }
        if len(owners) != 1 or selected in owners:
            continue
        x, y = center(box)
        below = [
            part
            for part in components
            if part not in views.values()
            and part[0] <= x <= part[2]
            and part[1] - 100 <= y <= part[1] + 0.3 * (part[3] - part[1])
        ]
        if len(below) == 1:
            masks.extend([box, below[0]])
    return masks


def detect_variants(page, labels, raster):
    def scaled(box):
        return tuple(
            round(
                edge * REFERENCE_SIZE[i % 2] / (page.width, page.height)[i % 2]
            )
            for i, edge in enumerate(box)
        )

    headers = [label for label in labels if DESIGNATION.fullmatch(label.text)]
    tables = []
    for header in headers:
        if any(
            DRAWING.fullmatch(label.text)
            and abs(center(label.box)[1] - center(header.box)[1])
            < header.height
            for label in labels
        ):
            tables.append(read_rows(page, labels, header))
    if tables and (len(tables) != 1 or not tables[0]):
        return (
            (),
            "Проверьте границы и объединённые ячейки таблицы исполнений.",
        )
    table = None
    if tables:
        rows, boundary = tables[0]
        table = scaled(boundary)
        pattern = FIGURE
    else:
        rows = [
            Row(label.text, match[1], ())
            for label in labels
            if (match := EXECUTION.match(label.text))
        ]
        pattern = EXECUTION
    if len(rows) < 2:
        if tables:
            return (), "Проверьте полноту строк таблицы исполнений."
        return (), ""
    captions = {}
    required = {row.figure for row in rows}
    for label in labels:
        match = pattern.match(label.text)
        if not match or match[1] not in required:
            continue
        box = scaled(label.box)
        if table and inside(center(box), table):
            continue
        if match[1] in captions:
            return (), "Проверьте повторяющиеся подписи видов."
        captions[match[1]] = box
    if set(captions) != required or len({row.name for row in rows}) != len(
        rows
    ):
        return (
            (),
            "Не удалось однозначно связать исполнения с подписями видов.",
        )
    parts = drawing_components(raster)
    available = [
        box for box in parts if not table or not inside(center(box), table)
    ]
    views = locate_views(captions, available)
    if not views:
        return (
            (),
            "Проверьте расположение рисунков. Границы видов неоднозначны.",
        )
    variants = []
    annotations = [(label.text, scaled(label.box)) for label in labels]
    for index, row in enumerate(rows):
        selected = views[row.figure]
        masks = [table] if table else []
        masks.extend(section_masks(annotations, available, views, row.figure))
        for number, box in views.items():
            if number != row.figure:
                masks.extend([box, captions[number]])
        detail = ". ".join((f"Рис. {row.figure}", *row.fields))
        excluded = tuple(
            text.split(" — ")[1].split()[0].casefold().replace(",", ".")
            for other in rows
            for text in other.fields
            if text not in row.fields and re.search(r"\d", text)
        )
        variants.append(
            DrawingVariant(
                id=f"execution-{index + 1}",
                name=row.name,
                description=detail,
                masks=tuple(masks),
                zones=((detail, selected),),
                length_box=None,
                excluded_tokens=excluded,
                extra_text=f"Строка исполнения: {row.name}. {detail}",
                view_box=selected,
            )
        )
    return tuple(variants), ""
