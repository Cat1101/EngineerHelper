"""Local engineering estimates, one sequential operation per calculation."""

import math
import re

from .batch_setups import verify_batch_setups
from .time_coverage import CUTTING
from .turning_schedule import verified_passes

TIMED = {
    "timed": "Хронометраж одного действия",
    "blank": "Раскрой или получение одной заготовки",
    "heat_treatment": "Труд оператора на одну загрузку печи",
    "deburring": "Ручной приём зачистки одной зоны",
    "fitting": "Один цикл доводки и проверки контакта",
    "marking": "Один оттиск или цикл маркировки",
    "inspection": "Одно измерение или контроль одной зоны",
}
METHODS = set(TIMED) | CUTTING
FORMULAS = {
    "turning": "Z = (Dдо − Dпосле) / 2",
    "boring": "Z = (Dпосле − Dдо) / 2",
    "drilling": "Z = (Dпосле − Dдо) / 2",
    "milling": "Z = Hдо − Hпосле",
    "grinding": "Z = |Dдо − Dпосле| / 2",
    "splines": "Z = (Dвершин − Dвпадин) / 2",
    "threading": "Z = |Dдо − Dпосле| / 2",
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
    internal = method in {"boring", "drilling"} or (
        method in {"grinding", "threading"} and row.get("internal") is True
    )
    if internal:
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


def selected_rpm(row, speed, diameter, missing):
    limit = number(
        row,
        "rpm_limit",
        "Предел оборотов",
        missing,
        integer=True,
        optional=True,
    )
    if not speed or not diameter:
        return None, ""
    target = 1000 * speed / (math.pi * diameter)
    rpm = math.floor(target)
    formula = "n = ⌊1000 V / (π D)⌋"
    if limit:
        rpm = min(rpm, limit)
        formula += f", не выше {limit}"
    steps = row.get("rpm_steps")
    if steps:
        if not isinstance(steps, list) or len(steps) > 200:
            raise ValueError("Проверьте ступени частоты вращения.")
        choices = [
            number(
                {"rpm": value},
                "rpm",
                "Ступень оборотов",
                missing,
            )
            for value in steps
        ]
        maximum = min(target, limit) if limit else target
        rpm = max(
            (value for value in choices if value and value <= maximum),
            default=0,
        )
        formula = (
            "n = max доступных ступеней ≤ 1000 V / (π D) и предела станка"
        )
    minimum = number(
        row, "rpm_min", "Нижний предел оборотов", missing, optional=True
    )
    if rpm < (minimum or 1):
        missing.append("Нет доступной частоты вращения в пределах станка")
        return None, ""
    return rpm, formula


def travel(row, missing):
    length = number(row, "length", "Рабочий ход, мм", missing)
    if "approach" not in row and "overrun" not in row:
        return length
    approach = number(row, "approach", "Подвод, мм", missing, zero=True)
    overrun = number(row, "overrun", "Перебег, мм", missing, zero=True)
    return total([length, approach, overrun])


def scheduled_turning(row, metrics, missing, length, count):
    schedule = verified_passes(row)
    if not schedule:
        missing.append("Проходы не соответствуют карте или настройкам станка")
        return metrics, None
    feed = number(row, "feed", "Подача, мм/об", missing)
    feeds = []
    times = []
    for index, item in enumerate(schedule, 1):
        rpm = item["rpm"]
        minute_feed = feed * rpm
        feeds.append(minute_feed)
        prefix = f"Проход {index} · "
        limits = f"Ø{item['before']:g} → Ø{item['after']:g} мм"
        metrics.append(
            measure(prefix + limits, rpm, "об/мин", "Ступень 1К625")
        )
        for key, name in (("before", "V до"), ("after", "V после")):
            speed = math.pi * item[key] * rpm / 1000
            metrics.append(
                measure(prefix + name, speed, "м/мин", "V = π D n / 1000")
            )
        metrics.append(
            measure(prefix + "Vf", minute_feed, "мм/мин", "Vf = f × n")
        )
        if length and count:
            times.append(length * count / minute_feed)
            metrics.append(
                measure(prefix + "То", times[-1], "мин", "То = L × k / Vf")
            )
    metrics.append(
        measure("Минутная подача", min(feeds), "мм/мин", "Минимум по проходам")
    )
    if not times:
        return metrics, None
    metrics.append(measure("Путь", length, "мм", "L = l + подвод + перебег"))
    minutes = math.fsum(times)
    metrics.append(
        measure("Основное время", minutes, "мин", "То = Σ То проходов")
    )
    return metrics, minutes


def cutting(row, method, missing):
    passes = number(row, "passes", "Проходы", missing, integer=True)
    metrics = allowance(row, method, passes, missing)
    speed = number(row, "speed", "Скорость резания, м/мин", missing)
    diameter = number(row, "diameter", "Расчётный диаметр, мм", missing)
    length = travel(row, missing)
    count = number(row, "count", "Повторения", missing, integer=True)
    for key, actual, label in (
        ("diameter_limit", diameter, "Диаметр"),
        ("stroke_mm", length, "Ход"),
    ):
        limit = number(row, key, label, missing, optional=True)
        if actual and limit and actual > limit:
            missing.append(f"{label} превышает предел станка {limit:g} мм")
            return metrics, None
    if "passes" in row.get("mode_table", {}):
        return scheduled_turning(row, metrics, missing, length, count)
    rpm, formula = selected_rpm(row, speed, diameter, missing)
    if not rpm:
        return metrics, None
    metrics.append(measure("Частота вращения", rpm, "об/мин", formula))
    actual = math.pi * diameter * rpm / 1000
    metrics.append(
        measure("Скорость при n", actual, "м/мин", "Vф = π D n / 1000")
    )
    if row.get("mode_table") and row.get("after"):
        minimum_speed = (
            math.pi
            * number(row, "after", "Диаметр после", missing)
            * rpm
            / 1000
        )
        metrics.append(
            measure(
                "Скорость на конечном диаметре",
                minimum_speed,
                "м/мин",
                "Vmin = π Dпосле n / 1000",
            )
        )
    if method in {"grinding", "splines"}:
        minute_feed = number(row, "feed", "Продольная подача, мм/мин", missing)
        formula = "Vf по настройке продольного хода, мм/мин"
    else:
        feed = number(row, "feed", "Подача, мм/об или мм/зуб", missing)
        teeth = 1
        formula = "Vf = f × n"
        if method == "milling":
            teeth = number(row, "teeth", "Число зубьев", missing, integer=True)
            formula = "Vf = fz × z × n"
        if method == "threading":
            formula = "Vf = P × n (однозаходная резьба)"
        minute_feed = feed * rpm * teeth if feed and teeth else None
    if not minute_feed:
        return metrics, None
    feed_limit = number(
        row, "feed_limit", "Предел подачи", missing, optional=True
    )
    if feed_limit and minute_feed > feed_limit:
        missing.append("Подача выше предела станка, изменить настройку")
        return metrics, None
    metrics.append(measure("Минутная подача", minute_feed, "мм/мин", formula))
    if not length or not passes or not count:
        return metrics, None
    if "approach" in row:
        metrics.append(
            measure("Путь", length, "мм", "L = l + подвод + перебег")
        )
    minutes = length * passes * count / minute_feed
    formula = "То = L × i × k / Vf"
    if method == "threading" and row.get("phase") == "tap":
        if row.get("reverse_same_speed") is not True or not row.get(
            "reverse_basis"
        ):
            missing.append("Обратный ход метчика и обоснование оборотов")
            return metrics, None
        minutes *= 2
        formula = "То = 2 × L × i × k / (P × n), nобр = n"
    metrics.append(measure("Основное время", minutes, "мин", formula))
    return metrics, minutes


def direct_time(row, method, missing, batch):
    duration = number(row, "minutes", "Основное время, мин", missing)
    count = number(row, "count", "Повторения", missing, integer=True)
    metrics = []
    load = 1
    cycle = None
    if method == "heat_treatment" or row.get("load"):
        load = number(row, "load", "Размер загрузки", missing, integer=True)
        cycle = number(row, "cycle", "Цикл оборудования, мин", missing)
        metrics.append(
            measure(
                "Цикл оборудования",
                cycle,
                "мин/загрузку",
                "Учитывается отдельно от труда оператора",
            )
        )
    if not duration or not count or not load:
        return metrics, None
    minutes = duration * count / load
    formula = TIMED[method] + " · То = t × k"
    if batch and (load > 1 or cycle):
        loads = math.ceil(batch / load) * count
        minutes = duration * loads / batch
        formula = TIMED[method] + " · То = t × загрузки / N"
        metrics.extend(
            [
                measure("Загрузки", loads, "шт.", "⌈N / размер загрузки⌉ × k"),
                measure(
                    "Занятость оборудования",
                    cycle * loads if cycle else None,
                    "мин/партию",
                    "Цикл × загрузки",
                ),
            ]
        )
    elif load > 1:
        formula += " / размер загрузки"
    metrics.append(measure("Основное время", minutes, "мин", formula))
    return metrics, minutes


def transition(row, batch=None):
    missing = []
    method = row.get("method")
    if method not in METHODS:
        raise ValueError("Выберите метод расчёта перехода.")
    reference = source(
        row, "mode_reference", "Источник режима и хода", missing
    )
    if row.get("surface_mode") == "facing":
        missing.append(
            "Торцевание требует радиального хода, методика не поддерживается"
        )
        metrics, minutes = [], None
    elif method in TIMED:
        metrics, minutes = direct_time(row, method, missing, batch)
    else:
        metrics, minutes = cutting(row, method, missing)
    return {
        "metrics": metrics,
        "missing": missing,
        "reference": reference,
        "minutes": minutes,
    }


def setup_time(row, batch=None):
    missing = []
    reference = source(row, "setup_reference", "Источник Тпз", missing)
    package = number(
        row, "setup_total", "Комплекс Тпз, мин", missing, optional=True
    )
    prepare = number(
        row,
        "prepare",
        "Подготовка, мин",
        missing,
        zero=True,
        optional=bool(package),
    )
    finish = number(
        row,
        "finish",
        "Завершение, мин",
        missing,
        zero=True,
        optional=bool(package),
    )
    if package and (prepare is not None or finish is not None):
        raise ValueError(
            "Укажите Тпз за весь комплекс или отдельные составляющие."
        )
    if 0 in (prepare, finish):
        source(
            row, "zero_reason", "Обоснование нулевого времени наладки", missing
        )
    setup_minutes = package or (
        None if prepare is None or finish is None else prepare + finish
    )
    transitions = row["transitions"]
    if not isinstance(transitions, list) or not 1 <= len(transitions) <= 40:
        raise ValueError("Требуется от 1 до 40 переходов на установ.")
    return {
        "reference": reference,
        "missing": missing,
        "minutes": setup_minutes,
        "transitions": [transition(step, batch) for step in transitions],
    }


def total(values):
    series = list(values)
    if None in series:
        return None
    return math.fsum(series)


def setup_totals(rows, setups, missing):
    seen = {}
    durations = []
    for index, (row, setup) in enumerate(zip(rows, setups), 1):
        identity = source(row, "setup_id", "Наладка", []) or index
        values = (
            row.get("prepare"),
            row.get("finish"),
            row.get("setup_total"),
        )
        if identity in seen:
            if seen[identity] != values:
                missing.append(f"Разное время одной наладки {identity}")
                return None
            setup["shared"] = True
            continue
        seen[identity] = values
        durations.append(setup["minutes"])
    return total(durations)


def working_time(rows, setups):
    durations = []
    for row, setup in zip(rows, setups):
        simultaneous = {}
        for data, result in zip(row["transitions"], setup["transitions"]):
            minutes = result["minutes"]
            if minutes is None:
                return None
            group = source(data, "parallel", "Группа перекрытия", [])
            if group:
                simultaneous[group] = max(simultaneous.get(group, 0), minutes)
            else:
                durations.append(minutes)
        durations.extend(simultaneous.values())
    return total(durations)


def calculate_operation(fields):
    rows = fields.get("setups")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
        raise ValueError("Требуется от 1 до 20 установов.")
    verify_batch_setups(fields)
    missing = []
    batch = number(fields, "batch_size", "Партия, шт.", missing, integer=True)
    setups = [setup_time(row, batch) for row in rows]
    for index, setup in enumerate(setups, 1):
        missing.extend(
            f"Установ {index} · {item}" for item in setup["missing"]
        )
        for position, step in enumerate(setup["transitions"], 1):
            missing.extend(
                f"Установ {index}, переход {position} · {item}"
                for item in step["missing"]
            )
    main = working_time(rows, setups)
    preparation = setup_totals(rows, setups, missing)
    auxiliary = number(
        fields, "auxiliary", "Вспомогательное время, мин", missing, zero=True
    )
    percent = number(
        fields,
        "service_rest_percent",
        "Обслуживание и отдых, %",
        missing,
        optional=True,
    )
    if percent:
        if fields.get("service") not in (None, "") or fields.get(
            "rest"
        ) not in (None, ""):
            raise ValueError(
                "Выберите минуты или общий процент обслуживания и отдыха."
            )
        operating = total([main, auxiliary])
        extra = None if operating is None else operating * percent / 100
        additions = [extra]
    else:
        service = number(
            fields, "service", "Обслуживание, мин", missing, zero=True
        )
        rest = number(fields, "rest", "Отдых, мин", missing, zero=True)
        additions = [service, rest]
    if 0 in [auxiliary, *additions]:
        source(fields, "zero_reason", "Обоснование нулевого времени", missing)
    source(fields, "piece_reference", "Источник составляющих Тшт", missing)
    source(fields, "batch_reference", "Источник объёма партии", missing)
    piece = total([main, auxiliary, *additions])
    batch_time = None
    per_part = None
    if batch and piece is not None and preparation is not None:
        batch_time = piece * batch + preparation
        per_part = batch_time / batch
    summary = [
        measure(
            "Основное",
            main,
            "мин/шт.",
            "То = Σ То, для параллельной группы учитывается максимум",
        ),
        measure("Тшт", piece, "мин/шт.", "Тшт = То + Тв + Тобс + Тотд"),
        measure(
            "Тпз",
            preparation,
            "мин/партию",
            "Тпз = Σ комплексных и раздельных наладок"
            if any(row.get("setup_total") for row in rows)
            else "Тпз = Σ (подготовка + завершение)",
        ),
        measure("Партия", batch_time, "мин", "Тпарт = Тшт × N + Тпз"),
        measure("Тшт-к", per_part, "мин/шт.", "Тшт-к = Тпарт / N"),
    ]
    basis = fields.get("time_basis", {})
    if (
        percent == 8
        and basis.get("service_percent") == basis.get("rest_percent") == 4
    ):
        for label in ("Обслуживание", "Отдых"):
            summary.append(
                measure(
                    label,
                    extra / 2 if extra is not None else None,
                    "мин/шт.",
                    "(То + Тв) × 4 / 100",
                )
            )
    elif percent:
        summary.append(
            measure(
                "Обслуживание и отдых",
                extra,
                "мин/шт.",
                "Тдоп = (То + Тв) × П / 100",
            )
        )
    return {
        "fields": fields,
        "production": "Мелкосерийное",
        "utilization": 0.75,
        "method": "Наладка с одним ID учитывается один раз на партию. Переходы последовательны, внутри группы перекрытия берётся максимум. Тв включает только неперекрываемые действия на деталь. Загрузка 0,75 характеризует доступный фонд оборудования, без поправки к трудоёмкости.",
        "status": "incomplete" if missing else "calculated",
        "missing": missing,
        "setups": setups,
        "summary": summary,
    }
