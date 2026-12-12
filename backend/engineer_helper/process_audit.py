"""Keep route findings traceable to the current drawing and process run."""

import re
from collections import defaultdict

from .pdf_dimensions import NUMBER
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

GROUP = re.compile(
    r"(?<![\d.,])(?:(?P<count>\d{1,4})(?:-ми)?\s*)?"
    r"(?P<kind>сфер[аы]?|отв\.?|отверсти[еяй])\s*"
    rf"(?P<spec>[⌀Ø∅]\s*{NUMBER}(?:\s*[a-zа-я]{{1,2}}\d{{1,2}})?)",
    re.IGNORECASE,
)


def group_mentions(evidence):
    """Compare explicit groups with requirements, never sum separate leaders."""
    for key, item in evidence.items():
        if item["status"] == "zone":
            continue
        text = item["label"]
        refs = [key]
        if (
            item.get("section") == "annotation"
            and re.fullmatch(r"text\d+", key)
            and re.search(
                r"\d+(?:-ми)?\s*(?:сфер[аы]?|отв\.?|отверсти[еяй])\s*$",
                text,
                re.IGNORECASE,
            )
        ):
            next_key = f"text{int(key[4:]) + 1}"
            following = evidence.get(next_key)
            if following and following.get("box") and item.get("box"):
                left, top, _, bottom = item["box"]
                x, y = following["box"][:2]
                height = bottom - top
                if abs(x - left) <= height and top < y <= bottom + height:
                    text += " " + following["label"]
                    refs.append(next_key)
        for match in GROUP.finditer(text):
            kind = (
                "сфер"
                if match["kind"].casefold().startswith("сфер")
                else "отверстий"
            )
            spec = re.sub(r"\s+", "", match["spec"]).translate(
                str.maketrans("Ø∅НнКк.", "⌀⌀HhKk,")
            )
            note = item.get("section") == "requirements" or bool(
                text[: match.start()].strip()
                or re.search(r"[а-я]", text[match.end() :], re.IGNORECASE)
            )
            yield (kind, spec), match["count"], note, refs


def group_conflicts(evidence, surfaces):
    groups = defaultdict(list)
    for group, count, note, refs in group_mentions(evidence):
        groups[group].append((count, note, refs))
    for (kind, spec), rows in groups.items():
        drawing = {count for count, note, _ in rows if count and not note}
        required = {count for count, note, _ in rows if count and note}
        if not drawing or not required or len(drawing | required) < 2:
            continue
        refs = list(dict.fromkeys(key for _, _, keys in rows for key in keys))
        related = [
            surface
            for surface in surfaces
            if set(refs).intersection(surface["dimension_refs"])
        ]
        title = (
            f"Уточнить количество {kind} {spec}. "
            f"На виде — {', '.join(sorted(drawing))}, "
            f"в требованиях — {', '.join(sorted(required))}."
        )
        if any(not count and not note for count, note, _ in rows):
            title += " Есть отдельная выноска."
        yield {
            "kind": "conflict",
            "title": title,
            "impact": "Уточните состав группы до обработки и контроля. Сверьте применимость требований к каждой выноске.",
            "drawing_refs": refs,
            "surface_ids": [surface["id"] for surface in related],
            "operation_numbers": sorted(
                {
                    number
                    for surface in related
                    for number in surface["operation_numbers"]
                }
            ),
            "source": "drawing",
        }


def resource_assessment(operation, proposal, *, equipment, inventory):
    """Keep candidate and alternative citations within this operation."""
    selected = set(operation["machines"] + operation["tools"])
    remaining = {
        row["id"] for row in operation["sources"] if row["id"] not in selected
    }
    alternatives = known_ids(proposal.get("alternatives"), remaining, 4)
    shop = check_text(proposal.get("shop"), 350)
    tooling = check_text(proposal.get("tooling"), 350)
    limits = check_text(proposal.get("limits"), 450)
    actions = []
    if not equipment:
        actions.append("Подключить перечень оборудования.")
    if not inventory:
        actions.append("Подключить складскую ведомость.")
    if proposal.get("purchase") is True and inventory:
        actions.append("Оценить закупку инструмента или оснастки.")
    if proposal.get("cooperation") is True and equipment:
        actions.append("Проверить возможность кооперации.")
    if not operation["machines"] and operation["kind"] in MACHINING:
        actions.append("Подобрать станок и согласовать участок.")
    if not operation["tools"] and operation["kind"] in MACHINING:
        actions.append("Уточнить наличие подходящего инструмента.")
    return {
        "status": "candidate" if selected else "needs_review",
        "shop": shop
        if operation["machines"] and shop
        else "Участок не подтверждён.",
        "tooling": tooling or "Проверить оснастку и базирование.",
        "limits": limits or "Сверить ограничения по паспорту оборудования.",
        "alternatives": alternatives,
        "actions": actions,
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


def route_gaps(surfaces, operations, *, nitriding_numbers=()):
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
        missing_layer = surface.get("nitriding_refs") and not any(
            number in nitriding_numbers and not by_number[number].get("hold")
            for number in numbers
        )
        if missing_layer:
            missing.append("азотирование")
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
