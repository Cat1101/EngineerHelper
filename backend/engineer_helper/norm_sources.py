"""Checked table cells from the bundled edition, keyed by source digest."""

import re
from hashlib import sha256

import pdfplumber

from .plant_documents import clean

EDITION = "c8b73ad16edbed60e93dac061eb89d36044d7f32f1b8f395dad1723102b824af"
TURNING = {
    "centres": {2: (6, 7, 8), 4: (8, 9, 10), 6: (10, 12, 14)},
    "chuck": {2: (7, 8, 12), 4: (9, 10, 14), 6: (11, 12, 16)},
    "chuck_centre": {2: (9, 10, 13), 4: (11, 12, 15), 6: (12, 13, 17)},
}
GRINDING = {"centres": (7, 8), "chuck": (10, 11)}


def column(value, limits):
    if not value or value <= 0:
        return None
    return next((i for i, limit in enumerate(limits) if value <= limit), None)


def table_values(kind, fixture, capacity, tools):
    """Only matching machine classes, fixture types and supported columns."""
    if kind == "splines" and fixture == "spline_centres":
        return [(218, "6.6", 20, "мин"), (215, "6.1", 7.6, "%")]
    if kind == "grinding" and fixture in GRINDING:
        index = column(capacity, [150, 200])
        if index is not None:
            return [(220, "6.8", GRINDING[fixture][index], "мин")]
    if kind == "turning" and fixture in TURNING:
        index = column(capacity, [125, 200, 300])
        values = TURNING[fixture].get(tools)
        if index is not None and values:
            page = 215 if fixture == "centres" else 216
            return [
                (page, "6.3", values[index], "мин"),
                (214, "6.1", (6, 6.5, 7)[index], "%"),
            ]
    if kind == "drilling" and fixture == "radial_two_bolts":
        index = column(capacity, [12, 50, 75])
        if index is not None and tools and 1 <= tools <= 5:
            return [
                (216, "6.4", (4, 5, 6)[index], "мин"),
                (214, "6.1", (5.5, 6, 6.5)[index], "%"),
            ]
    return []


def handbook(path):
    if not path:
        return None
    digest = sha256(path.read_bytes()).hexdigest()
    if digest != EDITION:
        raise ValueError("Для этой редакции DjVu нет сверенных таблиц.")
    return {"document": path.name, "sha256": digest}


def stock_sources(path):
    if not path:
        return {}
    result = {}
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = clean(page.extract_text())
            mass = re.search(
                r"отливок от (\d+)\s*кг до (\d+)\s*кг", text, re.IGNORECASE
            )
            rod = re.search(
                r"от ⌀(\d+) до ⌀(\d+) мм.*?прутков до (\d+) мм.*?"
                r"до (\d+) мм., длиной прутка до (\d+) мм",
                text,
            )
            location = {"document": path.name, "page": page.page_number}
            if mass:
                result["casting"] = {
                    **location,
                    "min_kg": int(mass[1]),
                    "max_kg": int(mass[2]),
                    "materials": re.findall(r"ВЧ\s*\d+", text),
                    "text": text[max(0, mass.start() - 88) : mass.end() + 55],
                }
            if rod:
                result["round"] = {
                    **location,
                    "min_mm": int(rod[1]),
                    "limits_mm": [
                        [int(rod[2]), int(rod[3])],
                        [int(rod[4]), int(rod[5])],
                    ],
                    "text": text[max(0, rod.start() - 240) : rod.end() + 90],
                }
            page.close()
            if len(result) == 2:
                break
    return result


def norm_sources(capabilities, book):
    return {"stock": stock_sources(capabilities), "handbook": handbook(book)}
