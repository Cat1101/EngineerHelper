"""Bounded review of unfilled inputs after evidence and diameter reconciliation."""

import json
import re
from copy import deepcopy
from dataclasses import dataclass, field
from time import perf_counter

from . import geometry_review
from .machining_time import calculate_operation
from .plant_resources import MODEL_ERRORS
from .route_knowledge import missing_targets
from .stroke_edges import adjacent_edges, verify_exit
from .time_assumptions import (
    MODE,
    TRAVEL,
    apply_mode_estimate,
    estimate_units,
    mode_blocker,
    select_assumption,
)
from .time_coverage import CUTTING, input_steps, route_coverage
from .time_holds import held
from .turning_schedule import OPTIONS

PURPOSE = {
    **geometry_review.PURPOSE,
    "approach": "Подвод на рабочей подаче вне длины зоны",
    "overrun": "Выход за конец зоны на рабочей подаче",
    "passes": "Число проходов для снятия припуска",
    "speed": "Скорость для выбора ступени оборотов",
    "feed": "Подача для минутного перемещения",
    "minutes": "Труд на одно действие",
    "cycle": "Занятость печи на одну загрузку",
    "load": "Вместимость загрузки",
    "service_rest_percent": "Обслуживание и отдых от То + Тв без добавок",
}


@dataclass
class FillBudget:
    max_calls: int = 12
    max_seconds: float = 240
    max_tokens: int = 100000
    max_rubles: float = 4
    started: float = field(default_factory=perf_counter)
    calls: int = 0
    tokens: int = 0
    rubles: float = 0
    unknown: bool = False

    def exhausted(self):
        return (
            self.unknown
            or self.calls >= self.max_calls
            or self.tokens >= self.max_tokens
            or self.rubles >= self.max_rubles
            or perf_counter() - self.started >= self.max_seconds
        )

    def account(self, usage):
        if not isinstance(usage, dict) or any(
            usage.get(key) is None for key in ("cost_rub", "total_tokens")
        ):
            self.unknown = True
            return
        self.tokens += usage["total_tokens"]
        self.rubles += usage["cost_rub"]


def step_gaps(step, fields, stock):
    units = estimate_units(step)
    for key in step.get("blocked_by_source", []):
        units.pop(key, None)
    if step["method"] in CUTTING:
        if step.get("issues") or not step.get("length"):
            return {}
        if mode_blocker(step, fields, stock):
            if not step.get("speed") or not step.get("feed"):
                return {}
            units = {key: units[key] for key in TRAVEL if key in units}
    return {key: unit for key, unit in units.items() if step.get(key) is None}


def supplement_allowed(operation):
    fields = operation["calculation"]["fields"]
    if "service_rest_percent" in fields.get("blocked_by_source", []):
        return False
    if "service_rest_percent" not in missing_targets(fields):
        return False
    if fields.get("time_basis", {}).get("handling"):
        return False
    retrieval = operation.get("retrieval", {})
    results = [
        retrieval.get("initial_tables", []),
        *retrieval.get("events", []),
    ]
    for group in results:
        for record in group:
            if record["call"].get("parameter") != "service_rest_percent":
                continue
            if record["call"].get("tool") == "search_handbook":
                continue
            result = record["result"]
            if (
                result.get("matches")
                or result.get("unknown")
                or result.get("error")
            ):
                return False
    return True


def step_context(step, evidence):
    keys = (
        "method",
        "surface_id",
        "drawing_ref",
        "zones",
        "before",
        "after",
        "length",
        "diameter",
        "speed",
        "feed",
        "passes",
        "count",
        "cut",
        "turning_phase",
        "approach",
        "overrun",
        "internal",
        "rejected_inputs",
        "load",
        "cycle",
    )
    context = {key: step[key] for key in keys if step.get(key) is not None}
    if source := step.get("length_source"):
        context["length_refs"] = source["refs"]
        context["length_mm"] = source["mm"]
    context["labels"] = {
        zone["drawing_ref"]: evidence[zone["drawing_ref"]]["label"]
        for zone in step.get("zones") or [step]
        if zone.get("drawing_ref") in evidence
    }
    context["tool"] = step.get("resource", {}).get("basis")
    if mode := step.get("mode_table"):
        context["insert"] = mode.get("insert")
        context["source"] = mode.get("reference")
    return context


def gap_groups(operation, stock, evidence):
    calculation = operation.get("calculation", {})
    fields = calculation.get("fields", {})
    if not fields.get("scenario") or operation.get("approval"):
        return
    locked = set(operation.get("engineer_inputs", []))
    group = {}
    for (i, j), step, _ in input_steps(calculation):
        if held(operation, step):
            continue
        scope = f"step.{i + 1}.{j + 1}"
        missing = {
            key: unit
            for key, unit in step_gaps(step, fields, stock).items()
            if f"{scope}.{key}" not in locked
        }
        geometry, context = geometry_review.geometry_target(
            operation, (i, j), step, stock, evidence
        )
        if geometry and not any(key.startswith(scope + ".") for key in locked):
            missing.update(geometry)
        if not missing:
            continue
        group[scope] = {
            "missing": missing,
            "context": step_context(step, evidence),
            **({"geometry": context} if geometry else {}),
            "setup": operation["setups"][i]["name"],
        }
        edges = adjacent_edges(fields["setups"][i]["transitions"], step)
        if edges:
            group[scope]["neighbors"] = edges
        if len(group) == 6 and (i, j) != (
            len(fields["setups"]) - 1,
            len(fields["setups"][-1]["transitions"]) - 1,
        ):
            yield group
            group = {}
    if (
        not operation.get("hold")
        and "operation.service_rest_percent" not in locked
        and (group or calculation["summary"][0]["value"] is not None)
        and supplement_allowed(operation)
    ):
        group["operation"] = {"missing": {"service_rest_percent": "%"}}
    if group:
        yield group


def fill_task(operation, stock, targets):
    fields = operation["calculation"]["fields"]
    names = {key for row in targets.values() for key in row["missing"]}
    return {
        "stage": "fill_missing_parameters",
        "number": operation["number"],
        "action": operation.get("action"),
        "kind": operation["kind"],
        "conditions": re.split(
            r"length_refs|\b\d{3,}\s*[–—-]\s*\d{3,}\b|пиксел",
            fields.get("conditions", ""),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0],
        "stock": {
            key: stock[key]
            for key in ("form", "material", "diameter", "length", "mass_kg")
            if stock.get(key)
        },
        "machine": fields.get("machine_table", {}).get("model"),
        "limits": fields.get("limits", {}),
        "covered": fields.get("time_basis", {}).get("references", []),
        "handbook": operation.get("reference_context", {}),
        "readings": list(
            operation.get("retrieval", {}).get("readings", {}).values()
        ),
        "targets": targets,
        "purpose": {name: PURPOSE[name] for name in sorted(names)},
    }


def apply_values(fields, scope, values, target, stock):
    units = target["missing"]
    errors = {}
    if scope == "operation":
        row = fields
    else:
        _, setup, step = scope.split(".")
        row = fields["setups"][int(setup) - 1]["transitions"][int(step) - 1]
    geometry = {
        key: value
        for key, value in values.items()
        if key in geometry_review.PURPOSE
        and key in units
        and value is not None
    }
    if geometry:
        try:
            geometry_review.apply_geometry(
                row, geometry, target["geometry"], fields
            )
        except (ValueError, TypeError, KeyError) as error:
            errors["geometry"] = str(error)
    mode = {}
    for name, proposal in values.items():
        if proposal is None:
            continue
        if name not in units:
            errors[name] = "Поле не запрошено"
            continue
        if name in geometry:
            continue
        if name in MODE:
            mode[name] = proposal
            continue
        try:
            if name == "overrun":
                verify_exit(proposal, target.get("neighbors"))
            if name == "service_rest_percent":
                if (
                    not isinstance(proposal, dict)
                    or proposal.get("base") != "operating_net"
                ):
                    raise ValueError("Требуется база То + Тв без добавок")
                proposal = {
                    key: value
                    for key, value in proposal.items()
                    if key != "base"
                }
            select_assumption(row, name, proposal, units[name])
            if name == "service_rest_percent":
                fields["piece_reference"] = (
                    "Оценка процента от То + Тв без добавок"
                )
        except (ValueError, TypeError) as error:
            errors[name] = str(error)
    if mode:
        try:
            apply_mode_estimate(row, fields, stock, mode)
        except (ValueError, TypeError) as error:
            errors["mode"] = str(error)
    return errors


def inspect_settings(fields, targets, requested):
    results = {}
    if not isinstance(requested, list):
        return results
    for scope in requested[:6]:
        if (
            not isinstance(scope, str)
            or scope not in targets
            or scope == "operation"
        ):
            continue
        _, setup, step = scope.split(".")
        row = fields["setups"][int(setup) - 1]["transitions"][int(step) - 1]
        mode = row.get("mode_table", {})
        results[scope] = {
            "rpm_steps": row.get("rpm_steps", []),
            "rpm_min": row.get("rpm_min"),
            "rpm_limit": row.get("rpm_limit"),
            "stroke_mm": row.get("stroke_mm"),
            "feed_limit": row.get("feed_limit"),
            "tool": row.get("resource", {}).get("basis"),
            "schedule": mode.get("passes", []),
        }
        if row["method"] == "turning":
            results[scope]["feed_steps"] = fields.get("limits", {}).get(
                "longitudinal_feeds", []
            )
            if mode.get("insert") and row.get("cut") in OPTIONS:
                results[scope]["depth_range"] = mode.get("depth_range")
    return results


def apply_answer(operation, targets, reply, stock):
    values = reply.get("values") if isinstance(reply, dict) else None
    if not isinstance(values, dict) or reply.get("tool") != "check_parameters":
        return {}, {"reply": "Нет объекта values"}
    fields = deepcopy(operation["calculation"]["fields"])
    rejected = {}
    addressed = {}
    for scope, changes in values.items():
        parent, _, name = scope.rpartition(".")
        if parent in targets and name in targets[parent]["missing"]:
            if parent in values:
                return {}, {"reply": "Дублирование адреса параметра"}
            addressed.setdefault(parent, {})[name] = changes
        else:
            addressed[scope] = changes
    for scope, changes in addressed.items():
        if scope not in targets or not isinstance(changes, dict):
            rejected[scope] = "Адрес не запрошен или нет объекта"
            continue
        if set(changes) == {"missing"} and isinstance(
            changes["missing"], dict
        ):
            changes = changes["missing"]
        issues = apply_values(fields, scope, changes, targets[scope], stock)
        if issues:
            rejected[scope] = issues
    if any("geometry" in target for target in targets.values()):
        geometry_review.verify_repairs(operation, fields, stock)
    result = calculate_operation(fields)
    for (i, j), _, calculated in input_steps(result):
        scope = f"step.{i + 1}.{j + 1}"
        if scope in targets and any(
            "предел станка" in issue for issue in calculated["missing"]
        ):
            rejected[scope] = calculated["missing"]
            return {}, rejected
    return result, rejected


def remaining_targets(operation, stock, evidence, original):
    remaining = {}
    for group in gap_groups(operation, stock, evidence):
        for scope, row in group.items():
            if scope in original:
                remaining[scope] = row
    return remaining


def changed_inputs(old, new, scope):
    if scope != "operation":
        _, i, j = scope.split(".")
        old, new = [
            fields["setups"][int(i) - 1]["transitions"][int(j) - 1]
            for fields in (old, new)
        ]
    changes = {key for key in new if new.get(key) != old.get(key)}
    if (
        "issues" in changes
        and new.get("method") == old.get("method")
        and any(
            item.startswith("Метод не соответствует")
            for item in old.get("issues", [])
        )
    ):
        changes.add("method")
    return changes


def review_group(ask, operation, stock, evidence, targets, budget, usage):
    previous = None
    issues = {}
    settings = {}
    history = operation.setdefault("parameter_review", [])
    for _ in range(2):
        if not targets:
            return
        if budget.exhausted():
            operation["parameter_stop"] = (
                "После сбоя не подтверждены затраты на уточнение"
                if budget.unknown
                else "Исчерпан бюджет уточнений"
            )
            return
        task = fill_task(operation, stock, targets)
        if previous is not None:
            task["rejected"] = issues
            task["previous"] = previous
            task["settings"] = settings
        event = {"targets": targets, "accepted": []}
        history.append(event)
        budget.calls += 1
        previous_usage = usage() if usage else None
        try:
            reply = ask(task)
        except json.JSONDecodeError:
            event["stop"] = "Некорректный JSON ответа модели"
            current = usage() if usage else None
            budget.account(current if current is not previous_usage else None)
            return
        except MODEL_ERRORS:
            event["stop"] = "Ошибка запроса"
            budget.unknown = True
            return
        if usage:
            budget.account(usage())
        event["reply"] = reply
        if previous is not None and reply == previous:
            event["stop"] = "Повтор ответа"
            return
        previous = reply
        try:
            candidate, issues = apply_answer(operation, targets, reply, stock)
        except (ValueError, TypeError, KeyError) as error:
            event["stop"] = str(error)
            return
        event["rejected"] = issues
        if not candidate:
            return
        trial = {**operation, "calculation": candidate}
        remaining = remaining_targets(trial, stock, evidence, targets)
        settings = inspect_settings(
            candidate["fields"], remaining, reply.get("inspect")
        )
        event["settings"] = settings
        accepted = [
            f"{scope}.{name}"
            for scope, row in targets.items()
            for name in row["missing"]
            if name not in remaining.get(scope, {}).get("missing", {})
            and name
            in changed_inputs(
                operation["calculation"]["fields"], candidate["fields"], scope
            )
        ]
        if not accepted and (not settings or issues):
            event["stop"] = "Нет улучшения"
            return
        event["accepted"] = accepted
        operation["calculation"] = candidate
        targets = remaining


def fill_missing_parameters(
    ask, operations, stock, evidence, *, budget=None, usage=None
):
    budget = budget or FillBudget()
    pending = [
        (operation, targets)
        for operation in operations
        for targets in gap_groups(operation, stock, evidence)
    ]
    # Preserve route order within a tier. Spend the bounded budget on
    # directly actionable inputs before revisiting unresolved geometry.
    pending.sort(
        key=lambda pair: any("geometry" in row for row in pair[1].values())
    )
    for operation, targets in pending:
        review_group(ask, operation, stock, evidence, targets, budget, usage)
    if budget.calls:
        validation = route_coverage(
            {"operations": operations, "stock": stock, "evidence": evidence}
        )
        for operation in operations:
            if operation.get("parameter_review"):
                operation["parameter_gaps"] = validation["times"]["gaps"].get(
                    operation["number"], []
                )
    return budget
