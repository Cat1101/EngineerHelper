"""One bounded partition of mixed turning work with a verified stock chain."""

import itertools
from copy import deepcopy

from .machining_time import calculate_operation
from .plant_resources import MODEL_ERRORS, check_text
from .time_coverage import input_steps, planned_steps, route_coverage
from .turning_norms import apply_turning_tables


def partition_request(operation, coverage, evidence):
    if (
        operation.get("turning_phase") != "rough"
        or operation["kind"] != "turning"
    ):
        return None
    if any(
        operation.get(key)
        for key in (
            "hold",
            "engineer_inputs",
            "approval",
            "scope_review",
            "scope_audit",
            "allowance_issues",
            "partition",
        )
    ):
        return None
    calculation = operation.get("calculation", {})
    fields = calculation.get("fields", {})
    if not operation.get("work") or not (operation.get("proposal") or {}).get(
        "steps"
    ):
        return None
    basis = fields.get("time_basis") or {}
    if (
        not fields.get("scenario")
        or not basis.get("conditions")
        or basis["conditions"].get("fixture") not in {"chuck", "chuck_centre"}
        or fields.get("auxiliary") is not None
        or fields.get("blocked_by_source")
        or fields.get("actions")
        or basis.get("handling")
        or any(
            not key.startswith("operation.")
            for key in fields.get("source_inputs", {})
        )
        or any(
            setup.get(name) is not None
            for setup in fields["setups"]
            for name in ("setup_total", "prepare", "finish", "setup_id")
        )
    ):
        return None
    candidates = {}
    seen = set()
    expected = set(planned_steps(operation))
    for (i, j), step, result in input_steps(calculation):
        if (
            (i, j) not in expected
            or i >= len(operation["work"])
            or j >= len(operation["work"][i])
        ):
            return None
        expected.remove((i, j))
        identity = step.get("surface_id")
        if (
            not identity
            or identity in seen
            or step.get("zones")
            or step.get("parallel")
        ):
            return None
        seen.add(identity)
        ref = step.get("drawing_ref")
        work = operation["work"][i][j]
        if (
            work.get("surface_id") != identity
            or work.get("drawing_ref") != ref
        ):
            return None
        length = step.get("length_source") or {}
        key = f"{operation['number']}/{i + 1}/{j + 1}"
        if (
            step.get("mode_table")
            and not step.get("issues")
            and result["minutes"]
            and not step.get("internal")
            and length.get("contour")
            and ref in evidence
            and len(length.get("ends") or []) == 2
            and length.get("mm")
            and step.get("after")
            and step.get("before")
            and key not in coverage["modes"]["gaps"]
            and identity not in coverage["allowances"]["gaps"]
        ):
            candidates[identity] = {
                "setup": i + 1,
                "label": evidence[ref]["label"],
                "before": step["before"],
                "after": step["after"],
                "insert": step["mode_table"]["insert"],
                "length": step["length_source"]["mm"],
                "ends": step["length_source"]["ends"],
            }
    if (
        expected
        or seen != set(operation["surface_ids"])
        or not 3 <= len(candidates) < len(seen)
    ):
        return None
    return {
        "action": operation["action"],
        "setups": [
            {"setup": index, "transitions": setup["transitions"]}
            for index, setup in enumerate(operation["setups"], start=1)
        ],
        "equipment": fields.get("machine_table", {}).get("model"),
        "possible_contacts": [
            {
                "grip": key,
                "diameter_mm": item["after"],
                "length_mm": item["length"],
            }
            for key, item in candidates.items()
            if any(
                other["setup"] > item["setup"] for other in candidates.values()
            )
        ],
        "candidates": candidates,
        "conditions": fields["conditions"],
        "fixture": basis["conditions"].get("fixture"),
    }


def check_selection(request, choice):
    if not isinstance(choice, dict) or choice.get("independent") is not True:
        return None
    ids = choice.get("cuts")
    grip = choice.get("grip")
    available = request["candidates"]
    if (
        not isinstance(ids, list)
        or not isinstance(grip, str)
        or not all(isinstance(item, str) and item in available for item in ids)
        or len(set(ids)) != len(ids)
        or len(ids) < 2
        or grip not in available
        or grip in ids
        or not check_text(choice.get("reason"), 800)
        or not check_text(choice.get("setup"), 250)
    ):
        return None
    setups = {available[key]["setup"] for key in ids}
    if len(setups) != 1 or available[grip]["setup"] >= min(setups):
        return None
    intervals = sorted(sorted(available[key]["ends"]) for key in [grip, *ids])
    if any(a[1] > b[0] for a, b in itertools.pairwise(intervals)):
        return None
    return set(ids)


def partition(operation, request, choice, number):
    selected = check_selection(request, choice)
    if not selected:
        return None
    separated = deepcopy(operation)
    remainder = deepcopy(operation)
    original = operation["calculation"]["fields"]
    for row in (separated, remainder):
        row["setups"] = []
        row["work"] = []
        row["surface_ids"] = []
        row["proposal"]["steps"] = {}
        row["calculation"]["fields"]["setups"] = []
        for key in (
            "parameter_review",
            "parameter_gaps",
            "estimate_history",
            "diameter_review",
        ):
            row.pop(key, None)
    for (i, j), step, _ in input_steps(operation["calculation"]):
        row = separated if step["surface_id"] in selected else remainder
        item = deepcopy(operation["work"][i][j])
        title = operation["setups"][i]
        fields = row["calculation"]["fields"]
        if not row["setups"] or row["setups"][-1]["original_index"] != i:
            row["setups"].append(
                {"name": title["name"], "original_index": i, "transitions": []}
            )
            row["work"].append([])
            fields["setups"].append({"setup_reference": "", "transitions": []})
        if row is separated:
            item["operation"] = number
        row["work"][-1].append(item)
        row["surface_ids"].append(step["surface_id"])
        row["setups"][-1]["transitions"].append(title["transitions"][j])
        fields["setups"][-1]["transitions"].append(deepcopy(step))
        address = f"{len(row['work'])}.{len(row['work'][-1])}"
        row["proposal"]["steps"][address] = operation["proposal"]["steps"].get(
            f"{i + 1}.{j + 1}", {}
        )
    separated["number"] = number
    separated["drawing_refs"] = [
        item["drawing_ref"] for item in separated["work"][0]
    ]
    separated["action"] = "Продольное черновое точение отдельных ступеней"
    contact = request["candidates"][choice["grip"]]
    fixture = (
        "Патрон с центром"
        if request["fixture"] == "chuck_centre"
        else "Патрон"
    )
    setup_name = (
        f"{fixture}, зажим по обработанной ступени "
        f"Ø{contact['after']:g} мм после чернового прохода"
    )
    separated["setups"][0]["name"] = setup_name
    kept = {
        item["drawing_ref"] for setup in remainder["work"] for item in setup
    }
    moved = set(separated["drawing_refs"]) - kept
    remainder["drawing_refs"] = [
        ref for ref in operation["drawing_refs"] if ref not in moved
    ]
    separated.pop("unpriced_work", None)
    separated.pop("retrieval", None)
    separated["checks"] = [
        "Проверить границы ступеней, достаточность длины зажима и доступ резца."
    ]
    separated["partition"] = {
        "original": operation["number"],
        "choice": choice,
        "contact_mm": contact["after"],
    }
    remainder["action"] += (
        f" Отдельное продольное точение вынесено в {number}."
    )
    remainder["hold"] = "Уточнить оставшиеся работы и разделение наладки"
    remainder["unpriced_work"] = ["Сопутствующие работы и оставшиеся переходы"]
    remainder["partition"] = {"moved": number, "choice": choice}
    for row in (separated, remainder):
        for setup in row["setups"]:
            setup.pop("original_index")
        fields = row["calculation"]["fields"]
        if row is separated:
            tools = {
                item["insert"]
                for key, item in request["candidates"].items()
                if key in selected
            }
            conditions = {
                **original["time_basis"]["conditions"],
                "tool_count": len(tools),
            }
            fields["conditions"] = f"{original['conditions']} {setup_name}."
            apply_turning_tables(fields, conditions, None)
            row["proposal"].update(conditions)
        row["calculation"] = calculate_operation(fields)
    return [remainder, separated]


def review_partition(ask, draft, maximum):
    operations = draft["operations"]
    if (
        draft.get("route_review")
        or draft.get("approval")
        or draft.get("decisions")
        or draft.get("corrections")
        or draft.get("edited")
        or len(operations) >= maximum
        or draft.get("stock", {}).get("within_limits") is not True
    ):
        return []
    coverage = route_coverage(draft)
    requests = {}
    for operation in operations:
        task = partition_request(operation, coverage, draft["evidence"])
        if task:
            requests[operation["number"]] = task
    if not requests:
        return []
    history = draft.setdefault("route_review", {})
    try:
        answer = ask({"stage": "partition", "operations": requests})
    except MODEL_ERRORS:
        answer = {}
    history["proposal"] = answer
    if not isinstance(answer, dict):
        return []
    choices = answer.get("operations", answer)
    if not isinstance(choices, dict):
        return []
    for index, operation in enumerate(operations[:-1]):
        number = operation["number"]
        if number not in requests:
            continue
        next_id = f"{int(number) + 1:03}"
        if next_id >= operations[index + 1]["number"]:
            continue
        rows = partition(
            operation, requests[number], choices.get(number), next_id
        )
        if not rows:
            continue
        trial = [*operations[:index], *rows, *operations[index + 1 :]]
        updated = route_coverage({**draft, "operations": trial})
        if (
            set(updated["allowances"]["gaps"])
            - set(coverage["allowances"]["gaps"])
            or updated["modes"]["total"] != coverage["modes"]["total"]
            or updated["modes"]["complete"] < coverage["modes"]["complete"]
        ):
            continue
        history["before"] = deepcopy(operation)
        history["after"] = [row["number"] for row in rows]
        operations[:] = trial
        for surface in draft["surfaces"]:
            if surface["id"] in rows[1]["surface_ids"]:
                surface["operation_numbers"] = [
                    next_id if key == number else key
                    for key in surface["operation_numbers"]
                ]
        return [rows[1]]
    return []
