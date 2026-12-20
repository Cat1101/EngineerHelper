"""Account for non-overlapping manual actions when a checked table is partial."""

import re
from copy import deepcopy
from math import fsum

from .diameter_review import EXTRA_CUTS
from .machining_time import calculate_operation
from .parameters import compare_scenarios
from .plant_resources import MODEL_ERRORS, check_text
from .route_plan import positive
from .time_coverage import CUTTING
from .turning_norms import CITATION, setup_minutes, transition_minutes

MAX_REASON = 600

LABELS = {
    "mount": "Установить и закрепить",
    "remove": "Открепить и снять",
    "change": "Сменить инструмент",
    "measure": "Измерить ступень",
    "position": "Подвести и отвести инструмент вне рабочего хода",
    "prepare": "Получить и проверить оснастку",
    "adjust": "Наладить станок",
    "finish": "Завершить наладку и сдать оснастку",
}


def element_basis(operation):
    fields = operation.get("calculation", {}).get("fields", {})
    if (
        not fields.get("scenario")
        or fields.get("time_basis")
        or not operation.get("action")
    ):
        return
    proposal = operation.get("proposal", {})
    conditions = {
        name: proposal.get(name) for name in ("tool_count", "fixture")
    }
    if operation["kind"] in CUTTING and not fields.get("machine_id"):
        return
    if operation["kind"] not in CUTTING and not operation.get(
        "direct_proposal"
    ):
        return
    references = [
        f"{item['parameter']} · {item['reason']}"
        for item in fields.get("source_inputs", {}).values()
    ]
    for norm in fields.get("norms", []):
        references.append(
            f"Таблица {norm['table']} · {norm['value']} {norm['unit']}"
        )
    fields["time_basis"] = {
        "method": "Поэлементная оценка недостающих действий",
        "document": "Допущения Qwen, требуется проверка технолога",
        "url": "",
        "references": references,
        "conditions": conditions,
        "elements": operation["kind"],
    }


def element_request(fields, steps):
    basis = fields["time_basis"]
    method = basis["elements"]
    setups = fields["setups"]
    required = {}

    def request(name, count, scope, label=None):
        required[name] = {
            "name": label or LABELS[name],
            "count": count,
            "scope": scope,
        }

    if fields.get("auxiliary") is None:
        if method not in CUTTING:
            request(
                "mount",
                len(setups),
                "piece",
                "Принять и расположить деталь на рабочем месте",
            )
            request(
                "remove",
                len(setups),
                "piece",
                "Передать деталь после выполнения работы",
            )
        else:
            tools = positive(basis["conditions"]["tool_count"])
            if (
                tools
                and tools.is_integer()
                and all(positive(step.get("passes")) for step in steps)
            ):
                request("mount", len(setups), "piece")
                request("remove", len(setups), "piece")
                if tools > 1:
                    request("change", int(tools) - 1, "piece")
                count = sum(
                    int(positive(step.get("count")) or 1) for step in steps
                )
                request(
                    "measure",
                    count,
                    "piece",
                    "Проверить размер после обработки зоны",
                )
                moves = sum(
                    int(positive(step["passes"]))
                    * int(positive(step.get("count")) or 1)
                    for step in steps
                )
                request("position", moves, "piece")
    if all(
        setup.get(name) is None
        for setup in setups
        for name in ("setup_total", "finish")
    ):
        if all(setup.get("prepare") is None for setup in setups):
            request(
                "prepare",
                1,
                "batch",
                "Получить задание и подготовить рабочее место",
            )
            request(
                "adjust",
                1,
                "batch",
                "Настроить оборудование или оснастку для партии",
            )
        elif len(setups) != 1:
            return required
        request(
            "finish", 1, "batch", "Завершить работу с партией и сдать оснастку"
        )
    return required


def action_request(fields):
    required = requested_actions(fields)
    blocked = fields.get("blocked_by_source", [])
    targets = {"piece": "auxiliary", "batch": "setup_total"}
    return {
        key: spec
        for key, spec in required.items()
        if targets[spec["scope"]] not in blocked
    }


def requested_actions(fields):
    basis = fields.get("time_basis")
    if not basis or not fields["setups"]:
        return {}
    setups = fields["setups"]
    if len(setups) > 1 and basis.get("handling"):
        return {}
    steps = [step for setup in setups for step in setup["transitions"]]
    if basis.get("elements") and not any(
        step.get("parallel") for step in steps
    ):
        return element_request(fields, steps)
    if any(step.get("parallel") for step in steps):
        return {}
    actions = {}
    if fields.get("auxiliary") is None and all(
        step.get("cut") and positive(step.get("passes")) for step in steps
    ):
        if not basis.get("handling"):
            actions.update(mount=len(setups), remove=len(setups))
        unknown = [step for step in steps if not transition_minutes(step)]
        if unknown:
            tools = positive(basis["conditions"].get("tool_count"))
            if basis.get("batch_setups"):
                tools = 1.0
            if (
                not tools
                or not tools.is_integer()
                or (tools > 1 and len(unknown) != len(steps))
            ):
                return batch_only(fields)
            if tools > 1 and len(unknown) == len(steps):
                actions["change"] = int(tools) - 1
            actions["measure"] = len(unknown)
            actions["position"] = sum(
                int(positive(step.get("passes")) or 0)
                * int(positive(step.get("count")) or 0)
                for step in unknown
            )
            if not actions["position"] or any(
                not positive(step.get("passes")) for step in steps
            ):
                return batch_only(fields)
    return batch_only(fields, actions)


def batch_only(fields, actions=None):
    """Add independent setup requests even when piece actions are unknown."""
    actions = dict(actions or {})
    basis = fields["time_basis"]
    setups = fields["setups"]
    if (
        not basis.get("batch_setups")
        and all(
            setup.get(key) is None
            for setup in setups
            for key in ("setup_total", "prepare", "finish")
        )
        and (len(setups) == 1 or not shared_package(fields))
    ):
        actions.update(prepare=1, adjust=1, finish=1)
    required = {
        key: {
            "name": LABELS[key],
            "count": count,
            "scope": "batch"
            if key in {"prepare", "adjust", "finish"}
            else "piece",
        }
        for key, count in actions.items()
    }
    if basis.get("batch_setups"):
        for index, setup in enumerate(setups, 1):
            if any(
                setup.get(name) is not None
                for name in ("setup_total", "prepare", "finish")
            ):
                continue
            for key in ("prepare", "adjust", "finish"):
                required[f"{key}_{index}"] = {
                    "name": f"Установ {index} · {LABELS[key]}",
                    "scope": "batch",
                    "setup_index": index,
                    "count": 1,
                }
    return required


def shared_package(fields):
    profile = fields.get("machine_table", {})
    return setup_minutes(
        profile.get("limits", {}).get("swing_mm"),
        fields["time_basis"]["conditions"],
    )


def shared_setup(fields, decision):
    if not isinstance(decision, dict) or decision.get("shared") is not True:
        return False
    reason = check_text(decision.get("reason"), 1200)
    if not reason or not all(
        not setup.get("setup_id")
        and all(
            setup.get(key) is None
            for key in ("prepare", "finish", "setup_total")
        )
        for setup in fields["setups"]
    ):
        return False
    package = shared_package(fields)
    for setup in fields["setups"]:
        setup["setup_id"] = "shared"
        if package:
            setup["setup_total"] = package[0]
            setup["setup_reference"] = CITATION + " · " + package[1]
    fields["time_basis"]["shared_setup"] = reason
    fields["time_basis"]["references"].append(
        "Допущение общей наладки · " + reason
    )
    if package:
        fields["time_basis"]["references"].append(
            f"{package[1]} · {package[0]} мин один раз на партию"
        )
    return True


def read_action(key, expected, raw):
    if not isinstance(raw, dict):
        return None
    seconds = positive(raw.get("seconds"))
    reason = check_text(raw.get("reason"), MAX_REASON)
    verify = check_text(raw.get("verify"), 250)
    alternative = check_text(raw.get("alternative"), 250)
    if not seconds or not reason or not verify or not alternative:
        return None
    if (
        raw.get("scope") != expected["scope"]
        or raw.get("count") != expected["count"]
        or isinstance(raw.get("count"), bool)
        or raw.get("unit", "с") != "с"
        or raw.get("overlaps") is True
        or raw.get("includes_additions") is True
    ):
        return None
    return {
        **expected,
        "action": key,
        "seconds": seconds,
        "minutes": seconds * expected["count"] / 60,
        "reason": reason,
        "verify": verify,
        "alternative": alternative,
        "status": "estimate",
        "origin": "model",
    }


def screen_actions(request, proposal):
    """Keep feedback about rejected actions outside the numerical inputs."""
    issues = []
    checked = dict(proposal) if isinstance(proposal, dict) else {}
    if request.get("batch_setups"):
        unexpected = set(checked).difference(
            request["actions"], {"alternatives"}
        )
        if unexpected:
            issues.append(
                "Не запрошены при раздельной наладке · "
                + ", ".join(sorted(unexpected))
            )
            return {}, issues
    for key, spec in request["actions"].items():
        raw = checked.get(key)
        name = spec["name"]
        if not isinstance(raw, dict):
            issues.append(f"{name} · нет предложения")
            continue
        reason = check_text(raw.get("reason"), MAX_REASON)
        errors = []
        if not read_action(key, spec, raw):
            if not check_text(raw.get("alternative"), 250):
                errors.append("нет альтернативы")
            if not check_text(raw.get("verify"), 250):
                errors.append("нет способа проверки")
            if (
                isinstance(raw.get("reason"), str)
                and len(raw["reason"].strip()) > MAX_REASON
            ):
                errors.append(
                    f"сократите обоснование до {MAX_REASON} символов"
                )
            elif not reason:
                errors.append("нет обоснования")
            if not errors:
                errors.append(
                    "проверить секунды, число повторов и область действия"
                )
        if request.get("contacts"):
            for label, pattern in EXTRA_CUTS.items():
                if re.search(pattern, reason, re.IGNORECASE):
                    errors.append(f"проверить работу вне операции · {label}")
        if key == "measure" and re.search(
            r"без остановки (?:станка|шпинделя)|на вращающейся детали",
            reason,
            re.IGNORECASE,
        ):
            errors.append("метод измерения требует проверки безопасности")
        if errors:
            issues.append(" · ".join([name, *errors]))
            checked.pop(key, None)
    if not request.get("batch_setups") and (
        len(request.get("setups", [])) > 1 or request.get("contacts")
    ):
        decision = checked.get("setup_plan")
        if (
            not isinstance(decision, dict)
            or not isinstance(decision.get("shared"), bool)
            or not check_text(decision.get("reason"), 1200)
        ):
            checked.pop("setup_plan", None)
            issues.append("Не обоснована схема наладки")
        elif not decision["shared"]:
            issues.append("Модель не подтвердила общую наладку")
        elif decision.get("strategy") == "per_setup":
            checked.pop("setup_plan")
            issues.append("Нельзя объединять раздельные наладки")
        elif request.get("contacts"):
            reason = decision["reason"]
            if re.search(
                r"(?:диапазон\w*|рассчитан\w*)[^.]{0,40}\d+\s*(?:мм|[-–—])",
                reason,
                re.IGNORECASE,
            ):
                checked.pop("setup_plan")
                issues.append(
                    "Общая наладка · подтвердить заявленный диапазон оснастки по паспорту"
                )
    return checked, issues


def repair_request(request, checked, issues):
    """Ask only for rejected entries, keeping approved actions read-only."""
    missing = {
        key: spec
        for key, spec in request["actions"].items()
        if not isinstance(checked.get(key), dict)
    }
    setup_needed = (
        len(request["setups"]) > 1
        and not request.get("batch_setups")
        and "setup_plan" not in checked
    )
    if not missing and not setup_needed:
        return None
    plan = checked.get("setup_plan")
    if isinstance(plan, dict) and plan.get("shared") is False:
        return None
    task = {
        key: request[key]
        for key in (
            "operation",
            "equipment",
            "fixture",
            "contacts",
            "grip_diameter_mm",
            "setups",
            "covered",
            "batch_setups",
            "batch_size",
        )
        if key in request
    }
    task.update(
        actions=missing,
        rejected=issues,
        setup_needed=setup_needed,
        fixed_actions=[
            spec["name"]
            for key, spec in request["actions"].items()
            if key not in missing and key in checked
        ],
    )
    return task


def review_actions(ask, operations, requests, reply):
    """Allow one bounded round for otherwise calculable operations."""
    pending = {}
    screened = {}
    for operation in operations:
        number = operation["number"]
        if number not in requests:
            continue
        request = requests[number]
        raw = reply.get(number)
        operation["action_proposal"] = raw
        checked, issues = screen_actions(request, raw)
        operation["action_issues"] = issues
        screened[number] = checked
        if (
            not issues
            or not isinstance(raw, dict)
            or operation.get("approval")
            or operation.get("engineer_inputs")
        ):
            continue
        correction = repair_request(request, checked, issues)
        if not correction:
            continue
        if operation.get("hold") or operation.get("unpriced_work"):
            correction["actions"] = {
                key: item
                for key, item in correction["actions"].items()
                if item["scope"] == "batch"
            }
            if not correction["actions"] and not correction["setup_needed"]:
                continue
        pending[number] = correction
    if not pending:
        return screened
    try:
        answer = ask(
            {"stage": "actions", "repair": True, "operations": pending}
        )
    except MODEL_ERRORS:
        return screened
    if not isinstance(answer, dict):
        return screened
    for operation in operations:
        number = operation["number"]
        if number not in pending:
            continue
        task = pending[number]
        replacement = answer.get(number)
        history = {
            "issues": operation["action_issues"],
            "proposal": replacement,
            "accepted": [],
        }
        operation["action_review"] = history
        allowed = set(task["actions"])
        if task["setup_needed"]:
            allowed.add("setup_plan")
        if (
            not isinstance(replacement, dict)
            or not set(replacement) <= allowed
        ):
            continue
        merged = {**screened[number], **replacement}
        merged.pop("alternatives", None)
        checked, issues = screen_actions(requests[number], merged)
        history["accepted"] = sorted(set(replacement).intersection(checked))
        screened[number] = checked
        operation["action_issues"] = issues
    return screened


def actions_for(fields, proposal):
    if not isinstance(proposal, dict):
        return
    required = action_request(fields)
    shared = len(fields["setups"]) > 1 and not fields.get(
        "time_basis", {}
    ).get("batch_setups")
    if shared:
        proposal = dict(proposal)
        decision = proposal.pop("setup_plan", None)
    if not required or not set(proposal).issubset(required):
        return
    if shared and not shared_setup(fields, decision):
        return
    records = []
    for key, spec in required.items():
        item = read_action(key, spec, proposal.get(key))
        if item:
            records.append(item)
    if not records:
        return
    fields["actions"] = records
    for scope in ("piece", "batch"):
        needed = {
            key for key, spec in required.items() if spec["scope"] == scope
        }
        selected = {
            row["action"]: row["minutes"]
            for row in records
            if row["scope"] == scope
        }
        if scope == "batch" and fields["time_basis"].get("batch_setups"):
            for index, setup in enumerate(fields["setups"], 1):
                names = [
                    f"{name}_{index}"
                    for name in ("prepare", "adjust", "finish")
                ]
                if all(name in selected for name in names):
                    prepare, adjust, finish = (selected[key] for key in names)
                    setup["prepare"] = prepare + adjust
                    setup["finish"] = finish
                    setup["setup_reference"] = (
                        f"Установ {index} · оценка трёх действий на партию, проверить хронометражем"
                    )
            continue
        if not needed or set(selected) != needed:
            continue
        if scope == "batch":
            for setup in fields["setups"]:
                if setup.get("prepare") is None:
                    setup["prepare"] = selected["prepare"] + selected["adjust"]
                setup["finish"] = selected["finish"]
                setup["setup_reference"] = (
                    setup.get("setup_reference", "")
                    + " "
                    + "Оценка действий на одну наладку партии, проверить хронометражем"
                ).strip()[:600]
        else:
            basis = fields["time_basis"]
            base = [basis["handling"]["net"]] if basis.get("handling") else []
            if not basis.get("elements"):
                for setup in fields["setups"]:
                    for step in setup["transitions"]:
                        if transition := transition_minutes(step):
                            base.append(transition[0])
            fields["auxiliary"] = fsum([*base, *selected.values()])
            fields["piece_reference"] += (
                " · Оценка недостающих действий, проверить хронометражем"
            )


def action_scenarios(fields, proposal):
    """Compare complete alternatives supplied together for the same operation."""
    if not isinstance(proposal, dict):
        return {}
    main = dict(proposal)
    alternatives = main.pop("alternatives", {})
    if not isinstance(alternatives, dict):
        alternatives = {}
    required = action_request(fields)
    if not required:
        return {}
    candidates = {}
    for key in ("main", "minimum", "maximum"):
        candidate = deepcopy(main)
        basis = fields.get("conditions")
        if key != "main":
            alternative = alternatives.get(key)
            if not isinstance(alternative, dict):
                continue
            basis = check_text(alternative.get("basis"), 600)
            durations = alternative.get("seconds")
            if (
                not basis
                or not isinstance(durations, dict)
                or set(durations) != set(required)
            ):
                continue
            for name in required:
                if isinstance(candidate.get(name), dict):
                    candidate[name]["seconds"] = durations[name]
        inputs = deepcopy(fields)
        actions_for(inputs, candidate)
        if len(inputs.get("actions", [])) != len(required):
            continue
        calculated = calculate_operation(inputs)
        totals = {row["name"]: row["value"] for row in calculated["summary"]}
        if calculated["missing"] or totals["Тшт-к"] is None:
            continue
        candidates[key] = {
            "basis": basis,
            "work_id": sorted(required),
            "method": calculated["method"],
            "unit": "мин/шт.",
            "value": totals["Тшт-к"],
            "totals": totals,
            "status": "estimate",
            "batch_size": fields["batch_size"],
            "actions": inputs["actions"],
        }
    if "main" not in candidates:
        return {}
    options = compare_scenarios(candidates)
    return options if len(options) > 1 else {}
