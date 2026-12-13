"""Expand non-cutting work into countable actions without accepting operation totals."""

import re
from copy import deepcopy

from .machining_time import TIMED, calculate_operation
from .plant_resources import MODEL_ERRORS, check_text
from .route_plan import GROUP, positive
from .thread_labels import external_thread_callout, thread_callout
from .time_assumptions import select_assumption

DIRECT = set(TIMED) - {"timed"}
CASTING_REPAIR = re.compile(
    r"(?:\d+\s*[.)]\s*)?(?:обнаруженные\s+)?"
    r"(?:дефекты\s+(?:литья|отливки)|литейные\s+дефекты)\s+"
    r"(?:(?:исправить|устранить|исправлять|устранять)\s+заваркой|заварить)[.]?",
    re.IGNORECASE,
)


def action_task(operation, evidence, surfaces):
    refs = set(operation.get("drawing_refs", []))
    zones = {}
    for surface in surfaces:
        if surface["id"] in operation.get("surface_ids", []):
            zones[surface["id"]] = {
                "name": surface.get("name"),
                "refs": surface.get("dimension_refs", []),
            }
            refs.update(surface.get("dimension_refs", []))
    required = operation.get("drawing_refs", [])
    conditional = []
    if operation["kind"] == "deburring" and not re.search(
        r"заварк|ремонт|исправ\w*\s+дефект", operation["action"], re.IGNORECASE
    ):
        conditional = [
            ref
            for ref in required
            if CASTING_REPAIR.fullmatch(
                evidence.get(ref, {}).get("label", "").strip()
            )
        ]
    return {
        "kind": operation["kind"],
        "action": operation["action"],
        "required": [ref for ref in required if ref not in conditional],
        "conditional_repairs": conditional,
        "zones": zones,
        "labels": {
            ref: evidence[ref]["label"]
            for ref in sorted(refs)
            if ref in evidence
        },
        "hold": operation.get("hold"),
        "handbook": operation.get("reference_context", {}),
    }


def minimum_zones(label):
    group = GROUP.search(label)
    if not group:
        return 1
    separate_surface = re.search(
        r"поверхност[ьи]\s+[⌀Ø∅]\s*\d+(?:[.,]\d+)?(?:\s*[a-zа-я]\d+)?\s*(?:,|и)\s*$",
        label[: group.start()],
        re.IGNORECASE,
    )
    return int(group[1]) + int(bool(separate_surface))


def inspection_method(name, reason):
    """Keep the named action and positive tool selections in its justification."""
    parts = [name]
    for sentence in re.split(r"(?<=[.!?])\s+", str(reason).casefold()):
        if re.search(r"\bнеприменим[аоы]?\s*[.!]?$", sentence):
            continue
        if re.fullmatch(
            r"(?:пробка|кольцо)\s*[-–—]\s*для (?:внутренней|наружной) резьбы[.]?",
            sentence,
        ):
            continue
        positive_clause = re.sub(
            r",\s*а\s+не\s+(?:пробкой|кольцом)[.!]?$", "", sentence
        )
        parts.append(positive_clause)
    return " ".join(parts).casefold()


def check_inspection(name, reason, labels):
    if re.match(
        r"(?:маркировка|маркировать|нанесение маркировки|нанести маркировку)\b",
        name,
        re.IGNORECASE,
    ):
        raise ValueError(
            "На контроле проверить маркировку, не наносить повторно"
        )
    description = inspection_method(name, reason)
    outside = any(external_thread_callout(label) for label in labels)
    inside = any(
        thread.get("tolerance") or thread.get("count")
        for label in labels
        if (thread := thread_callout(label))
    )
    if outside and not inside and re.search(r"\bпробк\w*", description):
        raise ValueError(
            "Сверить калибр для наружной резьбы изделия, пробка не подходит"
        )
    if (
        inside
        and not outside
        and re.search(r"(?:калибр|резьбов)\w*[- ]кольц\w*", description)
    ):
        raise ValueError(
            "Сверить калибр для внутренней резьбы изделия, кольцо не подходит"
        )
    ranges = re.findall(
        r"микрометр\w*\s+(\d+)\s*[-–—]\s*(\d+)\s*мм", description
    )
    if len(labels) == 1 and len(ranges) == 1:
        diameter = re.fullmatch(r"[⌀Ø∅]\s*(\d+(?:[.,]\d+)?)", labels[0])
        low, high = map(int, ranges[0])
        value = positive(diameter[1]) if diameter else None
        if value and not low <= value <= high:
            raise ValueError("Размер вне указанного диапазона микрометра")


def action_step(raw, task):
    if not isinstance(raw, dict):
        raise TypeError("Нет объекта приёма")
    name = check_text(raw.get("action"), 160)
    count = positive(raw.get("count"))
    refs = raw.get("refs")
    if (
        not isinstance(refs, list)
        or not all(
            isinstance(ref, str) and ref in task["labels"] for ref in refs
        )
        or (not refs and task["required"])
    ):
        raise ValueError("Нет привязки приёма к исходной работе")
    if not count or not count.is_integer() or count > 9999:
        raise ValueError("Нужно целое число повторений")
    if set(refs).intersection(task.get("conditional_repairs", [])):
        raise ValueError("Не включайте условный ремонт в штатные приёмы")
    if task["kind"] == "inspection":
        check_inspection(
            name, raw.get("reason"), [task["labels"][ref] for ref in refs]
        )
    zones = positive(raw.get("zones"))
    repeats = positive(raw.get("repeats"))
    if (
        not zones
        or not repeats
        or not zones.is_integer()
        or not repeats.is_integer()
        or count != zones * repeats
    ):
        raise ValueError(
            "Повторы не совпадают с числом зон и действий на зону"
        )
    if task["kind"] in {"marking", "deburring", "fitting", "inspection"}:
        groups = [minimum_zones(task["labels"][ref]) for ref in refs]
        if groups and zones < max(groups):
            raise ValueError("В группе пропущены зоны")
    if task["kind"] == "blank" and (
        count == task.get("batch_size") or repeats == task.get("batch_size")
    ):
        raise ValueError(
            "Укажите зоны на одной заготовке, не количество деталей партии"
        )
    if task["kind"] == "deburring" and re.search(
        r"заварк\w*|устранени\w* дефект",
        name,
        re.IGNORECASE,
    ):
        raise ValueError(
            "Условное исправление дефекта нельзя начислять каждой детали"
        )
    if not name or re.search(
        r"вся деталь|все переходы|всех размеров|комплекс работ",
        name,
        re.IGNORECASE,
    ):
        raise ValueError("Укажите один конкретный приём")
    step = {
        "method": task["kind"],
        "surface_id": "",
        "drawing_ref": refs[0] if refs else None,
        "action_refs": refs,
        "count": int(count),
        "zones_count": int(zones),
        "repeats": int(repeats),
        "mode_reference": check_text(raw.get("reason"), 450),
        "issues": [],
    }
    details = {
        key: raw.get(key) for key in ("reason", "verify", "alternative")
    }
    select_assumption(
        step,
        "minutes",
        {
            **details,
            "action": name,
            "value": raw.get("minutes"),
            "unit": raw.get("unit"),
        },
        "мин",
    )
    if task["kind"] == "heat_treatment":
        if zones != 1:
            raise ValueError("Загрузка печи учитывается один раз на цикл")
        for key, unit in (("cycle", "мин"), ("load", "шт.")):
            if raw.get(key) is not None:
                select_assumption(step, key, raw[key], unit)
    return step


def process_actions(task, row):
    actions = row.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= 40:
        raise ValueError("Нет перечня отдельных действий")
    accepted = []
    issues = []
    labels = set()
    covered = set()
    for index, raw in enumerate(actions, 1):
        try:
            step = action_step(raw, task)
            label = step["assumptions"]["minutes"]["action"]
            key = (
                re.sub(r"\W+", "", label.casefold()),
                tuple(sorted(step["action_refs"])),
            )
            if key in labels:
                raise ValueError("Повтор одного приёма")
            labels.add(key)
            accepted.append(step)
            covered.update(step["action_refs"])
        except (ValueError, TypeError) as error:
            issues.append(f"Приём {index} · {error}")
    missing = sorted(set(task["required"]) - covered)
    if missing:
        issues.append("Не учтены выноски · " + ", ".join(missing))
    if row.get("complete") is not True:
        issues.append("Модель не подтвердила полноту действий")
    if task["kind"] == "blank" and (
        row.get("boundary") not in {"in_house", "purchased"}
        or not check_text(row.get("method"), 250)
    ):
        issues.append("Уточнить способ получения и границы работ предприятия")
    if not check_text(row.get("conditions"), 1200):
        issues.append("Не описаны условия выполнения")
    return accepted, issues


def apply_actions(operation, task, proposal):
    operation["direct_proposal"] = proposal
    if task.get("conditional_repairs"):
        operation["conditional_repairs"] = list(task["conditional_repairs"])
    if not isinstance(proposal, dict):
        operation["direct_issues"] = ["Нет разбивки труда на действия"]
        return
    try:
        steps, issues = process_actions(task, proposal)
    except (ValueError, TypeError) as error:
        operation["direct_issues"] = [str(error)]
        return
    operation["direct_issues"] = issues
    if not steps:
        return
    title = operation["setups"][0]["name"]
    operation["original_setups"] = deepcopy(operation["setups"])
    operation["setups"] = [
        {
            "name": title,
            "transitions": [
                step["assumptions"]["minutes"]["action"] for step in steps
            ],
        }
    ]
    fields = {
        "scenario": True,
        "batch_size": 10,
        "batch_assumption": True,
        "batch_reference": "Допущение для сравнения · N = 10, заменить размером заказа",
        "conditions": check_text(proposal.get("conditions"), 1200),
        "piece_reference": "",
        "setups": [{"setup_reference": "", "transitions": steps}],
    }
    operation["calculation"] = calculate_operation(fields)


def direct_groups(tasks):
    group = {}
    size = 0
    for number, task in tasks.items():
        weight = len(task["required"]) + 1
        if group and (len(group) >= 3 or size + weight > 16):
            yield group
            group = {}
            size = 0
        group[number] = task
        size += weight
    if group:
        yield group


def direct_reply(answer, tasks):
    if not isinstance(answer, dict):
        return {}
    if set(answer) == {"operations"} and isinstance(
        answer["operations"], dict
    ):
        answer = answer["operations"]
    if (
        len(tasks) == 1
        and ("actions" in answer or "corrections" in answer)
        and not set(answer).intersection(tasks)
    ):
        return {next(iter(tasks)): answer}
    return answer


def locked_actions(operation):
    previous = operation["direct_proposal"].get("actions")
    if not isinstance(previous, list) or len(previous) > 40:
        return []
    rejected = {
        int(match[1])
        for issue in operation["direct_issues"]
        if (match := re.match(r"Приём (\d+) ·", issue))
    }
    return [i for i in range(1, len(previous) + 1) if i not in rejected]


def combine_actions(request, answer):
    if (
        isinstance(answer, dict)
        and isinstance(answer.get("actions"), list)
        and request["locked"]
        and not any(
            row in request["previous"]["actions"] for row in answer["actions"]
        )
        and len(answer["actions"]) < len(request["previous"]["actions"])
        and "corrections" not in answer
    ):
        answer = dict(answer)
        answer["corrections"] = answer.pop("actions")
    if not isinstance(answer, dict) or "corrections" not in answer:
        return answer
    edits = answer["corrections"]
    if not isinstance(edits, list) or not set(answer).issubset(
        {"corrections", "conditions", "complete", "method", "boundary"}
    ):
        return None
    previous = request["previous"]
    saved = [previous["actions"][i - 1] for i in request["locked"]]
    proposed = {**previous, **answer}
    proposed["actions"] = saved + edits
    return proposed


def repair_direct(ask, task, operations):
    pending = {}
    for number, request in task["operations"].items():
        operation = operations[number]
        if (
            operation.get("direct_issues")
            and isinstance(operation.get("direct_proposal"), dict)
            and not operation.get("hold")
        ):
            pending[number] = {
                **request,
                "previous": operation["direct_proposal"],
                "locked": locked_actions(operation),
                "issues": operation["direct_issues"],
                "minimum_zones": {
                    ref: minimum_zones(label)
                    for ref, label in request["labels"].items()
                    if GROUP.search(label)
                },
            }
    if not pending:
        return
    try:
        reply = ask({**task, "operations": pending, "repair": True})
    except MODEL_ERRORS:
        return
    reply = direct_reply(reply, pending)
    for number, request in pending.items():
        operation = operations[number]
        answer = reply.get(number) if isinstance(reply, dict) else None
        trial = deepcopy(operation)
        trial["setups"] = trial.get("original_setups", trial["setups"])
        apply_actions(trial, request, combine_actions(request, answer))
        accepted = not trial["direct_issues"]
        if accepted and operation.get("calculation"):
            previous = operation["calculation"]["fields"]["setups"][0][
                "transitions"
            ]
            revised = trial["calculation"]["fields"]["setups"][0][
                "transitions"
            ]
            accepted = all(step in revised for step in previous)
        operation["direct_review"] = {
            "previous": request["previous"],
            "issues": request["issues"],
            "answer": answer,
            "accepted": accepted,
        }
        if accepted:
            operation.update(trial)


def estimate_direct(ask, operations, stock, evidence, surfaces):
    tasks = {
        number: {**action_task(op, evidence, surfaces), "batch_size": 10}
        for number, op in operations.items()
        if op["kind"] in DIRECT and op.get("action") and op.get("setups")
    }
    for group in direct_groups(tasks):
        task = {
            "stage": "direct_work",
            "operations": group,
            "stock": stock,
            "batch_size": 10,
            "production": "Мелкосерийное",
        }
        try:
            answer = ask(task)
        except MODEL_ERRORS:
            answer = {}
        answer = direct_reply(answer, group)
        for number, request in group.items():
            proposal = answer.get(number) if isinstance(answer, dict) else None
            apply_actions(operations[number], request, proposal)
        repair_direct(ask, task, operations)
    return set(tasks)
