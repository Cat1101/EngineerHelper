"""Reviewed cells from a single plain-text HTML edition of the 1986 tables."""

import re
from html import unescape

from .knowledge_store import digest
from .turning_norms import (
    HANDLING,
    LENGTH_BANDS,
    MASS_BANDS,
    PREPARATION,
    SIZE_BANDS,
    TRANSITION,
    WITH_CENTRE,
)

EDITION = "82324da4a600b279431026d09941688f161e6008a7b69f944e2c8d73f96d0e32"
# Zero-based text blocks of this specific edition. Headers include merged cells.
HEADERS = {
    "Таблица 1": (206, 216, 204),
    "Карта 2, лист 1": (1303, 1323, 72),
    "Карта 3, лист 1": (1421, 1435, 191),
    "Приложение 3": (20246, 20259, 203),
}
CONDITIONS = {
    "process": "turning",
    "production": "Мелкосерийное",
    "machine_group": "screw_cutting",
    "single_machine": True,
    "single_tool_cut": True,
}


def original_lines(data):
    if digest(data) != EDITION:
        raise ValueError("Разметка НИИ труда требует сверки с этой редакцией")
    return [
        unescape(re.sub("<[^>]+>", "", line)).strip()
        for line in data.decode("utf-8").splitlines()
        if line.startswith("<div ")
    ]


def columns(line):
    return [value.strip() for value in line.split("│")[1:-1]]


def band(limits, index, unit):
    return {
        "gt": limits[index - 1] if index else 0,
        "lte": limits[index],
        "unit": unit,
    }


def setup_specs():
    for (level, low, high), (position, same, changed) in PREPARATION.items():
        for replacement, values in ((False, same), (True, changed)):
            for index, value in enumerate(values):
                yield (
                    1324 + (position - 1) * 2,
                    (7 if replacement else 11) + index,
                    value,
                    {
                        "fixture_group": "universal",
                        "complexity": level,
                        "tool_count": {"gte": low, "lte": high},
                        "change_fixture": replacement,
                        "swing": band((250, 400, 630), index + 1, "мм"),
                        "power_kw_in_range": True,
                    },
                )


def handling_specs():
    addresses = {1: 1436, 2: 1439, 3: 1441, 4: 1444, 8: 1452}
    for fixture, table in (("chuck", HANDLING), ("chuck_centre", WITH_CENTRE)):
        for clamping, (position, values) in table.items():
            for index, value in enumerate(values):
                conditions = {
                    "fixture": fixture,
                    "clamping": clamping,
                    "mass": band(MASS_BANDS, index, "кг"),
                    "power_kw_in_range": True,
                }
                if fixture == "chuck_centre":
                    conditions["stock_length"] = band((500,), 0, "мм")
                yield addresses[position], 6 + index, value, conditions


def transition_specs():
    for quality, (position, matrix) in TRANSITION.items():
        for i, row in enumerate(matrix):
            for j, value in enumerate(row):
                yield (
                    20260 + 8 * (position - 1) + 2 * i,
                    4 + j,
                    value,
                    {
                        "turning_class": quality,
                        "diameter": band(SIZE_BANDS, i, "мм"),
                        "length": band(LENGTH_BANDS, j, "мм"),
                        "parallel": False,
                    },
                )


def table_specs():
    yield "Таблица 1", "service_percent", "%", [(217, 2, 4, {})]
    yield "Таблица 1", "rest_percent", "%", [(217, 3, 4, {})]
    yield "Карта 2, лист 1", "setup_total", "мин/партию", setup_specs()
    yield "Карта 3, лист 1", "handling_gross", "мин/шт.", handling_specs()
    yield "Приложение 3", "transition_time", "мин/проход", transition_specs()


def extract_nii(data, parse_cell):
    lines = original_lines(data)
    for table, parameter, unit, specs in table_specs():
        first, last, note = HEADERS[table]
        header = "\n".join(lines[first:last])
        for row, column, expected, conditions in specs:
            value = parse_cell(columns(lines[row])[column - 1])
            if value["value"] != expected:
                raise ValueError(
                    f"{table} · расхождение в строке {row + 1}, столбце {column}"
                )
            yield {
                "key": f"nii.{row + 1}.{column}",
                "type": "cell",
                "text": f"{table} · {parameter} · {lines[row]}",
                "sheet": table,
                "table": table,
                "parameter": parameter,
                "unit": unit,
                "raw": value["raw"],
                "value": value["value"],
                "cell_type": value["type"],
                "row": row + 1,
                "column": column,
                "region": f"div[{row + 1}]/cell[{column}]",
                "headers": [{"raw": header, "region": [first + 1, last]}],
                "notes": [lines[note]],
                "reason": f"НИИ труда · {table} · строка {row + 1}, столбец {column}",
                "conditions": {**CONDITIONS, **conditions},
                "includes_additions": parameter == "handling_gross",
            }


def display_nii(item):
    lines = original_lines(item["original"])
    first, last, note = HEADERS[item["table"]]
    values = columns(lines[item["row"] - 1])
    if values[item["column"] - 1] != item["raw"]:
        raise ValueError("Исходная ячейка изменилась")
    return {
        "header_text": "\n".join(lines[first:last]),
        "notes": [lines[note]],
        "rows": [
            {"sheet": item["table"], "row": item["row"], "values": values}
        ],
    }
