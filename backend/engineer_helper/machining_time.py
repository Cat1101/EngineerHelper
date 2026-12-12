"""Local engineering estimates, one sequential operation per calculation."""

import math
import re

METHODS = {"turning", "boring", "drilling", "milling", "timed"}
FORMULAS = {
    "turning": "Z = (Dдо − Dпосле) / 2",
    "boring": "Z = (Dпосле − Dдо) / 2",
    "drilling": "Z = (Dпосле − Dдо) / 2",
    "milling": "Z = Hдо − Hпосле",
    "timed": "То = t × k",
}


def number(
    row, field, title, missing, *, zero=False, integer=False, optional=False
):
    value = row.get(field)
    if value is None or value == "":
        if not optional:
            missing.append(title)
        return None
    text = str(value).strip().replace(",", ".")
    if len(text) > 24 or not re.fullmatch(r"\d+(?:\.\d+)?", text):
        raise ValueError(f"{title} — требуется неотрицательное число.")
    result = float(text)
    if result > 9_999_999 or (not zero and result == 0):
        raise ValueError(f"{title} — проверьте диапазон до 9 999 999.")
    if integer and not result.is_integer():
        raise ValueError(f"{title} — требуется целое число.")
    return int(result) if integer else result


def source(row, key, title, missing):
    text = row.get(key, "")
    if not isinstance(text, str) or len(text) > 600:
        raise ValueError(f"{title} — до 600 символов.")
    if not text.strip():
        missing.append(title)
    return text.strip()


def measure(name, value, unit, formula):
    return {"name": name, "value": value, "unit": unit, "formula": formula}


def allowance(row, method, passes, missing):
    before = number(
        row,
        "before",
        "Размер до обработки, мм",
        missing,
        zero=method == "drilling",
    )
    after = number(row, "after", "Размер после обработки, мм", missing)
    if before is None or after is None:
        return []
    stock = before - after
    if method in {"boring", "drilling"}:
        stock = -stock
    if method != "milling":
        stock /= 2
    if stock <= 0:
        raise ValueError(
            "Размеры не дают положительного припуска для выбранного перехода."
        )
    metrics = [measure("Припуск на сторону", stock, "мм", FORMULAS[method])]
    if passes:
        metrics.append(
            measure("Глубина за проход", stock / passes, "мм", "ap = Z / i")
        )
    return metrics


def cutting(row, method, missing):
    passes = number(row, "passes", "Проходы", missing, integer=True)
    metrics = allowance(row, method, passes, missing)
    speed = number(row, "speed", "Скорость резания, м/мин", missing)
    diameter = number(row, "diameter", "Расчётный диаметр, мм", missing)
    feed = number(row, "feed", "Подача", missing)
    limit = number(
        row,
        "rpm_limit",
        "Предел оборотов",
        missing,
        integer=True,
        optional=True,
    )
    teeth = 1
    if method == "milling":
        teeth = number(row, "teeth", "Число зубьев", missing, integer=True)
    length = number(row, "length", "Рабочий ход, мм", missing)
    count = number(row, "count", "Повторения", missing, integer=True)
    if not speed or not diameter:
        return metrics, None
    rpm = math.floor(1000 * speed / (math.pi * diameter))
    if limit:
        rpm = min(rpm, limit)
    if rpm < 1:
        raise ValueError(
            "Проверьте диаметр и скорость. Частота ниже 1 об/мин."
        )
    formula = "n = ⌊1000 V / (π D)⌋"
    if limit:
        formula += f", не выше {limit}"
    metrics.append(measure("Частота вращения", rpm, "об/мин", formula))
    actual = math.pi * diameter * rpm / 1000
    metrics.append(
        measure("Скорость при n", actual, "м/мин", "Vф = π D n / 1000")
    )
    if not feed or not teeth:
        return metrics, None
    minute_feed = feed * rpm * teeth
    formula = "Vf = fz × z × n" if method == "milling" else "Vf = f × n"
    metrics.append(measure("Минутная подача", minute_feed, "мм/мин", formula))
    if not length or not passes or not count:
        return metrics, None
    minutes = length * passes * count / minute_feed
    metrics.append(
        measure("Основное время", minutes, "мин", "То = L × i × k / Vf")
    )
    return metrics, minutes


def transition(row):
    missing = []
    method = row.get("method")
    if method not in METHODS:
        raise ValueError("Выберите метод расчёта перехода.")
    reference = source(
        row, "mode_reference", "Источник режима и хода", missing
    )
    if method == "timed":
        duration = number(row, "minutes", "Основное время, мин", missing)
        count = number(row, "count", "Повторения", missing, integer=True)
        metrics = []
        minutes = None
        if duration and count:
            minutes = duration * count
            metrics.append(
                measure("Основное время", minutes, "мин", FORMULAS[method])
            )
    else:
        metrics, minutes = cutting(row, method, missing)
    return {
        "metrics": metrics,
        "missing": missing,
        "reference": reference,
        "minutes": minutes,
    }


def setup_time(row):
    missing = []
    reference = source(row, "setup_reference", "Источник Тпз", missing)
    prepare = number(row, "prepare", "Подготовка, мин", missing, zero=True)
    finish = number(row, "finish", "Завершение, мин", missing, zero=True)
    setup_minutes = (
        None if prepare is None or finish is None else prepare + finish
    )
    transitions = row["transitions"]
    if not isinstance(transitions, list) or not 1 <= len(transitions) <= 40:
        raise ValueError("Требуется от 1 до 40 переходов на установ.")
    return {
        "reference": reference,
        "missing": missing,
        "minutes": setup_minutes,
        "transitions": [transition(step) for step in transitions],
    }


def total(values):
    series = list(values)
    if None in series:
        return None
    return math.fsum(series)


def calculate_operation(fields):
    rows = fields.get("setups")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
        raise ValueError("Требуется от 1 до 20 установов.")
    setups = [setup_time(row) for row in rows]
    missing = []
    for index, setup in enumerate(setups, 1):
        missing.extend(
            f"Установ {index} · {item}" for item in setup["missing"]
        )
        for position, step in enumerate(setup["transitions"], 1):
            missing.extend(
                f"Установ {index}, переход {position} · {item}"
                for item in step["missing"]
            )
    main = total(
        step["minutes"] for setup in setups for step in setup["transitions"]
    )
    preparation = total(setup["minutes"] for setup in setups)
    auxiliary = number(
        fields, "auxiliary", "Вспомогательное время, мин", missing, zero=True
    )
    service = number(
        fields, "service", "Обслуживание, мин", missing, zero=True
    )
    rest = number(fields, "rest", "Отдых, мин", missing, zero=True)
    batch = number(fields, "batch_size", "Партия, шт.", missing, integer=True)
    source(fields, "piece_reference", "Источник составляющих Тшт", missing)
    source(fields, "batch_reference", "Источник объёма партии", missing)
    piece = total([main, auxiliary, service, rest])
    batch_time = None
    per_part = None
    if batch and piece is not None and preparation is not None:
        batch_time = piece * batch + preparation
        per_part = batch_time / batch
    summary = [
        measure("Основное", main, "мин/шт.", "То = Σ То переходов"),
        measure("Тшт", piece, "мин/шт.", "Тшт = То + Тв + Тобс + Тотд"),
        measure(
            "Тпз",
            preparation,
            "мин/партию",
            "Тпз = Σ (подготовка + завершение)",
        ),
        measure("Партия", batch_time, "мин", "Тпарт = Тшт × N + Тпз"),
        measure("Тшт-к", per_part, "мин/шт.", "Тшт-к = Тпарт / N"),
    ]
    return {
        "fields": fields,
        "production": "Мелкосерийное",
        "utilization": 0.75,
        "method": "Последовательная обработка, одна наладка каждого установа на партию. Коэффициент загрузки учитывается отдельно при планировании.",
        "status": "incomplete" if missing else "calculated",
        "missing": missing,
        "setups": setups,
        "summary": summary,
    }
