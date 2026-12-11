import re
from decimal import Decimal
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .qwen_scan_skill import SKILL_FILE, STACKED_TEXT, ask
from .rules import DIAMETER
from .thread_labels import thread_callout
from .vision import encode_image


ROLE_LABELS = {
    "gear_outer": ("Наружный диаметр венца", "external_diameter"),
    "outer": ("Наружный диаметр", "external_diameter"),
    "rim_inner": ("Внутренний диаметр обода", "other"),
    "hub": ("Наружный диаметр ступицы", "external_diameter"),
    "shaft_journal": ("Диаметр концевой шейки вала", "external_diameter"),
    "shaft_step": ("Наружный диаметр ступени вала", "external_diameter"),
    "eccentric_diameter": ("Диаметр эксцентрика", "external_diameter"),
    "bore": ("Диаметр центрального отверстия", "hole_diameter"),
    "hole": ("Диаметр отверстия", "hole_diameter"),
    "hole_circle": ("Диаметр окружности центров отверстий", "other"),
    "rim_width": ("Ширина венца", "size"),
    "width": ("Ширина детали", "size"),
    "overall_length": ("Общая длина", "size"),
    "axial_length": ("Длина участка вдоль оси", "size"),
    "eccentricity": ("Смещение оси эксцентрика", "size"),
    "web": ("Толщина диска", "size"),
    "keyway": ("Ширина шпоночного паза", "size"),
    "keyway_height": ("Размер до дна шпоночного паза", "size"),
    "linear": ("Линейный размер", "size"),
    "radius": ("Радиус", "other"),
    "chamfer": ("Фаска", "angle"),
    "geometric_tolerance": ("Геометрический допуск", "other"),
}
GEAR_LABELS = {
    "module": "Модуль m",
    "tooth_count": "Число зубьев z",
    "reference_profile": "Исходный контур",
    "shift_coefficient": "Коэффициент смещения x",
    "accuracy_standard": "ГОСТ степени точности",
    "accuracy": "Степень точности",
    "pitch_diameter": "Диаметр делительной окружности",
}
DIAMETER_ROLES = {
    "gear_outer",
    "outer",
    "rim_inner",
    "hub",
    "shaft_journal",
    "shaft_step",
    "eccentric_diameter",
    "bore",
    "hole",
    "hole_circle",
}
HOLE_LABEL = re.compile(r"^(\d+)\s*[oо][mмтt][bвv]\.?(?=\s*⌀)", re.I)
ACCURACY_CODE = re.compile(
    r"(?<![\d.,])\d+(?:\s*[-–]\s*\d+){1,2}\s*[-–]\s*[хxвbнhсc]",
    re.I,
)


@lru_cache(maxsize=2)
def instructions(name):
    return (SKILL_FILE.parent / "references" / name).read_text(
        encoding="utf-8"
    )


def normalize_hole_label(raw):
    return HOLE_LABEL.sub(r"\1 отв. ", raw)


def marked_view(drawing, key):
    box = drawing.regions[key]["box"]
    left, top, right, bottom = box
    vertical = bottom - top > (right - left) * 1.25
    horizontal_margin = 125 if vertical else 175
    vertical_margin = 220 if vertical else 125
    border = (
        max(0, round(left) - horizontal_margin),
        max(0, round(top) - vertical_margin),
        min(drawing.image.width, round(right) + horizontal_margin),
        min(drawing.image.height, round(bottom) + vertical_margin),
    )
    image = drawing.image.crop(border)
    if max(image.size) < 1200:
        image = image.resize(
            (image.width * 2, image.height * 2), Image.Resampling.BICUBIC
        )
    x_scale = image.width / (border[2] - border[0])
    y_scale = image.height / (border[3] - border[1])
    pen = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=16)
    x1, y1, x2, y2 = (
        round((left - border[0]) * x_scale),
        round((top - border[1]) * y_scale),
        round((right - border[0]) * x_scale),
        round((bottom - border[1]) * y_scale),
    )
    pen.rectangle((x1, y1, x2, y2), outline="#be103f", width=2)
    start = min(max(0, x1), image.width - 45)
    height = max(0, y1 - 20)
    length = round(font.getlength(key)) + 6
    pen.rectangle((start, height, start + length, height + 19), fill="#be103f")
    pen.text((start + 3, height), key, fill="white", font=font)
    return encode_image(image, png=True)


def read_features(client, drawing, readings, title=None):
    if not readings:
        return {}
    choices = ", ".join(
        f"{key} — {label}" for key, (label, _) in ROLE_LABELS.items()
    )
    roles = {}
    items = list(readings.items())
    overview = drawing.image_parts("sheet")
    scope = f"Наименование детали в штампе: {title}. " if title else ""
    for start in range(0, len(items), 5):
        batch = items[start : start + 5]
        parts = [
            {"type": "text", "text": f"{scope}Роли: {choices}."},
            *overview,
        ]
        for key, raw in batch:
            parts.extend(
                (
                    {"type": "text", "text": f"Метка {key}, подпись {raw}."},
                    marked_view(drawing, key),
                )
            )
        values = ask(
            client, parts, 600, instructions=instructions("features.md")
        )
        roles.update({key: values.get(key) for key, _ in batch})
    return roles


def feature_for(raw, role=None):
    if thread := thread_callout(raw):
        if thread["count"]:
            return (
                f"Метрическая резьба в группе отверстий ({thread['count']} шт.)",
                "hole_diameter",
            )
        if thread["tolerance"] or role == "hole":
            return "Внутренняя метрическая резьба", "hole_diameter"
        return "Метрическая резьба", "other"
    if HOLE_LABEL.match(raw) or re.match(r"^\d+\s+отв", raw, re.I):
        return "Количество и диаметр отверстий", "hole_diameter"
    if re.search(r"[xXхХ×]\s*\d+(?:[.,]\d+)?°", raw):
        return ROLE_LABELS["chamfer"]
    if re.match(r"^[Rr]\s*\d", raw):
        return ROLE_LABELS["radius"]
    if re.match(r"^⌀\s*\d+(?:[.,]\d+)?\s*[a-z]+\d+", raw):
        if (
            role not in DIAMETER_ROLES
            or ROLE_LABELS[role][1] != "external_diameter"
        ):
            role = "outer"
    if role in DIAMETER_ROLES and "⌀" in raw:
        return ROLE_LABELS[role]
    if (
        role in ROLE_LABELS
        and role not in DIAMETER_ROLES | {"chamfer", "radius"}
        and "⌀" not in raw
    ):
        return ROLE_LABELS[role]
    if "⌀" in raw:
        return "Диаметр", "other"
    if "°" in raw:
        return "Угловой размер", "angle"
    return ROLE_LABELS["linear"]


def rule_positions(gray, axis):
    dark = (gray < 130).mean(axis=axis)
    positions = np.flatnonzero(dark > 0.60)
    groups = np.split(positions, np.flatnonzero(np.diff(positions) > 1) + 1)
    return [int(np.median(group)) for group in groups if group.size]


def accuracy_cells(drawing, region, row):
    box = tuple(round(value) for value in drawing.regions[region]["box"])
    table = drawing.image.crop(box)
    gray = np.asarray(table.convert("L"))
    boundaries = sorted({0, table.height, *rule_positions(gray, axis=1)})
    rows = [
        (top, bottom)
        for top, bottom in zip(boundaries, boundaries[1:])
        if bottom - top >= 10
    ]
    columns = [
        x for x in rule_positions(gray, axis=0) if 5 < x < table.width - 5
    ]
    if not (1 <= row <= len(rows)) or not columns:
        return []
    top, bottom = rows[row - 1]
    cut = columns[-1]
    name = table.crop((2, top + 2, columns[0] - 1, bottom - 1))
    value = table.crop((cut + 2, top + 1, table.width - 2, bottom - 1))
    ink_rows = np.flatnonzero(
        (np.asarray(name.convert("L")) < 150).sum(axis=1) > 2
    )
    separated = np.split(ink_rows, np.flatnonzero(np.diff(ink_rows) > 1) + 1)
    if len(separated) > 1 and separated[-1].size >= 5:
        digit_line = separated[-1]
        name = name.crop(
            (0, int(digit_line[0]) - 1, name.width, int(digit_line[-1]) + 2)
        )
    return [
        image.resize(
            (image.width * 6, image.height * 6), Image.Resampling.NEAREST
        )
        for image in (name, value)
    ]


def read_gear_table(client, drawing):
    for region in drawing.regions.values():
        if region["class"] != "table":
            continue
        key = region["id"]
        values = ask(
            client,
            drawing.image_parts(key, enlarge=True),
            400,
            instructions=instructions("gear-table.md"),
        )
        module = values.get("module")
        count = values.get("tooth_count")
        if not (
            isinstance(module, str)
            and re.fullmatch(r"\d+(?:[.,]\d+)?", module)
            and isinstance(count, str)
            and re.fullmatch(r"[1-9]\d*", count)
        ):
            continue
        row = str(values.get("accuracy_row", ""))
        cells = (
            accuracy_cells(drawing, key, int(row)) if row.isdecimal() else []
        )
        if cells:
            parts = [
                {
                    "type": "text",
                    "text": (
                        "Это две ячейки одной строки таблицы. Из левой перепиши "
                        "номер ГОСТ, из правой — всю степень точности, включая "
                        "цифру сразу после сокращения. Верни JSON только с "
                        "accuracy_standard и accuracy. Сохрани префикс ГОСТ."
                    ),
                },
                *[encode_image(cell, png=True) for cell in cells],
            ]
            verify = ask(
                client, parts, 220, instructions="Перепиши текст дословно."
            )
            standard = verify.get("accuracy_standard")
            if isinstance(standard, str) and standard.strip():
                values["accuracy_standard"] = standard
            grade = verify.get("accuracy")
            if isinstance(grade, str) and ACCURACY_CODE.search(grade):
                values["accuracy"] = grade
        grade = values.get("accuracy")
        if isinstance(grade, str):
            code = ACCURACY_CODE.search(grade)
            if code:
                token = (
                    re.sub(r"\s+", "", code[0])
                    .replace("–", "-")
                    .replace("x", "х")
                )
                values["accuracy"] = f"Ст.{token}"
        fields = {
            field: values[field].strip()
            for field in GEAR_LABELS
            if isinstance(values.get(field), str) and values[field].strip()
        }
        return {"region": key, "fields": fields}
    return None


def consistent_gear_roles(readings, roles, fields):
    roles = roles.copy()
    diameter = fields.get("pitch_diameter", "")
    pitch = None
    if re.fullmatch(r"\d+(?:[.,]\d+)?", diameter):
        pitch = Decimal(diameter.replace(",", "."))
    for role in ("gear_outer", "hub", "bore", "hole_circle"):
        group = {
            key: match[1].replace(",", ".")
            for key, raw in readings.items()
            if roles.get(key) == role and (match := DIAMETER.match(raw))
        }
        if role == "gear_outer" and pitch is not None:
            for key, nominal in group.items():
                if Decimal(nominal) <= pitch:
                    roles.pop(key)
            group = {
                key: value for key, value in group.items() if key in roles
            }
        if len({Decimal(value) for value in group.values()}) > 1:
            for key in group:
                roles.pop(key)
    return roles


def apply_scan_card(card, readings, roles, gear, stock, drawing, annotations):
    if gear:
        roles = consistent_gear_roles(readings, roles, gear["fields"])
    dimensions = []
    tolerances = []
    name = (card["title"].get("name") or {}).get("raw", "").casefold()
    for key, raw in readings.items():
        raw = normalize_hole_label(raw)
        role = roles.get(key)
        role = role if isinstance(role, str) else None
        if STACKED_TEXT.search(raw):
            if role == "geometric_tolerance":
                role = None
            if "эксцентрик" in name and re.match(
                r"^\d+(?:[.,]\d+)?\s*[a-z]+\d+\(", raw
            ):
                role = "eccentricity"
        feature, kind = feature_for(raw, role)
        item = {
            "region": key,
            "raw": raw,
            "feature": feature,
            "kind": kind,
            "source": "qwen",
        }
        if role == "geometric_tolerance" and kind == "other":
            tolerances.append(item)
        else:
            dimensions.append(item)
    card["dimensions"] = dimensions
    card["geometric_tolerances"] = (
        annotations["geometric_tolerances"] or tolerances
    )
    card["roughness"] = annotations["roughness"]
    card["gear_table"] = gear
    card["stock"] = (
        stock
        if stock
        and (stock["form"] == "casting" or re.search(r"\d", stock["raw"]))
        else None
    )
    if gear:
        finalize_gear_card(card, roles, drawing)
    elif any(
        item["feature"] == ROLE_LABELS["eccentricity"][0]
        for item in dimensions
    ):
        eccentric_operations(card)
    if not card["stock"] and card["document_type"] == "part_drawing":
        card["review"].append("Уточнить форму и размеры заготовки.")


def eccentric_operations(card):
    operations = []
    outer = next(
        (
            item
            for item in card["dimensions"]
            if item["kind"] == "external_diameter"
        ),
        None,
    )
    if outer:
        operations.append(
            {
                "kind": "turning",
                "region": outer["region"],
                "reason": "Обработка наружных шеек и торцов.",
            }
        )
    offset = next(
        item
        for item in card["dimensions"]
        if item["feature"] == ROLE_LABELS["eccentricity"][0]
    )
    operations.append(
        {
            "kind": "eccentric_turning",
            "region": offset["region"],
            "reason": "Обработка наружных поверхностей со смещёнными осями.",
        }
    )
    if card["geometric_tolerances"]:
        operations.append(
            {
                "kind": "inspection",
                "region": card["geometric_tolerances"][0]["region"],
                "reason": "Контроль геометрических допусков по базам чертежа.",
            }
        )
    card["operations"] = operations
    card["review"] = [
        "Сверить огибающий диаметр эксцентриков, припуск и схему закрепления."
    ]


def finalize_gear_card(card, roles, drawing):
    requirement_classes = {"technical_requirements", "tech_requirement"}
    card["requirements"] = [
        item
        for item in card["requirements"]
        if drawing.regions[item["region"]]["class"] in requirement_classes
    ]
    card["review"] = []
    uncertain = [
        item["raw"]
        for item in card["dimensions"]
        if item["feature"] in {"Диаметр", "Линейный размер"}
    ]
    if uncertain:
        card["review"].append(
            "Уточнить привязку размеров к поверхностям "
            + ", ".join(uncertain)
            + "."
        )
    fields = card["gear_table"]["fields"]
    standard = fields.get("accuracy_standard", "")
    if (
        "13755" in fields.get("reference_profile", "")
        and "1643" not in standard
    ):
        card["review"].append(
            "Сверить ГОСТ степени точности по таблице. Допуски цилиндрических "
            "передач описаны в ГОСТ 1643-81."
        )
    if card["geometric_tolerances"]:
        card["review"].append("Уточнить знак геометрического допуска и базу.")
    gear_operations(card, roles)


def gear_operations(card, roles):
    affected = {"turning", "drilling", "milling", "inspection", "gear_cutting"}
    operations = [
        item
        for item in card["operations"]
        if item["kind"] not in affected
        and (
            item["kind"] != "marking"
            or any(
                req["region"] == item["region"]
                and re.search(r"маркиров|клейм", req["raw"], re.I)
                for req in card["requirements"]
            )
        )
    ]
    gear = card["gear_table"]
    teeth = gear["fields"]["tooth_count"]
    module = gear["fields"]["module"]
    operations.append(
        {
            "kind": "gear_cutting",
            "region": gear["region"],
            "reason": f"Обработка венца, модуль {module}, число зубьев {teeth}.",
        }
    )
    for item in card["dimensions"]:
        key, raw = item["region"], item["raw"]
        role = roles.get(key)
        if role == "gear_outer" and item["kind"] == "external_diameter":
            operations.append(
                {
                    "kind": "turning",
                    "region": key,
                    "reason": f"Обработка наружной цилиндрической поверхности {raw} и торцов.",
                }
            )
        if re.match(r"^\d+\s+отв", raw, re.I):
            operations.append(
                {
                    "kind": "drilling",
                    "region": key,
                    "reason": f"Обработка отверстий по подписи {raw}.",
                }
            )
        if role == "keyway" and item["kind"] == "size":
            operations.append(
                {
                    "kind": "keyway",
                    "region": key,
                    "reason": f"Обработка внутреннего шпоночного паза по размеру {raw}.",
                }
            )
    if card["geometric_tolerances"]:
        operations.append(
            {
                "kind": "inspection",
                "region": card["geometric_tolerances"][0]["region"],
                "reason": "Проверка геометрического допуска и точности венца.",
            }
        )
    card["operations"] = operations
