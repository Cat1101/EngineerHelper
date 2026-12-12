import re

from .drawing_variants import overlaps


def manual_box(record, size):
    box = record.get("box")
    if box is None:
        return None
    if (
        not isinstance(box, list)
        or len(box) != 4
        or not all(type(edge) in (float, int) for edge in box)
        or not 0 <= box[0] < box[2] <= size[0]
        or not 0 <= box[1] < box[3] <= size[1]
    ):
        raise ValueError("Проверьте границы ручной привязки.")
    return box


def engineer_record(record):
    item = {}
    for field in ("section", "raw", "kind", "feature", "form", "cast_mass_kg"):
        if field in record:
            value = record[field]
            if not isinstance(value, str) or len(value) > 2000:
                raise ValueError("Проверьте значение в правках инженера.")
            item[field] = value.strip()
    if not item.get("raw") or not item.get("section"):
        raise ValueError("Укажите раздел и значение ручной правки.")
    if "deviations" in record:
        rows = record["deviations"]
        if not isinstance(rows, dict) or not all(
            isinstance(value, str) and len(value) <= 64
            for value in rows.values()
        ):
            raise ValueError("Проверьте отклонения размера.")
        item["deviations"] = {
            key: rows.get(key, "") for key in ("upper", "lower")
        }
    return item


def scoped_changes(changes, native, size, masks):
    if changes is None:
        return {}, {}
    removed = changes.get("removed")
    records = changes.get("records")
    if not all(
        isinstance(group, list) and all(isinstance(row, dict) for row in group)
        for group in (removed, records)
    ):
        raise ValueError("Проверьте список правок инженера.")

    def hidden(box):
        return box and any(overlaps(box, mask) for mask in masks)

    originals = {
        item["region"]: item["raw"] for item in native["card"]["dimensions"]
    }
    suppressed = {}
    for row in removed:
        key = row.get("region")
        if (
            not isinstance(key, str)
            or key not in originals
            or originals[key] != row.get("raw")
        ):
            raise ValueError(
                "Изменился разбор PDF. Откройте актуальную редакцию листа."
            )
        suppressed[key] = native["regions"][key]["box"]

    updates = {}
    for index, row in enumerate(records, 1):
        key = row.get("region") or f"engineer{index}"
        origin = row.get("original_region") or key
        if (
            not isinstance(key, str)
            or not isinstance(origin, str)
            or key in updates
        ):
            raise ValueError("Проверьте идентификатор ручной правки.")
        if key not in suppressed and not re.fullmatch(
            r"manual-[\w-]+|engineer\d+", key
        ):
            raise ValueError("Неизвестная область правки.")
        box = suppressed.get(key) or manual_box(row, size)
        if hidden(box) or hidden(suppressed.get(origin)):
            continue
        record = engineer_record(row)
        updates[key] = {
            "label": record.pop("raw"),
            "status": "extracted",
            "source": "engineer",
            "box": box,
            **record,
        }
    return {
        key: box for key, box in suppressed.items() if not hidden(box)
    }, updates
