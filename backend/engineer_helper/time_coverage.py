"""Audit the route against its intended work, including missing steps."""

import math

CUTTING = {
    "turning",
    "boring",
    "drilling",
    "milling",
    "grinding",
    "threading",
    "splines",
}


def counter(expected, gaps):
    return {
        "complete": len(expected.difference(gaps)),
        "total": len(expected),
        "gaps": gaps,
    }


def planned_steps(operation):
    for i, setup in enumerate(operation.get("setups", [])):
        for j, _ in enumerate(setup["transitions"]):
            yield i, j


def input_steps(calculation):
    for i, setup in enumerate(calculation.get("fields", {}).get("setups", [])):
        for j, step in enumerate(setup["transitions"]):
            yield (i, j), step, calculation["setups"][i]["transitions"][j]


def metric(step, name):
    return next(
        (item["value"] for item in step["metrics"] if item["name"] == name),
        None,
    )


def inspect_operation(operation, chains, modes, mode_gaps):
    number = operation["number"]
    calculation = operation.get("calculation", {})
    reasons = list(calculation.get("missing", []))
    if not calculation:
        reasons.append("Нет расчёта")
    if operation.get("hold"):
        reasons.append(str(operation["hold"]))
    cutting = operation["kind"] in CUTTING
    expected = set(planned_steps(operation))
    seen = set()
    linked = set()
    for position, step, result in input_steps(calculation):
        i, j = position
        key = f"{number}/{i + 1}/{j + 1}"
        seen.add(position)
        if not cutting and step.get("method") not in CUTTING:
            continue
        modes.add(key)
        identity = step.get("surface_id")
        if identity not in operation.get("surface_ids", []):
            reasons.append(f"{key} · нет привязки к поверхности")
        else:
            linked.add(identity)
            chains.setdefault(identity, []).append((key, step, result))
        if (
            metric(result, "Минутная подача") is None
            or result["minutes"] is None
        ):
            mode_gaps[key] = "Уточнить режим, ход и число повторений"
            reasons.append(f"{key} · {mode_gaps[key]}")
    if expected != seen:
        reasons.append("Состав переходов не совпадает с маршрутом")
    if cutting:
        absent = sorted(set(operation.get("surface_ids", [])) - linked)
        slots = sorted(expected - seen)
        for index in range(max(len(slots), len(absent))):
            if index < len(slots):
                i, j = slots[index]
                label = f"{i + 1}/{j + 1}"
            else:
                label = absent[index]
            key = f"{number}/{label}"
            modes.add(key)
            mode_gaps[key] = "Нет перехода резания"
        for identity in absent:
            reasons.append(f"{identity} · нет перехода резания")
            chains.setdefault(identity, []).append((number, {}, {}))
        if not operation.get("surface_ids"):
            reasons.append("Укажите обрабатываемую поверхность")
    return reasons


def check_chain(entries):
    previous = None
    for key, step, result in entries:
        if not step or metric(result, "Припуск на сторону") is None:
            return f"{key} · нет припуска"
        before = float(str(step["before"]).replace(",", "."))
        if previous is not None and not math.isclose(previous, before):
            return f"{key} · разрыв цепочки размеров"
        previous = float(str(step["after"]).replace(",", "."))
    if not entries:
        return "Не назначена обработка или основание исключения"
    return ""


def route_coverage(draft):
    chains = {
        row["id"]: []
        for row in draft.get("surfaces", [])
        if not row.get("exclusion")
    }
    modes = set()
    mode_gaps = {}
    time_gaps = {}
    numbers = set()
    for operation in draft["operations"]:
        number = operation["number"]
        numbers.add(number)
        reasons = inspect_operation(operation, chains, modes, mode_gaps)
        if reasons:
            time_gaps[number] = reasons
    surface_gaps = {}
    for identity, entries in chains.items():
        reason = check_chain(entries)
        if reason:
            surface_gaps[identity] = reason
            for key, _, _ in entries:
                number = key.split("/")[0]
                time_gaps.setdefault(number, []).append(
                    f"{identity} · {reason}"
                )
    return {
        "allowances": counter(set(chains), surface_gaps),
        "modes": counter(modes, mode_gaps),
        "times": counter(numbers, time_gaps),
    }
