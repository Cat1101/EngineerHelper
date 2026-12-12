"""Keep route findings traceable to the current drawing and process run."""

from .plant_resources import check_text
from .surfaces import known_ids

MACHINING = {
    "turning",
    "milling",
    "drilling",
    "boring",
    "threading",
    "splines",
    "grinding",
    "fitting",
}


def review_decisions(changes, variant):
    if not changes or not changes.get("decisions"):
        return []
    if changes.get("variant") != (variant.id if variant else ""):
        raise ValueError("Решения относятся к другому исполнению.")
    rows = changes["decisions"]
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError("Проверьте список решений технолога.")
    result = []
    for row in rows:
        if not isinstance(row, dict) or not {"issue", "note"} <= row.keys():
            raise ValueError("Проверьте запись решения технолога.")
        issue = check_text(row.get("issue"), 600)
        note = check_text(row.get("note"), 600)
        if not issue or not note:
            raise ValueError("Для решения нужны замечание и комментарий.")
        result.append({"issue": issue, "note": note})
    return result


def route_gaps(surfaces, operations):
    gaps = []
    by_number = {op["number"]: op for op in operations}
    for surface in surfaces:
        numbers = surface["operation_numbers"]
        kinds = {
            by_number[number]["kind"]
            for number in numbers
            if not by_number[number].get("hold")
        }
        missing = []
        if not kinds.intersection(MACHINING):
            missing.append("обработка")
        if "inspection" not in kinds:
            missing.append("контроль")
        if missing:
            gaps.append(
                {
                    "kind": "coverage",
                    "title": f"{surface['id']} · Не подтверждены этапы — {', '.join(missing)}",
                    "impact": "Проверьте назначение выноски и привязку переходов. Операции на согласовании не засчитаны.",
                    "drawing_refs": list(
                        dict.fromkeys(
                            surface["dimension_refs"]
                            + surface["requirement_refs"]
                        )
                    ),
                    "surface_ids": [surface["id"]],
                    "operation_numbers": numbers,
                    "source": "route",
                }
            )
    return gaps


def drawing_findings(answer, evidence, surfaces, operations, variant):
    raw = answer.get("findings") if isinstance(answer, dict) else None
    if not isinstance(raw, list):
        raise TypeError("Нет результата проверки маршрута.")
    ids = {row["id"] for row in surfaces}
    numbers = {row["number"] for row in operations}
    results = []
    incomplete = False
    for row in raw:
        if not isinstance(row, dict):
            incomplete = True
            continue
        kind = row.get("kind")
        title = check_text(row.get("title"), 600)
        impact = check_text(row.get("impact"), 600)
        refs = known_ids(row.get("drawing_refs"), evidence, limit=12)
        if (
            kind not in ("conflict", "coverage", "requirement")
            or not title
            or not impact
            or not refs
            or (variant and variant.conflicts(title + " " + impact))
        ):
            incomplete = True
            continue
        if kind == "conflict" and len(refs) < 2:
            incomplete = True
        results.append(
            {
                "kind": kind,
                "title": title,
                "impact": impact,
                "drawing_refs": refs,
                "surface_ids": known_ids(
                    row.get("surface_ids"), ids, len(ids)
                ),
                "operation_numbers": known_ids(
                    row.get("operation_numbers"), numbers, len(numbers)
                ),
                "source": "qwen",
            }
        )
    return results, incomplete
