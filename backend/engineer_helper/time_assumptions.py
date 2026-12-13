"""Validate individual proposals. Only the server assigns scope and reads sources."""

import math
import re

from .machining_time import calculate_operation, transition
from .plant_resources import check_text
from .route_plan import positive
from .time_coverage import CUTTING
from .time_parameters import step_units

TRAVEL = {"approach", "overrun"}
MODE = {"speed", "feed", "passes"}
DESCRIPTION = {"reason", "alternative", "verify"}
FIELDS = DESCRIPTION | {"value", "unit", "zero_reason"}


def validate_assumption(name, raw, unit):
    if not isinstance(raw, dict):
        raise TypeError("Нет объекта допущения")
    allowed = FIELDS
    if name == "minutes":
        allowed = allowed | {"action"}
    if name == "service_rest_percent" and "action" in raw:
        if not check_text(raw["action"], 450):
            raise ValueError("Нужно текстовое пояснение к проценту")
        allowed = allowed | {"action"}
    if name == "overrun":
        allowed = allowed | {"edge"}
        if "edge" in raw and raw["edge"] not in ("start", "end"):
            raise ValueError("Неизвестный край хода")
    if set(raw) - allowed:
        raise ValueError("Лишнее поле или ссылка вне выдачи")
    if raw.get("unit") != unit:
        raise ValueError(f"Требуется единица {unit}")
    value = raw.get("value")
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= 9_999_999
        or not math.isfinite(value)
        or not re.fullmatch(r"\d+(?:\.\d{1,8})?", str(value))
    ):
        raise ValueError("Требуется неотрицательное число")
    if value == 0 and (
        name not in TRAVEL or not check_text(raw.get("zero_reason"), 300)
    ):
        raise ValueError("Ноль недопустим или не обоснован отдельно")
    if name in {"passes", "load"} and not float(value).is_integer():
        raise ValueError("Требуется целое число")
    for key in sorted(DESCRIPTION):
        if key == "reason" and value == 0 and not raw.get("reason"):
            continue
        if check_text(raw.get(key), 450).casefold() in {
            "",
            "null",
            "none",
            "-",
            "нет",
        }:
            raise ValueError(
                f"{key} · требуется строка длиной от 1 до 450 символов"
            )
    if name == "minutes":
        action = check_text(raw.get("action"), 160)
        if not action or re.search(
            r"итого|суммарн|операци[яию]|тшт|тпз|весь цикл",
            action,
            re.IGNORECASE,
        ):
            raise ValueError("Нужен один конкретный приём")
    return value


def estimate_units(step):
    method = step["method"]
    if method in CUTTING:
        names = TRAVEL | MODE
        if method == "threading":
            names = names - {"feed"}
    elif method == "heat_treatment":
        names = {"minutes", "cycle", "load"}
    elif method == "timed":
        return {}
    else:
        names = {"minutes"}
    units = step_units(step)
    return {key: units[key] for key in sorted(names) if key in units}


def select_assumption(row, name, raw, unit):
    if name in row.get("blocked_by_source", []):
        raise ValueError("Разрешите конфликт с картой")
    if row.get(name) is not None:
        raise ValueError("Значение уже задано")
    if name in MODE and (row.get("mode_table") or row.get("mode_candidate")):
        raise ValueError("Нельзя заменять карту или обходить её ограничения")
    value = validate_assumption(name, raw, unit)
    row[name] = value
    record = dict(raw)
    if not value and not record.get("reason"):
        record["reason"] = raw["zero_reason"]
    row.setdefault("assumptions", {})[name] = record


def read_assumptions(step, raw):
    offered = raw.get("assumptions")
    if not isinstance(offered, dict):
        return
    units = estimate_units(step)
    for name, proposal in offered.items():
        if proposal is None:
            continue
        try:
            if name not in units:
                raise ValueError("Параметр неприменим к этому методу")
            if name in MODE:
                validate_assumption(name, proposal, units[name])
                step.setdefault("pending_mode", {})[name] = proposal
            else:
                select_assumption(step, name, proposal, units[name])
        except (ValueError, TypeError) as error:
            step.setdefault("rejected_inputs", {})[name] = str(error)


def mode_blocker(step, fields, stock):
    if step.get("mode_table") or step.get("mode_candidate"):
        return "Приоритет карты, проверьте условия её применения"
    if step.get("issues") or not step.get("mode_reference"):
        return "Проверьте геометрию и условия перехода"
    if not stock.get("material") or not fields.get("conditions"):
        return "Не заданы материал или условия операции"
    tool = step.get("resource", {})
    if not tool.get("basis") or tool.get("status") == "cooperation":
        return "Не обоснован инструмент для обработки на предприятии"
    if not fields.get("machine_id") or not step.get("rpm_limit"):
        return "Нет станка с подтверждённым ограничением оборотов"
    method = step["method"]
    if method == "turning":
        if not step.get("cut") or step.get("internal"):
            return "Для этого вида точения нет методики продольного хода"
        if positive(step.get("diameter")) != positive(step.get("before")):
            return "Расчётный диаметр не совпадает с исходным"
        maximum = fields["limits"].get("over_slide_mm")
        if maximum and (positive(step.get("before")) or 0) > maximum:
            return "Превышен допустимый диаметр над суппортом"
    if method == "threading" and not positive(step.get("feed")):
        return "Нет подтверждённого шага резьбы"
    return ""


def apply_mode_estimate(step, fields, stock, offered):
    blocker = mode_blocker(step, fields, stock)
    if blocker:
        raise ValueError(blocker)
    units = estimate_units(step)
    trial = {**step, "assumptions": dict(step.get("assumptions", {}))}
    for name, proposal in offered.items():
        if name not in MODE or name not in units:
            raise ValueError("Неприменимый параметр режима")
        select_assumption(trial, name, proposal, units[name])
    if trial["method"] in {"turning", "boring"}:
        feeds = fields["limits"].get("longitudinal_feeds")
        if feeds and positive(trial.get("feed")) not in feeds:
            raise ValueError("Подача не совпадает с доступной ступенью")
    metrics = transition(trial)["metrics"]
    available = {item["name"] for item in metrics if item["value"] is not None}
    if not {"Глубина за проход", "Минутная подача"} <= available:
        raise ValueError("Не подтверждены съём, проходы или настройки станка")
    step.update(trial)


def resolve_modes(operations, stock):
    for operation in operations:
        fields = operation.get("calculation", {}).get("fields", {})
        changed = False
        for setup in fields.get("setups", []):
            for step in setup["transitions"]:
                if step["method"] in CUTTING and not step.get("speed"):
                    reason = mode_blocker(step, fields, stock)
                    if reason:
                        step["mode_gap"] = reason
                offered = step.pop("pending_mode", {})
                if not offered:
                    continue
                try:
                    apply_mode_estimate(step, fields, stock, offered)
                    changed = True
                except ValueError as error:
                    step.setdefault("rejected_inputs", {})["mode"] = str(error)
        if changed:
            operation["calculation"] = calculate_operation(fields)
