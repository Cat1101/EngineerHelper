"""Trace selected inputs separately from proposals and derived quantities."""

import math
from collections.abc import Mapping

ORIGINS = {"drawing", "document", "engineer", "model", "derived"}
MODES = {"sources", "assistant"}
LOCATION = (
    "document_id",
    "sha256",
    "table",
    "row",
    "column",
    "region",
    "raw",
    "unit",
    "notes",
)


def status_of(inputs):
    states = {item["status"] for item in inputs}
    if not states or "incomplete" in states:
        return "incomplete"
    return "estimate" if "estimate" in states else "calculated"


def parameter(
    name,
    scope,
    value,
    unit,
    origin,
    reason,
    *,
    evidence=(),
    depends=(),
    verify="",
    proposal=None,
    issues=(),
    zero_reason="",
    conditional=False,
):
    if origin not in ORIGINS or not scope or not unit or not name:
        raise ValueError("Не задано происхождение, имя, единица или область")
    problems = list(issues)
    if value is None or value == "":
        value = None
        problems.append("Нет значения")
    elif (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError("Требуется конечное число")
    elif value == 0 and not zero_reason.strip():
        problems.append("Нет основания для нуля")
    if not reason.strip():
        problems.append("Не задано основание")
    if origin in {"drawing", "document"} and not evidence:
        problems.append("Нет ссылки на источник")
    if origin == "derived" and not depends:
        problems.append("Нет исходных параметров")
    if origin == "model" or conditional:
        if not verify.strip():
            problems.append("Не указан способ проверки")
        status = "estimate"
    else:
        status = "calculated"
    return {
        "parameter": name,
        "scope": scope,
        "value": value,
        "unit": unit,
        "origin": origin,
        "proposal": proposal,
        "evidence_ids": list(evidence),
        "depends": list(depends),
        "affects": [],
        "status": "incomplete" if problems else status,
        "reason": reason,
        "verify": verify,
        "issues": problems,
        "zero_reason": zero_reason,
    }


def document_input(name, scope, unit, proposal, candidates, read_cell):
    """Use only IDs offered by this search. Reopen the trusted revision."""
    key = proposal.get("evidence_id")
    if not isinstance(key, str) or key not in candidates:
        raise ValueError("Ссылка вне выдачи")
    cell = read_cell(key)
    if not isinstance(cell, Mapping) or cell.get("id") != key:
        raise ValueError("Исходная ячейка не найдена")
    if (
        any(field not in cell for field in LOCATION)
        or not (cell.get("page") or cell.get("sheet"))
        or not all(cell[field] for field in LOCATION if field != "notes")
        or cell["unit"] != unit
        or cell.get("parameter") != name
        or cell.get("scope") != scope
        or cell.get("applicable") is not True
    ):
        raise ValueError("Не совпадают условия ячейки или её адрес неполон")
    result = parameter(
        name,
        scope,
        cell["value"],
        unit,
        "document",
        cell["reason"],
        evidence=[key],
        proposal=proposal,
        zero_reason=cell.get("zero_reason", ""),
    )
    result["source"] = dict(cell)
    return result


def derive(graph, key, value, unit, formula, dependencies, issues=()):
    inputs = [graph[name] for name in dependencies]
    item = parameter(
        key,
        "operation",
        value,
        unit,
        "derived",
        formula,
        depends=dependencies,
        issues=issues,
        zero_reason=formula,
    )
    for source in inputs:
        source["affects"].append(key)
    item["status"] = status_of([*inputs, item])
    graph[key] = item


def permitted(item, mode):
    if mode not in MODES:
        raise ValueError("Неизвестный режим расчёта")
    return item["status"] == "calculated" or (
        mode == "assistant" and item["status"] == "estimate"
    )


def compare_scenarios(scenarios):
    """Keep attained extrema with their entire compatible set of inputs."""
    main = scenarios["main"]
    result = {"main": main}
    if not main.get("basis") or not main.get("work_id"):
        return result
    for name, compare in (("minimum", min), ("maximum", max)):
        candidate = scenarios.get(name)
        if not candidate or not candidate.get("basis"):
            continue
        if any(
            candidate.get(key) != main.get(key)
            for key in ("work_id", "method", "unit", "batch_size")
        ):
            continue
        values = [item.get("value") for item in (main, candidate)]
        if any(value is None for value in values) or candidate[
            "value"
        ] != compare(values):
            continue
        if not all(
            item.get("status") in {"calculated", "estimate"}
            for item in (candidate, main)
        ):
            continue
        result[name] = candidate
    return result
