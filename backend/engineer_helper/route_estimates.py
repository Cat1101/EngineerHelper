"""Request small, independently recoverable groups of operation inputs."""

import math
import re

from requests.exceptions import Timeout

from .axial_lengths import axial_spans, check_length, length_candidates
from .batch_setups import apply_batch_setups, batch_option, batch_selection
from .diameter_review import reconcile_diameters
from .direct_work import estimate_direct
from .finishing_allowance import allowance_issue
from .machining_time import METHODS, calculate_operation, transition
from .missing_parameters import fill_missing_parameters
from .plant_resources import MODEL_ERRORS, check_text
from .route_knowledge import questions
from .route_plan import positive
from .stroke_edges import check_proposed_exits
from .thread_labels import (
    external_thread_callout,
    thread_callout,
)
from .thread_preparation import (
    apply_pilot,
    attach_options,
    method_for,
    surface_mode,
    verify_pair,
)
from .time_actions import (
    action_request,
    action_scenarios,
    actions_for,
    element_basis,
    review_actions,
)
from .time_assumptions import TRAVEL, read_assumptions, resolve_modes
from .time_coverage import CUTTING, final_interval
from .time_holds import dependency_holds, held
from .time_partition import review_partition
from .time_supplements import chain_inputs
from .transition_resources import apply_machine, tool_review
from .turning_modes import apply_catalog_modes
from .turning_norms import apply_turning_tables
from .turning_scope import contact_sizes

NUMERIC = (
    "before",
    "after",
    "passes",
    "diameter",
    "teeth",
    "length",
    "approach",
    "overrun",
    "count",
    "load",
)
DIAMETER = re.compile(r"[⌀Ø∅]\s*(\d+(?:[.,]\d+)?)")


def requests_for(operation, labels):
    work = operation.get("work")
    if not work:
        work = [[{"surface_id": ""}]]
    for i, group in enumerate(work, 1):
        for j, item in enumerate(group, 1):
            yield {
                "id": f"{i}.{j}",
                "surface": item.get("label"),
                "label": item.get("label"),
                "method": method_for(operation["kind"], item),
                "surface_mode": surface_mode(operation["kind"], item),
                "surface_id": item["surface_id"],
                "labels": labels.get(item["surface_id"], {}),
                "drawing_ref": item.get("drawing_ref"),
                **({"phase": item["phase"]} if item.get("phase") else {}),
                "count": item.get("count") or 1,
                "zones": [
                    {**zone, "labels": labels.get(zone["surface_id"], {})}
                    for zone in item.get("zones", [])
                ],
                "common_basis": item.get("common_basis"),
                "turning_phase": operation.get("turning_phase"),
                **(
                    {"finishing_allowance": operation["finishing_allowance"]}
                    if "finishing_allowance" in operation
                    else {}
                ),
            }


def estimate_request(operation, labels):
    return {
        "number": operation["number"],
        "kind": operation["kind"],
        "action": operation.get("action"),
        **(
            {"handbook": operation["reference_context"]}
            if operation.get("reference_context")
            else {}
        ),
        "setups": [s["name"] for s in operation.get("setups", [])],
        "hold": operation.get("hold"),
        **(
            {"allowance_issues": operation["allowance_issues"]}
            if operation.get("allowance_issues")
            else {}
        ),
        "steps": list(requests_for(operation, labels)),
        "resources": {
            item["id"]: item.get("text") or item.get("name")
            for item in operation["sources"]
            if item["id"] in operation.get("machines", [])
            or item["kind"] == "xlsx"
        },
    }


def validate_geometry(step, request):
    labels = request["labels"]
    label = labels.get(request["drawing_ref"], "")
    external = external_thread_callout(label)
    group = external or thread_callout(label)
    method = step["method"]
    issues = []
    if request["count"]:
        step["count"] = request["count"]
    if method not in CUTTING:
        return issues
    note = step["mode_reference"].casefold()
    if method in {"splines", "grinding"}:
        if re.search(r"мм\s*/\s*(ход|об|зуб)", note):
            step["feed"] = None
            issues.append("Требуется продольная подача в мм/мин")
        if re.search(r"(?<!м)м\s*/\s*с\b", note):
            step["speed"] = None
            issues.append("Скорость нужна в м/мин, проверьте перевод из м/с")
    if method == "drilling" and positive(step.get("after")) != positive(
        step.get("diameter")
    ):
        step["after"] = None
        issues.append("Диаметр сверла не соответствует отверстию")
    if group:
        if (group.get("count") or 1) != step.get("count"):
            issues.append("Число повторов не совпадает с выноской резьбы")
        if external:
            step["thread_stage"] = (
                "external_cut" if method == "threading" else "external_blank"
            )
            if method not in {"threading", "turning"}:
                issues.append("Наружную резьбу нельзя подготовить сверлением")
        elif method in {"drilling", "threading"}:
            step["thread_stage"] = step.get("phase") or (
                "internal_cut" if method == "threading" else "pilot"
            )
        else:
            issues.append("Уточните способ обработки резьбовой поверхности")
    if group and not step.get("pilot_card"):
        ref = step.get("preparation_ref")
        match = DIAMETER.fullmatch(labels.get(ref, "").strip())
        field = "before" if method == "threading" else "after"
        if not match or positive(step.get(field)) != positive(match[1]):
            step[field] = None
            if method == "drilling":
                step["diameter"] = None
            issues.append("Нет отдельной выноски диаметра подготовки резьбы")
    if method == "threading" and not step.get("pilot_card"):
        if external and step.get("internal"):
            issues.append("Наружная резьба обозначена как внутренняя")
        if not group or not group["pitch_mm"]:
            issues.append("Не подтверждён шаг резьбы по выноске")
        else:
            step["feed"] = group["pitch_mm"]
            if positive(step.get("diameter")) != group["diameter_mm"]:
                issues.append(
                    "Сверить номинал резьбы и диаметр для расчёта оборотов"
                )
    if method == "boring" and positive(step.get("after")) != positive(
        step.get("diameter")
    ):
        issues.append("Нужен диаметр расточенного отверстия")
    if method == "milling" and not positive(step.get("teeth")):
        issues.append("Не задано число зубьев фрезы")
    if (
        method == "drilling"
        and permitted_zero(method, "before", step.get("before"))
        and not step.get("zero_reason")
    ):
        issues.append("Не подтверждено сверление сплошного материала")
    return issues


def permitted_zero(method, key, value):
    allowed = key in {"approach", "overrun"} or (
        method == "drilling" and key == "before"
    )
    return allowed and bool(re.fullmatch(r"0(?:[.,]0+)?", str(value).strip()))


def read_step(operation, request, raw):
    if not isinstance(raw, dict):
        raw = {}
    kind = operation["kind"]
    method = method_for(kind, request) if kind in METHODS else "timed"
    step = {
        "method": method,
        "surface_id": request["surface_id"],
        "drawing_ref": request["drawing_ref"],
        "mode_reference": check_text(raw.get("mode_reference"), 600),
        "zero_reason": check_text(raw.get("zero_reason"), 300),
        "cut": check_text(raw.get("cut"), 40),
        "turning_class": check_text(raw.get("turning_class"), 40),
        "internal": raw.get("internal") is True,
    }
    for key in NUMERIC:
        value = raw.get(key)
        if request.get("structured") and key in TRAVEL | {"load"}:
            if value is not None:
                step.setdefault("rejected_inputs", {})[key] = (
                    "Нужно отдельное допущение с единицей и основанием"
                )
            continue
        if positive(value) or permitted_zero(method, key, value):
            step[key] = value
    if request.get("zones"):
        step["zones"] = [
            {
                "surface_id": zone["surface_id"],
                "drawing_ref": zone["drawing_ref"],
            }
            for zone in request["zones"]
        ]
        step["common_basis"] = request["common_basis"]
    if request.get("turning_phase"):
        step["turning_phase"] = request["turning_phase"]
    if method in CUTTING:
        step.setdefault("approach", None)
        step.setdefault("overrun", None)
    label = request["labels"].get(request["drawing_ref"], "")
    issues = []
    mode = surface_mode(kind, request)
    if kind == "turning":
        step["surface_mode"] = mode
        if mode == "facing":
            issues.append(
                "Торцевание требует радиального хода, методика не поддерживается"
            )
        elif mode == "longitudinal" and step["internal"]:
            issues.append("Внутренний проход несовместим с наружным точением")
        elif mode in {"drilling", "boring"}:
            step["cut"] = ""
            step.pop("turning_phase", None)
            step["internal"] = True
            designation = DIAMETER.search(label)
            if not designation:
                issues.append("Нужна выноска диаметра отверстия")
            elif (positive(step.get("after")) or 0) > positive(designation[1]):
                issues.append("Диаметр отверстия превышает номинал выноски")
    if raw.get("method") and raw["method"] != method:
        issues.append(f"Метод не соответствует поверхности, требуется {mode}")
    if request.get("phase"):
        step["phase"] = request["phase"]
        issue = apply_pilot(step, request, raw)
        if issue:
            issues.append(issue)
        if step["phase"] == "tap":
            step["hole_type"] = check_text(raw.get("hole_type"), 20)
            step["reverse_same_speed"] = raw.get("reverse_same_speed") is True
            step["reverse_basis"] = check_text(raw.get("reverse_basis"), 400)
            if not step["reverse_basis"] or not step["reverse_same_speed"]:
                issues.append("Не обоснован обратный ход метчика")
    if isinstance(raw.get("preparation_ref"), str):
        step["preparation_ref"] = raw["preparation_ref"]
    issues.extend(validate_geometry(step, request))
    if "travel_dimensions" in request:
        check_length(step, raw, request["travel_dimensions"], issues)
    if request.get("zones") and step["cut"] not in {
        "skin",
        "continuous",
        "light_interrupt",
    }:
        issues.append(
            "Для общего прохода требуется продольное черновое точение"
        )
    if step.get("turning_phase") == "rough" and step["cut"] == "precision":
        issues.append("Чистовой рез противоречит черновому переходу")
    if method == "turning" and step.get("cut"):
        zones = request.get("zones") or [request]
        for zone in zones:
            target = final_interval(
                zone["labels"].get(zone["drawing_ref"], "")
            )
            after = positive(step.get("after"))
            if not step["internal"]:
                issue = allowance_issue(
                    request.get("finishing_allowance"),
                    target,
                    positive(step.get("before")),
                    after,
                    common=bool(request.get("zones")),
                )
                if issue:
                    issues.append(f"{zone['drawing_ref']} · {issue}")
            if target and after and after < target[0]:
                issues.append(
                    f"{zone['drawing_ref']} · Ø{after:g} меньше нижней границы Ø{target[0]:g} мм"
                )
    if "axial_dimensions" in request and (
        step.get("cut") or method in {"drilling", "boring"}
    ):
        check_length(step, raw, request["axial_dimensions"], issues)
        if request.get("profile_candidates") and not request.get("zones"):
            verify_profile(step, request["profile_candidates"], issues)
    tool_review(operation, step, raw, label)
    read_assumptions(step, raw)
    try:
        transition(step)
    except ValueError as error:
        issues.append(str(error))
        for key in NUMERIC:
            if permitted_zero(method, key, step.get(key)):
                continue
            if key in step and (
                not positive(step[key])
                or (
                    key in {"passes", "count", "teeth", "load"}
                    and not positive(step[key]).is_integer()
                )
            ):
                step[key] = None
        try:
            transition(step)
        except ValueError:
            step["before"] = None
    step["issues"] = issues
    return step


def verify_profile(step, candidates, issues):
    source = step.get("length_source", {})
    if not source:
        return
    for candidate in candidates:
        for span in candidate["spans"]:
            if set(span["refs"]) == set(source["refs"]):
                source["contour"] = candidate["run"]
                return
    issues.append(
        "Размерные границы не совпали с парой линий контура. Сверить profile_candidates"
    )


def proposed_inputs(operation, request, row, book, stock):
    if not isinstance(row, dict):
        raise TypeError("Нет объекта расчёта")
    raw_steps = row.get("steps")
    if not isinstance(raw_steps, dict):
        raise TypeError("Нет переходов steps")
    fields = {
        "scenario": True,
        "batch_size": 10,
        "batch_assumption": True,
        "batch_reference": "Допущение для сравнения · N = 10, заменить размером заказа",
        "piece_reference": "",
        "conditions": check_text(row.get("conditions"), 1200),
        "setups": [],
    }
    for item in request["steps"]:
        index = int(item["id"].split(".")[0]) - 1
        if index == len(fields["setups"]):
            fields["setups"].append({"setup_reference": "", "transitions": []})
        raw = raw_steps.get(item["id"])
        if item.get("phase") == "pilot" and isinstance(raw, dict):
            # A single pair can share the cutting process chosen for its tap.
            tap = raw_steps.get(request["steps"][-1]["id"])
            if isinstance(tap, dict) and len(request["steps"]) == 2:
                raw = {
                    "thread_table_id": tap.get("thread_table_id"),
                    "thread_process": tap.get("thread_process"),
                    **raw,
                }
        if "axial_dimensions" in request:
            item = {**item, "axial_dimensions": request["axial_dimensions"]}
        if "travel_dimensions" in request:
            item = {**item, "travel_dimensions": request["travel_dimensions"]}
        step = read_step(operation, item, raw)
        transitions = fields["setups"][index]["transitions"]
        if step.get("phase") == "tap":
            problem = verify_pair(
                transitions[-1] if transitions else None, step
            )
            if problem:
                step["issues"].append(problem)
                if transitions and step.get("length_source"):
                    transitions[-1]["issues"].append(
                        "Перепроверить глубину сверления вместе с длиной резьбы"
                    )
            tools = positive(row.get("tool_count"))
            if not tools or not tools.is_integer() or tools < 2:
                raise ValueError(
                    "Для сверла и метчика нужны минимум два инструмента"
                )
        transitions.append(step)
    apply_machine(operation, row, fields, book, stock)
    if operation["kind"] == "turning":
        for setup in fields["setups"]:
            check_proposed_exits(setup["transitions"])
        fields["assume_p3"] = row.get("assume_p3") is True and bool(
            fields["conditions"]
        )
        initial_stock = stock if request.get("first_cut") else None
        apply_turning_tables(fields, row, initial_stock)
    return fields


def batches(operations):
    group = []
    size = 0
    for operation in operations:
        count = len(operation["steps"])
        if (
            operation.get("depth_groups")
            or operation["kind"] == "turning"
            and (
                count > 2
                or any(step.get("zones") for step in operation["steps"])
            )
        ):
            if group:
                yield group
                group = []
                size = 0
            yield [operation]
            continue
        if group and (len(group) >= 5 or size + count > 12):
            yield group
            group = []
            size = 0
        group.append(operation)
        size += count
    if group:
        yield group


def travel_feedback(request, fields):
    """Return only fixable errors for a second look at the same drawing."""
    if not request.get("travel_dimensions") or request.get("hold"):
        return []
    retryable = (
        "Не задана осевая длина",
        "Диаметр сверла",
        "Нужен диаметр расточенного",
        "Не задано число зубьев",
    )
    issues = []
    for i, setup in enumerate(fields["setups"], 1):
        for j, step in enumerate(setup["transitions"], 1):
            for issue in step.get("issues", []):
                if issue.startswith(retryable) or step.get("phase"):
                    issues.append(f"{i}.{j} · {issue}")
    return issues


def turning_feedback(request, fields, stock):
    if request["kind"] != "turning" or "axial_dimensions" not in request:
        return []
    issues = []
    for i, setup in enumerate(fields["setups"], 1):
        length = 0
        zones = set()
        intervals = []
        for j, step in enumerate(setup["transitions"], 1):
            if not step.get("cut"):
                continue
            marker = f"{i}.{j}"
            before = positive(step.get("before"))
            if (
                before
                and not step.get("internal")
                and positive(step.get("diameter")) != before
            ):
                issues.append(
                    f"{marker} · для наружного точения расчётный diameter "
                    f"должен совпадать с before ({before:g} мм)"
                )
            issues.extend(
                f"{marker} · {issue}" for issue in step.get("issues", [])
            )
            if not step.get("zero_reason") and any(
                permitted_zero("turning", key, step.get(key))
                and not step.get("assumptions", {})
                .get(key, {})
                .get("zero_reason")
                for key in ("approach", "overrun")
            ):
                issues.append(
                    f"{marker} · обоснуйте нулевой ход в zero_reason"
                )
            identity = step.get("surface_id")
            if identity and identity not in zones:
                zones.add(identity)
                length += positive(step.get("length")) or 0
                source = step.get("length_source", {})
                if source.get("ends"):
                    left, right = source["ends"]
                    for previous, axis, start, end in intervals:
                        if (
                            axis == source["axis"]
                            and min(end, right) - max(start, left) > 2
                        ):
                            message = f"{marker} · осевая зона перекрывает {previous}, нужны границы отдельных ступеней"
                            issues.append(message)
                            step["issues"].append(message)
                    intervals.append((marker, source["axis"], left, right))
        if stock.get("length") and length > stock["length"] + 1e-6:
            message = (
                f"Установ {i} · сумма осевых длин отдельных ступеней {length:g} мм "
                f"больше длины проката {stock['length']:g} мм. Проверьте базы"
            )
            issues.append(message)
            for step in setup["transitions"]:
                if step.get("cut"):
                    step["issues"].append(message)
    return issues


def mark_stock_entries(requests, stock):
    """Only the first cut on each independent zone starts from round stock."""
    diameter = positive(stock.get("diameter"))
    if not diameter or stock.get("form") != "round":
        return
    seen = set()
    for request in requests:
        if request["kind"] not in CUTTING:
            continue
        entries = []
        for item in request["steps"]:
            for zone in item.get("zones") or [item]:
                key = (zone.get("surface_id"), zone.get("drawing_ref"))
                if key in seen or not all(key):
                    continue
                seen.add(key)
                label = zone.get("labels", {}).get(key[1], "")
                if (
                    request["kind"] == "turning"
                    and item.get("surface_mode", "longitudinal")
                    == "longitudinal"
                    and DIAMETER.search(label)
                ):
                    entries.append(
                        {
                            "surface_id": key[0],
                            "drawing_ref": key[1],
                            "after": diameter,
                            "operation": None,
                        }
                    )
        if entries:
            request["stock_entries"] = entries


def check_diameter_chain(fields, previous):
    """Keep the original proposal, ask again only for a conflicting cut."""
    known = {
        (entry["surface_id"], entry["drawing_ref"]): entry
        for entry in previous
    }
    issues = []
    for i, setup in enumerate(fields.get("setups", []), 1):
        for j, step in enumerate(setup["transitions"], 1):
            if step.get("method") not in {"turning", "grinding"}:
                continue
            before = positive(step.get("before"))
            for zone in step.get("zones") or [step]:
                key = (zone.get("surface_id"), zone.get("drawing_ref"))
                source = known.pop(key, None)
                if not source or not before or step.get("internal"):
                    continue
                if source["operation"] is None and step.get("cut") not in {
                    "continuous",
                    "skin",
                    "precision",
                    "light_interrupt",
                }:
                    continue
                expected = source["after"]
                if math.isclose(before, expected):
                    continue
                difference = abs(expected - before)
                origin = (
                    f"после операции {source['operation']}"
                    if source["operation"]
                    else "прокат"
                )
                message = (
                    f"{i}.{j} · {key[0]} / {key[1]} · {origin} "
                    f"Ø{expected:g} мм, начало "
                    f"Ø{before:g} мм. Разрыв {difference:g} мм по диаметру. "
                    "Сверьте предшествующий переход и припуск на отделку"
                )
                step["issues"].append(message)
                issues.append(message)
    return issues


def merge_travel_retry(operation, request, answer):
    """Keep accepted steps and their machine when a travel correction is partial."""
    previous = operation.get("proposal", {})
    if not request.get("travel_dimensions") or not previous:
        return answer
    if not isinstance(answer, dict) or not isinstance(
        answer.get("steps"), dict
    ):
        return answer
    setups = operation["calculation"]["fields"]["setups"]
    locked = {
        f"{i}.{j}"
        for i, setup in enumerate(setups, 1)
        for j, step in enumerate(setup["transitions"], 1)
        if step.get("length_source") and not step.get("issues")
    }
    if not locked:
        return answer
    if answer.get("machine_id", previous.get("machine_id")) != previous.get(
        "machine_id"
    ):
        raise ValueError("Нельзя менять станок уже проверенного перехода")
    steps = dict(previous["steps"])
    for item in request["steps"]:
        key = item["id"]
        if key not in locked and key in answer["steps"]:
            steps[key] = answer["steps"][key]
    return {**previous, "steps": steps}


def request_batch(ask, common, group, by_number, book, legacy):
    remaining = list(group)
    feedback = {}
    predecessors = {}
    earlier = []
    for request in group:
        predecessors[request["number"]] = list(earlier)
        earlier.append(by_number[request["number"]])
    for attempt in range(2):
        task = {
            **common,
            "operations": [
                {
                    key: value
                    for key, value in request.items()
                    if key != "axial_dimensions"
                }
                for request in remaining
            ],
        }
        for request in remaining:
            if (
                "axial_dimensions" in request
                and "axial_dimensions" not in task
            ):
                task["axial_dimensions"] = request["axial_dimensions"]
                task["axial_spans"] = axial_spans(request["axial_dimensions"])[
                    :180
                ]
            if "travel_dimensions" in request:
                task["travel_dimensions"] = request["travel_dimensions"]
        for item in task["operations"]:
            item.pop("travel_dimensions", None)
        if (
            not attempt
            and len(remaining) == 1
            and remaining[0].get("depth_groups")
        ):
            refs = {
                ref
                for cluster in remaining[0]["depth_groups"]
                for ref, _ in cluster["lines"]
            }
            task["travel_dimensions"] = {
                ref: dim
                for ref, dim in task["travel_dimensions"].items()
                if ref in refs
            }
            task["stage"] = "estimate_tapping"
            remaining = [
                {
                    **remaining[0],
                    "travel_dimensions": task["travel_dimensions"],
                }
            ]
        if attempt:
            task["corrections"] = feedback
        try:
            answer = ask(task)
            proposals = (
                answer.get("estimates", {}) if isinstance(answer, dict) else {}
            )
            if not isinstance(proposals, dict):
                proposals = {}
            if isinstance(answer, dict):
                proposals = {
                    **{
                        req["number"]: answer.get(req["number"])
                        for req in remaining
                    },
                    **proposals,
                }
        except MODEL_ERRORS:
            proposals = {}
        feedback = {}
        for request in remaining:
            number = request["number"]
            op = by_number[number]
            row = proposals.get(number)
            attempt_record = {"proposal": row, "accepted": False}
            op.setdefault("estimate_history", []).append(attempt_record)
            try:
                if attempt:
                    row = merge_travel_retry(op, request, row)
                if (
                    isinstance(row, dict)
                    and "transition" in row
                    and not op.get("setups")
                ):
                    fields = legacy(row, op)
                else:
                    fields = proposed_inputs(
                        op, request, row, book, common["stock"]
                    )
                previous_sizes_for_step = previous_sizes(
                    predecessors[number], common.get("previous", [])
                )
                previous_sizes_for_step.extend(
                    request.get("stock_entries", [])
                )
                chain_issues = check_diameter_chain(
                    fields, previous_sizes_for_step
                )
                issues = turning_feedback(
                    request, fields, common.get("stock") or {}
                )
                issues.extend(travel_feedback(request, fields))
                issues = list(dict.fromkeys(chain_issues + issues))
                result = calculate_operation(fields)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                attempt_record["reason"] = str(error)
                feedback[number] = (
                    "Повтори эту операцию со всеми steps по ключам. "
                    "Она остаётся в маршруте. " + str(error)
                )
                continue
            steps = row.get("steps", {})
            missing = [
                item["id"]
                for item in request["steps"]
                if not isinstance(steps.get(item["id"]), dict)
                or not steps[item["id"]]
            ]
            previous = op.get("calculation")
            quality = (
                len(missing),
                len(chain_issues),
                len(issues),
                len(result["missing"]),
            )
            if not previous or quality < tuple(
                previous.get("quality", (9999,) * len(quality))
            ):
                result["quality"] = list(quality)
                op["calculation"] = result
                op["proposal"] = row
                attempt_record["accepted"] = True
            else:
                attempt_record["reason"] = (
                    "Не уменьшено число пропусков и противоречий"
                )
            attempt_record["issues"] = issues
            attempt_record["missing_steps"] = missing
            if missing and "transition" not in row:
                feedback[number] = {"missing_steps": missing}
            elif issues:
                feedback[number] = {"checks": issues, "previous_steps": steps}
        remaining = [req for req in group if req["number"] in feedback]
        if not remaining:
            break
    for request in remaining:
        op = by_number[request["number"]]
        if "calculation" not in op:
            op["checks"].append(
                "Запрос исходных данных не завершён, повторить оценку."
            )
    for request in group:
        by_number[request["number"]].get("calculation", {}).pop(
            "quality", None
        )


def previous_sizes(operations, initial=()):
    sizes = {
        (entry["surface_id"], entry["drawing_ref"]): entry for entry in initial
    }
    for operation in operations:
        if operation["kind"] not in CUTTING:
            continue
        fields = operation.get("calculation", {}).get("fields", {})
        affected = set(operation.get("surface_ids", []))
        covered = {
            zone.get("surface_id")
            for setup in fields.get("setups", [])
            for step in setup["transitions"]
            for zone in step.get("zones") or [step]
            if zone.get("drawing_ref")
        }
        for key in list(sizes):
            if key[0] in affected and (
                operation.get("hold") or key[0] not in covered
            ):
                sizes.pop(key)
        for setup in fields.get("setups", []):
            for step in setup["transitions"]:
                if held(operation, step):
                    continue
                for zone in step.get("zones") or [step]:
                    identity = zone.get("surface_id")
                    ref = zone.get("drawing_ref")
                    key = (identity, ref)
                    sizes.pop(key, None)
                    if (
                        identity
                        and operation["kind"] in {"turning", "grinding"}
                        and not step.get("internal")
                        and not step.get("issues")
                        and step.get("mode_reference")
                        and positive(step.get("before"))
                        and positive(step.get("after"))
                        and positive(step["before"]) > positive(step["after"])
                    ):
                        sizes[key] = {
                            "operation": operation["number"],
                            "surface_id": identity,
                            "drawing_ref": ref,
                            "after": positive(step["after"]),
                        }
    return list(sizes.values())


def route_requests(operations, surfaces, evidence, stock):
    labels = {
        row["id"]: {
            key: evidence[key]["label"] for key in row["dimension_refs"]
        }
        for row in surfaces
    }
    by_number = {op["number"]: op for op in operations}
    requests = [estimate_request(op, labels) for op in operations]
    for request in requests:
        for item in request["steps"]:
            item["structured"] = True
    mark_stock_entries(requests, stock or {})
    dimensions = length_candidates(evidence, stock or {})
    for request in requests:
        if request["kind"] in CUTTING - {"turning"}:
            request["travel_dimensions"] = dimensions
    if stock and (
        stock.get("form") == "round"
        or (stock.get("form") == "casting" and dimensions)
    ):
        for request in requests:
            if request["kind"] == "turning":
                request["axial_dimensions"] = dimensions
                for item in request["steps"]:
                    label = evidence.get(item["drawing_ref"], {})
                    if label.get("profile_candidates") and not item["zones"]:
                        item["profile_candidates"] = label[
                            "profile_candidates"
                        ]
                    target = final_interval(label.get("label", ""))
                    if target:
                        item["target_interval_mm"] = target
    for request in requests:
        if request["kind"] in CUTTING:
            request["first_cut"] = True
            break
    attach_options(requests, stock or {}, evidence)
    return by_number, requests


def review_route(ask, by_number, requests, stock, book):
    instructions = {item["number"]: item for item in requests}

    def rebuild(number, proposal):
        operation = by_number[number]
        request = instructions[number]
        fields = proposed_inputs(operation, request, proposal, book, stock)
        turning_feedback(request, fields, stock)
        return calculate_operation(fields)

    reconcile_diameters(ask, by_number, requests, stock, rebuild)


def estimate_route(
    ask,
    operations,
    surfaces,
    evidence,
    blank,
    stock,
    book,
    legacy,
    *,
    retrieve=None,
    usage=None,
    revision=None,
    maximum=0,
    findings=None,
):
    dependency_holds([op for op in operations if op["kind"] in CUTTING])
    by_number, requests = route_requests(operations, surfaces, evidence, stock)
    common = {
        "stage": "estimate",
        "blank": blank,
        "stock": stock,
        "production": "Мелкосерийное",
        "sequence": [
            [op["number"], op["kind"], op.get("surface_ids", [])]
            for op in operations
        ],
    }
    processed = []
    direct = estimate_direct(ask, by_number, stock or {}, evidence, surfaces)
    remaining = [row for row in requests if row["number"] not in direct]
    for group in batches(remaining):
        request_batch(ask, common, group, by_number, book, legacy)
        processed.extend(by_number[request["number"]] for request in group)
        common["previous"] = previous_sizes(processed)
    review_route(ask, by_number, requests, stock or {}, book)
    chain_inputs(operations, stock or {})
    apply_catalog_modes(operations, stock or {})
    if retrieve:
        for operation in operations:
            retrieve(operation)
    resolve_modes(operations, stock or {})
    fill_missing_parameters(
        ask, operations, stock or {}, evidence, usage=usage
    )
    if revision is not None and not revision:
        added = review_partition(
            ask,
            {
                "operations": operations,
                "surfaces": surfaces,
                "stock": stock or {},
                "evidence": evidence,
                "route_review": revision,
            },
            maximum,
        )
        for operation in added:
            original = operation["partition"]["original"]
            for finding in findings or []:
                numbers = finding.get("operation_numbers", [])
                if original in numbers and operation["number"] not in numbers:
                    numbers.append(operation["number"])
    request_actions(ask, operations, stock or {})
    for operation in operations:
        if operation.get("retrieval") and operation.get("calculation"):
            operation["retrieval"]["remaining"] = questions(
                operation["calculation"]
            )


def plan_batches(ask, candidates):
    if not candidates:
        return
    tasks = {
        number: {
            key: row[key]
            for key in (
                "batch_size",
                "batch_option",
                "contacts",
                "equipment",
                "operation",
            )
        }
        for number, (_, row) in candidates.items()
    }
    try:
        answer = ask({"stage": "batch_plan", "operations": tasks})
    except MODEL_ERRORS:
        answer = {}
    for number, (operation, request) in candidates.items():
        fields = operation["calculation"]["fields"]
        proposal = answer.get(number) if isinstance(answer, dict) else None
        operation["batch_proposal"] = proposal
        option = request.pop("batch_option")
        positions = batch_selection(option, proposal)
        if not positions:
            operation["action_issues"] = [
                "Не подтверждена раздельная наладка по установам"
            ]
            continue
        apply_batch_setups(fields, positions, proposal["reason"])
        operation["calculation"] = calculate_operation(fields)
        request["batch_setups"] = [
            {**group, **position}
            for group, position in zip(option, positions, strict=True)
        ]
        request["actions"] = action_request(fields)
        request["conditions"] = proposal["reason"]
        request["fixture"] = {
            "type": fields["time_basis"]["conditions"]["fixture"]
        }


def action_inputs(operation):
    if operation.get("approval") or operation.get("engineer_inputs"):
        return None
    element_basis(operation)
    fields = operation.get("calculation", {}).get("fields", {})
    required = action_request(fields)
    if not required:
        return None
    request = {
        "actions": required,
        "readings": list(
            operation.get("retrieval", {}).get("readings", {}).values()
        ),
        "conditions": fields["conditions"],
        "covered": list(fields["time_basis"]["references"]),
        "operation": operation.get("action"),
        "setups": operation.get("setups", []),
        "equipment": fields.get("machine_table", {}).get("model"),
        "fixture": fields["time_basis"]["conditions"],
    }
    if operation.get("partition", {}).get("original"):
        request["grip_diameter_mm"] = operation["partition"]["contact_mm"]
    if operation.get("scope_review"):
        contacts = contact_sizes(operation)
        if not contacts or any(
            not positive(size)
            for contact in contacts
            for size in contact["diameters_mm"].values()
        ):
            operation["action_issues"] = [
                "Не определены диаметры зажима по установам"
            ]
            return None
        request["contacts"] = contacts
        option = batch_option(fields, contacts)
        if option and not operation.get("hold"):
            request["batch_option"] = option
            request["batch_size"] = fields.get("batch_size")
    return request


def request_actions(ask, operations, stock):
    requests = {}
    candidates = {}
    for operation in operations:
        request = action_inputs(operation)
        if not request:
            continue
        number = operation["number"]
        if "batch_option" in request:
            candidates[number] = (operation, request)
        else:
            requests[number] = request
    plan_batches(ask, candidates)
    for number, (_, request) in candidates.items():
        if request.get("batch_setups"):
            requests[number] = request
    if not requests:
        return
    ready = {
        op["number"]
        for op in operations
        if op["number"] in requests
        and not op.get("hold")
        and not op.get("unpriced_work")
        and op["calculation"]["summary"][0]["value"] is not None
    }
    retry = None
    for group in action_groups(requests, ready):
        timed_out = collect_actions(ask, operations, stock, group)
        if timed_out and retry is None:
            retry = next((key for key in group if key in ready), None)
    # One delayed, single-operation retry. Never repeat a successful group.
    if retry is not None:
        collect_actions(ask, operations, stock, {retry: requests[retry]})


def action_groups(requests, ready):
    """Bound the requested output by action count and isolate ready work."""
    group = {}
    count = 0
    for number in sorted(requests, key=lambda key: key not in ready):
        row = requests[number]
        size = len(row["actions"])
        if group and (
            count + size > 10
            or len(group) >= 2
            or (number in ready) != (next(iter(group)) in ready)
        ):
            yield group
            group = {}
            count = 0
        group[number] = row
        count += size
    if group:
        yield group


def collect_actions(ask, operations, stock, requests):
    try:
        reply = ask(
            {"stage": "actions", "operations": requests, "stock": stock}
        )
    except MODEL_ERRORS as error:
        reply = None
        failure = type(error).__name__
        timed_out = isinstance(error, Timeout)
    else:
        failure = "InvalidResponse"
        timed_out = False
    if not isinstance(reply, dict):
        for operation in operations:
            if operation["number"] in requests:
                operation.setdefault("action_failures", []).append(failure)
                operation["action_issues"] = [
                    "Превышено время ожидания ответа по Тв и Тпз."
                    if timed_out
                    else "Не получен ответ по действиям. Повторите запрос Тв и Тпз."
                ]
        return timed_out
    screened = review_actions(ask, operations, requests, reply)
    for operation in operations:
        number = operation["number"]
        if number not in requests:
            continue
        fields = operation["calculation"]["fields"]
        raw = screened[number]
        if isinstance(raw, dict) and "alternatives" in raw:
            bounds = action_scenarios(fields, raw)
            if bounds:
                fields["action_scenarios"] = bounds
            raw = {
                key: value
                for key, value in raw.items()
                if key != "alternatives"
            }
        actions_for(fields, raw)
        operation["calculation"] = calculate_operation(fields)
