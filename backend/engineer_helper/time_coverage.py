"""Audit the route against its intended work, including missing steps."""

import math
import re

from .finishing_allowance import allowance_issue
from .pdf_dimensions import spline_signatures
from .thread_preparation import (
    checked_card,
    method_for,
    surface_mode,
    verify_pair,
)
from .time_holds import dependency_holds, held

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


def geometry_issue(step, evidence, limits):
    method = step.get("method")
    if method == "splines":
        label = evidence.get(step.get("drawing_ref"), {}).get("label", "")
        after = decimal(step.get("after") or 0)
        if after and any(
            after >= float(row[0]) for row in spline_signatures(label)
        ):
            return "Для глубины шлицев нужен диаметр впадин меньше диаметра вершин"
        maximum = limits.get("workpiece_mm")
    elif method == "turning":
        maximum = limits.get("swing_mm")
    else:
        return None
    if maximum and decimal(step.get("before") or 0) > maximum:
        return f"Диаметр до обработки превышает предел станка {maximum:g} мм"
    return None


def inspect_operation(operation, chains, modes, mode_gaps, evidence):
    number = operation["number"]
    calculation = operation.get("calculation", {})
    reasons = list(calculation.get("missing", []))
    reasons.extend(operation.get("allowance_issues", []))
    reasons.extend(operation.get("direct_issues", []))
    if not calculation:
        reasons.append("Нет расчёта")
    if operation.get("hold"):
        reasons.append(str(operation["hold"]))
    if operation.get("unpriced_work"):
        reasons.append(
            "Рассчитаны только продольные переходы. Проверить отдельные работы · "
            + ", ".join(operation["unpriced_work"])
        )
    cutting = operation["kind"] in CUTTING
    expected = set(planned_steps(operation))
    work = {
        (i, j): item
        for i, group in enumerate(operation.get("work", []))
        for j, item in enumerate(group)
    }
    expected.update(work)
    seen = set()
    linked = set()
    for position, step, result in input_steps(calculation):
        i, j = position
        key = f"{number}/{i + 1}/{j + 1}"
        seen.add(position)
        if not cutting and step.get("method") not in CUTTING:
            if operation.get("direct_proposal"):
                refs = step.get("action_refs", [])
                if (
                    step["method"] != operation["kind"]
                    or any(ref not in evidence for ref in refs)
                    or step.get("count")
                    != step.get("zones_count", 0) * step.get("repeats", 0)
                    or not step.get("assumptions", {})
                    .get("minutes", {})
                    .get("action")
                ):
                    reasons.append(
                        f"{key} · проверить приём, выноски и повторы"
                    )
            continue
        modes.add(key)
        if reason := held(operation, step):
            mode_gaps[key] = str(reason)
            reasons.append(f"{key} · {reason}")
        identity = step.get("surface_id")
        planned = work.get(position)
        if planned and surface_mode(operation["kind"], planned) == "facing":
            mode_gaps[key] = (
                "Торцевание требует радиального хода, методика не поддерживается"
            )
            reasons.append(f"{key} · {mode_gaps[key]}")
            continue
        if planned and (
            step.get("method") != method_for(operation["kind"], planned)
            or step.get("phase") != planned.get("phase")
            or identity != planned["surface_id"]
            or step.get("drawing_ref") != planned.get("drawing_ref")
            or step.get("zones") != planned.get("zones")
            or step.get("common_basis") != planned.get("common_basis")
            or decimal(step.get("count") or 0) != (planned.get("count") or 1)
        ):
            mode_gaps[key] = (
                "Сверить метод, поверхность, выноску и повторения с маршрутом"
            )
            reasons.append(f"{key} · {mode_gaps[key]}")
            linked.add(planned["surface_id"])
            chains.setdefault(planned["surface_id"], []).append(
                (
                    key,
                    {"drawing_ref": planned.get("drawing_ref")},
                    {"metrics": []},
                )
            )
            continue
        if step.get("phase"):
            if not planned or not checked_card(step, evidence):
                reasons.append(
                    f"{key} · нет подтверждённой строки подготовки резьбы"
                )
            if step["phase"] == "tap":
                transitions = calculation["fields"]["setups"][i]["transitions"]
                problem = verify_pair(transitions[j - 1] if j else None, step)
                if problem:
                    reasons.append(f"{key} · {problem}")
            elif work.get((i, j + 1), {}).get("phase") != "tap":
                reasons.append(f"{key} · не учтено нарезание резьбы")
        if step.get("zones") and (
            not planned
            or not planned.get("common_basis")
            or operation.get("turning_phase") != "rough"
            or step.get("method") != "turning"
            or decimal(step.get("count") or 0) != 1
        ):
            reasons.append(f"{key} · общий проход не подтверждён маршрутом")
            mode_gaps[key] = "Уточнить общий проход"
            continue
        if identity not in operation.get("surface_ids", []):
            reasons.append(f"{key} · нет привязки к поверхности")
        else:
            zones = step.get("zones") or [
                {
                    "surface_id": identity,
                    "drawing_ref": step.get("drawing_ref"),
                }
            ]
            for zone in zones:
                target = zone["surface_id"]
                if target not in operation["surface_ids"]:
                    reasons.append(f"{key} · посторонняя зона {target}")
                    continue
                linked.add(target)
                item = {**step, "drawing_ref": zone["drawing_ref"]}
                if operation.get("finishing_allowance") and not step.get(
                    "internal"
                ):
                    item["finishing_allowance"] = operation[
                        "finishing_allowance"
                    ]
                chains.setdefault(target, []).append((key, item, result))
        issue = geometry_issue(
            step, evidence, calculation["fields"].get("limits", {})
        )
        if issue:
            reasons.append(f"{key} · {issue}")
            mode_gaps[key] = issue
            continue
        if step.get("issues"):
            mode_gaps[key] = " · ".join(step["issues"])
            reasons.append(f"{key} · {mode_gaps[key]}")
            continue
        if (
            metric(result, "Глубина за проход") is None
            or metric(result, "Минутная подача") is None
            or result["minutes"] is None
        ):
            mode_gaps[key] = (
                step.get("mode_gap")
                or "Уточнить режим, ход и число повторений"
            )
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


TARGET = re.compile(
    r"[⌀Ø∅]\s*(\d+(?:[.,]\d+)?)(?:[A-Za-zНнКк]{1,2}\d{1,2})?"
    r"(?:\s*\(([-+−]?\d+(?:[.,]\d+)?)(?:/([-+−]?\d+(?:[.,]\d+)?))?\))?"
)


def decimal(value):
    return float(str(value).replace(",", ".").replace("−", "-"))


def final_interval(label):
    match = TARGET.search(label)
    if not match:
        return None
    nominal = decimal(match[1])
    deviations = [decimal(value or 0) for value in (match[2], match[3])]
    return [nominal + min(deviations), nominal + max(deviations)]


def check_finishing_allowance(step, evidence, before, after, final):
    allowance = step.get("finishing_allowance")
    if not allowance:
        return ""
    label = evidence.get(step.get("drawing_ref"), {}).get("label", "")
    target = final_interval(label)
    if target and final and target[0] <= final <= target[1]:
        target = [final, final]
    return allowance_issue(
        allowance, target, before, after, common=bool(step.get("zones"))
    )


def chain_review(entries, draft, surface):
    steps = []
    issues = []
    previous = None
    removed = 0
    start = None
    evidence = draft.get("evidence", {})
    final = None
    if entries:
        _, last, result = entries[-1]
        if last and metric(result, "Припуск на сторону") is not None:
            final = decimal(last["after"])
    for key, step, result in entries:
        if not step or metric(result, "Припуск на сторону") is None:
            issues.append(f"{key} · нет припуска")
            continue
        before = decimal(step["before"])
        after = decimal(step["after"])
        issue = check_finishing_allowance(step, evidence, before, after, final)
        if issue:
            issues.append(f"{key} · {step['drawing_ref']} · {issue}")
        if start is None:
            start = before
        if previous is not None and not math.isclose(previous, before):
            issues.append(f"{key} · разрыв цепочки размеров")
        previous = after
        removed += abs(after - before)
        steps.append(
            {
                "key": key,
                "before": before,
                "after": after,
                "side_mm": metric(result, "Припуск на сторону"),
                "diameter_mm": None
                if step["method"] == "milling"
                else abs(after - before),
                "basis": result["reference"],
                "drawing_ref": step.get("drawing_ref"),
                "method": step["method"],
                **(
                    {
                        "zones": step["zones"],
                        "common_basis": step["common_basis"],
                    }
                    if step.get("zones")
                    else {}
                ),
            }
        )
    if not entries:
        issues.append("Не назначена обработка или основание исключения")
    labels = {
        ref: evidence[ref]["label"]
        for ref in surface.get("dimension_refs", [])
        if ref in evidence
    }
    limit = None
    if steps:
        if not math.isclose(abs(previous - start), removed):
            issues.append("Суммарный съём не совпадает с изменением размера")
        stock = draft.get("stock", {})
        if (
            steps[0]["method"] == "turning"
            and stock.get("form") == "round"
            and stock.get("diameter") != start
        ):
            diameter = stock.get("diameter")
            if diameter:
                delta = diameter - start
                issues.append(
                    f"Начальный диаметр не связан с прокатом · Ø{diameter:g} → "
                    f"Ø{start:g} мм, разница {delta:g} мм по диаметру. "
                    "Проверить предшествующий переход и исходную выноску"
                )
            else:
                issues.append("Не задан исходный диаметр проката")
        if labels and steps[-1]["method"] not in {
            "threading",
            "splines",
            "milling",
        }:
            ref = steps[-1]["drawing_ref"]
            label = labels.get(ref) or next(iter(labels.values()))
            limit = final_interval(label)
            if not limit:
                issues.append("Нужна привязка конечного диаметра")
            elif not limit[0] <= previous <= limit[1]:
                issues.append("Конечный размер вне поля допуска выноски")
        for step in steps:
            issue = geometry_issue(step, evidence, {})
            if issue:
                issues.append(issue)
    return {
        "steps": steps,
        "labels": labels,
        "target_mm": limit,
        "change_mm": removed if len(steps) == len(entries) and steps else None,
        "issues": list(dict.fromkeys(issues)),
    }


def grouped_chains(identity, entries):
    groups = {}
    for key, step, result in entries:
        ref = step.get("drawing_ref")
        groups.setdefault(ref or identity, []).append((key, step, result))
    return list(groups.values()) or [[]]


def check_chains(identity, entries, draft, surface):
    return [
        chain_review(group, draft, surface)
        for group in grouped_chains(identity, entries)
    ]


def independent_rough_cut(entries, draft):
    """Keep only an independently valid rough cut preceding planned finishing."""
    if len(entries) < 2:
        return False
    _, first, result = entries[0]
    stock = draft.get("stock", {})
    ref = first.get("drawing_ref")
    if (
        not ref
        or first.get("turning_phase") != "rough"
        or first.get("method") != "turning"
        or first.get("internal")
        or first.get("issues")
        or stock.get("form") != "round"
        or not stock.get("diameter")
        or stock.get("within_limits") is False
        or metric(result, "Припуск на сторону") is None
    ):
        return False
    following = entries[1][1]
    if (
        following.get("drawing_ref") != ref
        or following.get("method") != "turning"
        or following.get("turning_phase") != "finish"
        or following.get("internal")
    ):
        return False
    label = draft.get("evidence", {}).get(ref, {}).get("label", "")
    target = final_interval(label)
    before = decimal(first["before"])
    after = decimal(first["after"])
    return bool(
        target
        and before == stock["diameter"]
        and before > after > target[1]
        and not check_finishing_allowance(
            first, draft["evidence"], before, after, None
        )
    )


def route_coverage(draft):
    dependency_holds(
        [op for op in draft["operations"] if op["kind"] in CUTTING]
    )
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
        reasons = inspect_operation(
            operation, chains, modes, mode_gaps, draft.get("evidence", {})
        )
        if reasons:
            time_gaps[number] = reasons
    surface_gaps = {}
    details = {}
    surfaces = {row["id"]: row for row in draft.get("surfaces", [])}
    for identity, entries in chains.items():
        surface = surfaces.get(identity, {})
        reviews = check_chains(identity, entries, draft, surface)
        details[identity] = reviews
        reason = " · ".join(
            issue for review in reviews for issue in review["issues"]
        )
        if reason:
            surface_gaps[identity] = reason
            groups = grouped_chains(identity, entries)
            for group, review in zip(groups, reviews, strict=True):
                if not review["issues"]:
                    continue
                affected = (
                    group[1:] if independent_rough_cut(group, draft) else group
                )
                message = " · ".join(review["issues"])
                for key, _, _ in affected:
                    number = key.split("/")[0]
                    time_gaps.setdefault(number, []).append(
                        f"{identity} · {message}"
                    )
    return {
        "chains": details,
        "allowances": counter(set(chains), surface_gaps),
        "modes": counter(modes, mode_gaps),
        "times": counter(numbers, time_gaps),
    }
