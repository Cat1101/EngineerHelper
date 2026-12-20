"""Drawing-bound corrections for the parameter review tool."""

from copy import deepcopy

from .axial_lengths import axial_length, length_candidates
from .plant_resources import check_text
from .route_plan import positive
from .thread_preparation import method_for, surface_mode, verify_pair
from .time_assumptions import validate_assumption
from .time_coverage import CUTTING, geometry_issue

PURPOSE = {
    "length": "Рабочий ход по размерным линиям",
    "method": "Метод по плану и типу поверхности",
    "diameter": "Диаметр для выбора оборотов",
    "teeth": "Число зубьев выбранной фрезы",
    "mode_reference": "Основание режима и рабочего хода",
    "cut": "Тип продольного реза",
    "before": "Размер до обработки",
    "after": "Размер после обработки",
}


def geometry_target(operation, position, step, stock, evidence):
    if step["method"] not in CUTTING or step.get("surface_mode") == "facing":
        return {}, {}
    i, j = position
    work = operation.get("work", [])
    planned = work[i][j] if i < len(work) and j < len(work[i]) else {}
    ref = step.get("drawing_ref")
    if not ref or ref not in evidence or planned.get("drawing_ref") != ref:
        return {}, {}
    mode = surface_mode(operation["kind"], planned)
    if (
        not planned.get("label")
        or mode == "facing"
        or planned.get("surface_id") != step.get("surface_id")
    ):
        return {}, {}
    expected = method_for(operation["kind"], planned)
    context = {
        "expected_method": expected,
        "surface": planned.get("label"),
        "phase": planned.get("phase"),
        "issues": step.get("issues", []),
        "drawing_ref": ref,
        "label": evidence[ref].get("label"),
        "box": evidence[ref].get("box"),
        "count": planned.get("count") or 1,
    }
    missing = {}
    if not step.get("length") and not step.get("length_source"):
        candidates = length_candidates(evidence, stock)
        if candidates:
            context["dimensions"] = candidates
            context["profiles"] = evidence[ref].get("profile_candidates", [])
            missing["length"] = "мм"
    if step["method"] != expected or any(
        issue.startswith("Метод не соответствует")
        for issue in context["issues"]
    ):
        missing["method"] = expected
    if not step.get("mode_reference"):
        missing["mode_reference"] = "основание"
    if (
        expected == "turning"
        and not step.get("cut")
        and not step.get("internal")
    ):
        context["cuts"] = [
            "continuous",
            "light_interrupt",
            "skin",
            "precision",
        ]
        missing["cut"] = "тип"
    if expected == "milling" and not step.get("teeth"):
        missing["teeth"] = "шт."
    if not step.get("phase") and not step.get("thread_stage"):
        for name in ("before", "after", "diameter"):
            if step.get(name) is None:
                missing[name] = "мм"
    for name in step.get("blocked_by_source", []):
        missing.pop(name, None)
    if step.get("mode_table") or step.get("mode_candidate"):
        for name in ("before", "after", "diameter", "teeth", "cut", "method"):
            missing.pop(name, None)
    return missing, context


def apply_geometry(row, changes, context, fields):
    """Validate a whole patch before exposing any changed field."""
    from .route_estimates import validate_geometry, verify_profile

    trial = deepcopy(row)
    cleared = []
    for name, proposal in changes.items():
        if name == "length":
            if not isinstance(proposal, dict):
                raise ValueError("Нужны length_refs и length_basis")
            source = axial_length(proposal, context["dimensions"])
            if not source or source["mm"] <= 0 or source["review_required"]:
                raise ValueError(
                    "Линии не задают проверенный положительный ход"
                )
            if context["profiles"] and not row.get("zones"):
                problems = []
                verify_profile(
                    {"length_source": source}, context["profiles"], problems
                )
                if problems:
                    raise ValueError(problems[0])
            trial.update(length=source["mm"], length_source=source)
            cleared.extend(
                ["Не задана осевая длина", "Размерные границы не совпали"]
            )
        elif name == "method":
            expected = context["expected_method"]
            if proposal != expected:
                raise ValueError(f"Допустимый метод · {expected}")
            if row["method"] != expected:
                if any(
                    row.get(k)
                    for k in (
                        "feed",
                        "speed",
                        "mode_table",
                        "mode_candidate",
                        "resource_locked",
                    )
                ):
                    raise ValueError(
                        "Нужна повторная проверка станка и инструмента"
                    )
                if (
                    expected != "drilling"
                    or row.get("resource", {}).get("tool_id")
                    or not fields.get("limits", {}).get("steel_drill_mm")
                ):
                    raise ValueError(
                        "Не подтверждена возможность обработки отверстия"
                    )
                trial.update(
                    method=expected,
                    internal=True,
                    surface_mode=expected,
                    diameter_limit=fields["limits"]["steel_drill_mm"],
                )
                trial.pop("turning_phase", None)
                trial.pop("cut", None)
                trial.pop("resource", None)
            cleared.append("Метод не соответствует")
        elif name == "mode_reference":
            trial[name] = check_text(proposal, 600)
            if not trial[name]:
                raise ValueError("Требуется основание режима")
        elif name == "cut":
            if proposal not in context["cuts"] or (
                proposal == "precision" and row.get("turning_phase") == "rough"
            ):
                raise ValueError("Несовместимый тип реза")
            trial[name] = proposal
        else:
            unit = "шт." if name == "teeth" else "мм"
            value = validate_assumption(name, proposal, unit)
            if name == "teeth" and not float(value).is_integer():
                raise ValueError("Число зубьев должно быть целым")
            trial[name] = value
            trial.setdefault("assumptions", {})[name] = proposal
            cleared.extend(
                [
                    "Не задано число зубьев",
                    "Диаметр сверла",
                    "Нужен диаметр расточенного",
                    "Размеры не дают положительного",
                ]
            )
    trial["issues"] = [
        s for s in row.get("issues", []) if not s.startswith(tuple(cleared))
    ]
    if changes.keys() - {"length", "mode_reference"}:
        if trial.get("count") != context["count"]:
            raise ValueError("Повторы не подтверждены планом")
        ref = context["drawing_ref"]
        request = {**context, "labels": {ref: context["label"]}}
        issues = validate_geometry(trial, request)
        if issues:
            raise ValueError(" · ".join(issues))
        for key in (
            "before",
            "after",
            "diameter",
            "feed",
            "count",
            "speed",
            "passes",
        ):
            if row.get(key) is not None and row[key] != trial.get(key):
                raise ValueError(f"{key} уже подтверждён")
        if trial["method"] == "turning" and positive(
            trial.get("diameter")
        ) != positive(trial.get("before")):
            raise ValueError("Диаметр точения должен совпадать с исходным")
    problem = geometry_issue(trial, {}, fields.get("limits", {}))
    if problem:
        raise ValueError(problem)
    row.clear()
    row.update(trial)


def verify_repairs(operation, fields, stock):
    from .route_estimates import turning_feedback

    if operation["kind"] == "turning":
        trial = deepcopy(fields)
        turning_feedback(
            {"kind": "turning", "axial_dimensions": {}}, trial, stock
        )
        for old, new in zip(fields["setups"], trial["setups"], strict=True):
            for left, right in zip(
                old["transitions"], new["transitions"], strict=True
            ):
                extra = set(right.get("issues", [])) - set(
                    left.get("issues", [])
                )
                if extra:
                    raise ValueError(min(extra))
    for setup in fields["setups"]:
        transitions = setup["transitions"]
        for index, step in enumerate(transitions):
            if step.get("phase") == "tap":
                pilot = transitions[index - 1] if index else None
                problem = verify_pair(pilot, step)
                if problem and problem not in step.get("issues", []):
                    raise ValueError(problem)
                if not problem:
                    for part in (pilot, step):
                        part["issues"] = [
                            issue
                            for issue in part.get("issues", [])
                            if not issue.startswith(
                                (
                                    "Нужны глубины сверления",
                                    "Перепроверить глубину сверления",
                                )
                            )
                        ]
