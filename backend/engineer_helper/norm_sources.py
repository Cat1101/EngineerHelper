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

# Only printed settings. A range alone does not establish a discrete step.
MACHINE_TABLES = {
    "16К20": (
        163,
        "4.7",
        {
            "rpm_min": 12.5,
            "rpm_limit": 1600,
            "rpm_steps": [
                12.5,
                16,
                20,
                25,
                31.5,
                40,
                50,
                63,
                80,
                100,
                125,
                160,
                200,
                250,
                315,
                400,
                500,
                630,
                800,
                1000,
                1250,
                1600,
            ],
            "swing_mm": 400,
            "over_slide_mm": 220,
        },
    ),
    "2Н135": (
        167,
        "4.11",
        {
            "rpm_min": 31.5,
            "rpm_limit": 1400,
            "steel_drill_mm": 35,
            "stroke_mm": 250,
        },
    ),
    "5350А": (
        184,
        "4.28",
        {
            "rpm_min": 80,
            "rpm_limit": 250,
            "stroke_mm": 675,
            "cutter_mm": 150,
            "workpiece_mm": 150,
            "centres_mm": 1000,
        },
    ),
}


def machine_table(text, book):
    if not book or book.get("sha256") != EDITION:
        return None
    names = [
        name
        for name in MACHINE_TABLES
        if re.search(rf"(?<![\w-]){name}(?![\w-])", text.upper())
    ]
    if len(names) != 1:
        return None
    model = names[0]
    page, table, limits = MACHINE_TABLES[model]
    return {
        **book,
        "model": model,
        "page": page,
        "table": table,
        "limits": limits,
    }


def column(value, limits):
    if not value or value <= 0:
        return None
    return next((i for i, limit in enumerate(limits) if value <= limit), None)


DRILLING = {
    "table_unclamped": ((3, 4, 5), (None, 5, 6), (None, 7, 8)),
    "radial_two_bolts": ((4, 5, 6), (None, 7, 8), (None, 8, 10)),
    "manual_vise": ((5, 6, 7), (None, 7, 8)),
}


def setup_cell(kind, fixture, capacity, tools):
    if kind == "splines" and fixture == "spline_centres":
        return 218, "6.6", 20, "мин"
    if kind == "grinding" and fixture in GRINDING:
        index = column(capacity, [150, 200])
        if index is not None:
            return 220, "6.8", GRINDING[fixture][index], "мин"
    if kind == "turning" and fixture in TURNING:
        index = column(capacity, [125, 200, 300])
        values = TURNING[fixture].get(tools)
        if index is not None and values:
            page = 215 if fixture == "centres" else 216
            return page, "6.3", values[index], "мин"
    if kind == "drilling" and fixture in DRILLING:
        index = column(capacity, [12, 50, 75])
        if index is None or not tools or tools < 1 or int(tools) != tools:
            return None
        row = 0 if tools <= 5 else 1 if tools <= 10 else 2
        rows = DRILLING[fixture]
        if row < len(rows) and rows[row][index] is not None:
            return 216, "6.4", rows[row][index], "мин"
    return None


def service_cell(kind, capacity, mechanical_feed):
    if kind == "splines":
        return 215, "6.1", 7.6, "%"
    if kind == "turning":
        index = column(capacity, [125, 200, 300])
        if index is not None:
            return 214, "6.1", (6, 6.5, 7)[index], "%"
    if kind == "drilling" and mechanical_feed:
        index = column(capacity, [12, 50, 75])
        if index is not None:
            return 214, "6.1", (5.5, 6, 6.5)[index], "%"
    return None


def table_values(kind, fixture, capacity, tools, *, mechanical_feed=False):
    setup = setup_cell(kind, fixture, capacity, tools)
    service = service_cell(kind, capacity, mechanical_feed)
    return [cell for cell in (setup, service) if cell]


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
