import re

from .plant_catalog import operation_resources
from .time_readiness import TIME_FIELDS, time_readiness

PREPARATION = {
    "drill": "Просверлить отверстия под выбранный способ получения резьбы",
    "existing": "Проверить подготовленные отверстия",
}
THREADING = {
    "cut": "Нарезать резьбу режущим метчиком",
    "form": "Сформировать резьбу бесстружечным метчиком",
}
TEXT_FIELDS = (
    "scope",
    "hole",
    "setup",
    "resource_evidence",
    "note",
    "count",
    "preparation",
    "threading",
    "machine",
    "tool",
    *TIME_FIELDS,
)


def draft_fields(values):
    if not isinstance(values, dict):
        raise ValueError("Ожидаются поля черновика операции.")
    fields = {}
    for key in TEXT_FIELDS:
        value = values.get(key, "")
        if not isinstance(value, str) or len(value) > 500:
            raise ValueError(
                "Текст поля должен содержать не более 500 символов."
            )
        fields[key] = value.strip()
    if not isinstance(values.get("confirm", False), bool):
        raise ValueError("Проверьте отметку о подтверждении.")
    if fields["preparation"] and fields["preparation"] not in PREPARATION:
        raise ValueError("Выберите способ подготовки отверстий из списка.")
    if fields["threading"] and fields["threading"] not in THREADING:
        raise ValueError("Выберите способ получения резьбы из списка.")
    return fields


def repetitions(printed_count, entered_count):
    if entered_count and not re.fullmatch(r"[1-9][0-9]{0,3}", entered_count):
        raise ValueError("Укажите целое количество отверстий от 1 до 9999.")
    count = int(entered_count) if entered_count else printed_count
    if printed_count and printed_count != count:
        raise ValueError(
            "Количество расходится с подписью. Сначала исправьте её в карточке чертежа."
        )
    return count


def select_resource(candidates, identity, label):
    if not identity:
        return None
    for candidate in candidates:
        if candidate["id"] == identity:
            return candidate
    raise ValueError(
        f"{label} отсутствует среди кандидатов. Повторите подбор."
    )


def required_checks(fields, count, machine, tool):
    missing = [
        label
        for value, label in (
            (fields["scope"], "Исполнение и вид на листе"),
            (count, "Число обрабатываемых отверстий"),
            (fields["hole"], "Тип и глубина отверстия"),
            (fields["setup"], "Установ и доступ к отверстиям"),
            (fields["preparation"], "Переход подготовки отверстий"),
            (fields["threading"], "Способ получения резьбы"),
            (machine, "Станок"),
            (tool, "Метчик"),
            (
                fields["resource_evidence"],
                "Основание выбора станка и инструмента",
            ),
        )
        if not value
    ]
    if tool and tool["status"] == "no_stock":
        missing.append("Метчик с положительным остатком в ведомости")
    return missing


def create_draft(dimension, catalog, values, *, reviewer):
    fields = draft_fields(values)
    fields["author"] = reviewer["display_name"][:120]
    resources = operation_resources(dimension, catalog)
    thread = resources["thread"]
    count = repetitions(thread["count"], fields["count"])
    machine = select_resource(
        resources["machines"], fields["machine"], "Станок"
    )
    tool = select_resource(resources["tools"], fields["tool"], "Метчик")
    if tool and tool["forming"] and fields["threading"] == "cut":
        raise ValueError("В ведомости этот метчик указан как бесстружечный.")
    missing = required_checks(fields, count, machine, tool)
    confirmed = values.get("confirm", False)
    if confirmed and missing:
        raise ValueError(f"Для подтверждения заполните: {', '.join(missing)}.")
    transitions = [
        {"name": name, "count": count, "source": "engineer"}
        for name in (
            PREPARATION.get(fields["preparation"]),
            THREADING.get(fields["threading"]),
        )
        if name
    ]
    transitions.append(
        {
            "name": "Проконтролировать резьбу и сверить расположение отверстий",
            "count": count,
            "source": "checklist",
        }
    )
    return {
        "status": "confirmed" if confirmed else "draft",
        **({"reviewer": reviewer} if confirmed else {}),
        "dimension": {
            key: resources[key] for key in ("raw", "feature", "region")
        },
        "fields": fields,
        "thread": {**thread, "count": count},
        "machine": machine,
        "tool": tool,
        "transitions": transitions,
        "missing": missing,
        "time_readiness": time_readiness(fields, confirmed),
    }
