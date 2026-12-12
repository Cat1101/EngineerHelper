"""Bind reviewed table layouts to source cells. Never execute expressions."""

import math
import re
import unicodedata

from .parameters import document_input

DASH = str.maketrans({"⌀": "Ø", "∅": "Ø", "ø": "Ø", "×": "x"})


def designation(value):
    text = unicodedata.normalize("NFKC", str(value)).strip()
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"(?<!\w)М(?=\s*\d)", "M", text)
    text = re.sub(r"(?<=\d)\s*[xXхХ×]\s*(?=\d)", "x", text)
    text = text.translate(DASH)
    text = re.sub(r"(?<=\d)\.0+(?=\D|$)", "", text)
    return re.sub(r"\s+", "", text)


def as_number(raw):
    if isinstance(raw, bool):
        raise TypeError("Ожидалось число")
    result = float(str(raw).replace(",", "."))
    if not math.isfinite(result):
        raise ValueError("Недопустимое число")
    return result


def condition_matches(condition, value):
    if not isinstance(condition, dict):
        return designation(condition) == designation(value)
    if not set(condition) - {"unit"} or set(condition) - {
        "gt",
        "gte",
        "lt",
        "lte",
        "unit",
    }:
        raise ValueError("Неизвестный вид условия")
    if "unit" in condition:
        if (
            not isinstance(value, dict)
            or value.get("unit") != condition["unit"]
        ):
            return False
        value = value.get("value")
    number = as_number(value)
    comparisons = {
        "gt": lambda bound: number > bound,
        "gte": lambda bound: number >= bound,
        "lt": lambda bound: number < bound,
        "lte": lambda bound: number <= bound,
    }
    return all(
        compare(as_number(condition[key]))
        for key, compare in comparisons.items()
        if key in condition
    )


def applicability(row, conditions):
    missing = []
    rejected = []
    if row.get("review_required"):
        rejected.append("Нужна сверка OCR с оригиналом")
    if row.get("value") is None:
        rejected.append("В ячейке нет числового значения")
    if row.get("value") == 0 and not row.get("zero_reason"):
        rejected.append("Не обоснован ноль")
    for key, expected in row["conditions"].items():
        value = conditions.get(key)
        if value is None or value == "":
            missing.append(key)
            continue
        try:
            matched = condition_matches(expected, value)
        except (ValueError, TypeError):
            matched = False
        if not matched:
            rejected.append(
                f"{key} · не совпадают значение, диапазон или единицы"
            )
    for exception in row.get("exceptions", []):
        try:
            excluded = any(
                not condition_matches(value, conditions[key])
                for key, value in exception.items()
                if conditions.get(key) not in (None, "")
            )
        except (ValueError, TypeError):
            rejected.append("Невозможно проверить исключение таблицы")
            continue
        if excluded:
            continue
        unknown = [
            key for key in exception if conditions.get(key) in (None, "")
        ]
        if unknown:
            missing.extend(unknown)
        else:
            rejected.append("Применимо исключение таблицы")
    return {
        **row,
        "missing": sorted(set(missing)),
        "rejected": rejected,
        "applicable": not rejected and not missing,
    }


def bind_cell(source, spec, records):
    column = spec["column"]
    if (
        not isinstance(column, int)
        or column < 1
        or column > len(source["cells"])
    ):
        raise ValueError("Столбец вне исходной таблицы")
    cell = source["cells"][column - 1]
    if not cell.get("region"):
        raise ValueError("Нет адреса ячейки")
    if not all(
        spec.get(key)
        for key in ("table", "parameter", "unit", "reason", "conditions")
    ):
        raise ValueError("Не указаны условия или основание нормы")
    notes = spec.get("notes", [])
    headers = spec.get("headers", [])
    links = [source["key"], *headers, *notes]
    if any(key not in records for key in links):
        raise ValueError("Не найден заголовок или примечание")
    if not headers and not cell.get("headers"):
        raise ValueError("Нужна привязка шапки таблицы")
    content = cell
    title = " · ".join(
        [
            spec["table"],
            spec["parameter"],
            source["text"],
            spec["unit"],
            *(item["raw"] for item in cell.get("headers", [])),
            *(records[key]["text"] for key in headers + notes),
        ]
    )
    return {
        **{
            key: source[key]
            for key in ("sheet", "page", "printed_page", "file_index")
            if key in source
        },
        "type": "cell",
        "text": title,
        "table": spec["table"],
        "key": f"cell.{source['key']}.{column}.{spec['parameter']}",
        "parameter": spec["parameter"],
        "unit": spec["unit"],
        "raw": content["raw"],
        "value": content["value"],
        "cell_type": content["type"],
        "reason": spec["reason"],
        "zero_reason": spec.get("zero_reason", ""),
        "row": source["row"],
        "column": column,
        "region": cell["region"],
        "headers": cell.get("headers", []),
        "links": links,
        "conditions": spec["conditions"],
        "exceptions": spec.get("exceptions", []),
        "includes_additions": spec.get("includes_additions"),
        "notes": [records[key]["text"] for key in notes],
        "review_required": any(
            records[key].get("review_required") for key in links
        ),
    }


def with_cells(records, layout):
    if not layout:
        yield from records
        return
    by_key = {}
    for item in records:
        by_key[item["key"]] = item
        yield item
    for spec in layout:
        yield bind_cell(by_key[spec["source"]], spec, by_key)


def lookup_table(store, parameter, unit, conditions, *, limit=5, kinds=()):
    result = {"matches": [], "unknown": [], "rejected": []}
    with store.connect() as db:
        records = db.execute(
            """SELECT f.id FROM fragments f JOIN active a ON a.edition=f.edition
            JOIN editions e ON e.id=f.edition WHERE (e.access=? OR e.access=?)
            AND (e.external OR NOT ?) AND json_extract(f.payload,'$.type')='cell'
            AND json_extract(f.payload,'$.parameter')=? ORDER BY f.id""",
            (*store.filters(), parameter),
        )
        keys = [row["id"] for row in records]
    for key in keys:
        item = applicability(store.fragment(key), conditions)
        if kinds and item["metadata"]["kind"] not in kinds:
            continue
        if item["unit"] != unit:
            item["rejected"].append("Единица результата не совпадает")
            item["applicable"] = False
        group = (
            "rejected"
            if item["rejected"]
            else "unknown"
            if item["missing"]
            else "matches"
        )
        result[group].append(item)
    conflict = len({item["value"] for item in result["matches"]}) > 1
    if conflict:
        for item in result["matches"]:
            item["applicable"] = False
            item["rejected"].append("Конфликт применимых норм")
            result["rejected"].append(item)
        result["matches"] = []
    result["conflict"] = conflict
    result["matches"] = result["matches"][: max(0, min(5, limit))]
    return result


def choose_cell(store, parameter, scope, unit, proposal, offered, conditions):
    def read(key):
        current = lookup_table(store, parameter, unit, conditions)
        matches = {item["id"]: item for item in current["matches"]}
        if key not in matches:
            raise ValueError("Ячейка устарела, конфликтует или неприменима")
        return {**matches[key], "scope": scope}

    return document_input(parameter, scope, unit, proposal, offered, read)
