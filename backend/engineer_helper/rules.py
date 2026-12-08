import re


ROUND_STOCK = re.compile(
    r"^\s*(?:круг\s+)?[⌀Ø∅]?\s*(\d+(?:[,.]\d+)?)\s*(?:[-–−]|ГОСТ\b|$)",
    re.IGNORECASE,
)
DIAMETER = re.compile(r"[⌀Ø∅]\s*(\d+(?:[,.]\d+)?)", re.IGNORECASE)

OPERATION_OPTIONS = {
    "turning": (
        "Наружное точение",
        "Токарный станок или токарный центр",
        "Рабочий диаметр, длина с учётом закрепления и достижимая точность.",
    ),
    "milling": (
        "Фрезерование",
        "Фрезерный станок или обрабатывающий центр",
        "Ходы по осям, доступ инструмента и оснастка.",
    ),
    "eccentric_turning": (
        "Обработка эксцентриков",
        "Токарный станок с оснасткой для эксцентричного базирования",
        "Диапазон смещения оси, закрепление и возможность контроля биения.",
    ),
    "drilling": (
        "Обработка отверстий",
        "Сверлильный станок или обрабатывающий центр",
        "Диаметры, глубины и требуемая точность отверстий.",
    ),
    "gear_cutting": (
        "Нарезание зубчатого венца",
        "Зубофрезерный станок",
        "Модуль, диаметр колеса, исходный контур и требуемая точность.",
    ),
    "keyway": (
        "Обработка внутреннего паза",
        "Долбёжный или протяжной станок",
        "Ширина паза, доступ инструмента и длина обработки.",
    ),
    "sheet_bending": (
        "Гибка",
        "Листогибочный пресс",
        "Длина гиба, толщина, материал и инструмент.",
    ),
    "marking": (
        "Маркировка",
        "Маркировочная установка",
        "Читаемость, место нанесения и требования чертежа.",
    ),
    "inspection": (
        "Контроль",
        "Измерительный пост",
        "Средства измерения, базирование и допуски.",
    ),
}


def round_stock_check(card):
    stock = card.get("stock") or {}
    dimensions = card.get("dimensions", [])
    if card["document_type"] != "part_drawing" or stock.get("form") != "round":
        return {
            "status": "not_applicable",
            "message": "Проверка рассчитана на деталь из круглой заготовки.",
        }

    nominal = ROUND_STOCK.match(stock["raw"])
    outer = []
    for dimension in dimensions:
        if dimension["kind"] != "external_diameter":
            continue
        match = DIAMETER.search(dimension["raw"]) or re.match(
            r"^\s*(\d+(?:[,.]\d+)?)", dimension["raw"]
        )
        if match:
            outer.append((float(match[1].replace(",", ".")), dimension))

    if not nominal or not outer:
        return {
            "status": "needs_input",
            "message": "Уточните диаметр заготовки и наружные диаметры детали.",
        }

    stock_mm = float(nominal[1].replace(",", "."))
    finished_mm, dimension = max(outer, key=lambda item: item[0])
    result = {
        "stock_mm": stock_mm,
        "finished_mm": finished_mm,
        "evidence": [stock["region"], dimension["region"]],
    }
    if stock_mm < finished_mm:
        stock_label = f"{stock_mm:g}".replace(".", ",")
        finished_label = f"{finished_mm:g}".replace(".", ",")
        return {
            **result,
            "status": "nominal_conflict",
            "message": (
                f"Заготовка ⌀{stock_label} меньше наружной ступени "
                f"⌀{finished_label}. Уточните заготовку."
            ),
        }
    return {
        **result,
        "status": "check_allowance",
        "message": "Номиналы совместимы. Для выбора заготовки проверьте допуски и припуск.",
    }


def machine_hints(card, stock_check, regions):
    hole_evidence = any(
        dimension["kind"] == "hole_diameter"
        and (
            dimension.get("source") == "engineer"
            or regions.get(dimension["region"], {}).get("class")
            in {"dimension", "hole_callout"}
        )
        for dimension in card["dimensions"]
    ) or any(item["class"] == "hole_callout" for item in regions.values())
    name = (card["title"].get("name") or {}).get("raw", "").casefold()
    has_turning = any(item["kind"] == "turning" for item in card["operations"])
    hints = []
    for item in card["operations"]:
        if item["kind"] == "drilling" and not hole_evidence:
            continue
        if (
            item["kind"] == "milling"
            and name in {"ось", "вал"}
            and has_turning
        ):
            if re.search(r"фас[ко]", item["reason"], re.I) and not re.search(
                r"паз|лыск", item["reason"], re.I
            ):
                continue
        label, type_name, checks = OPERATION_OPTIONS[item["kind"]]
        hints.append(
            {
                "operation": label,
                "candidate": type_name,
                "checks": checks,
                "reason": item["reason"],
                "region": item["region"],
                "status": "Уточнить заготовку"
                if stock_check["status"] == "nominal_conflict"
                else "Предварительно",
            }
        )
    return hints
