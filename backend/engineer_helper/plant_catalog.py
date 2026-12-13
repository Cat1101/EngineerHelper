import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from io import BytesIO

from .thread_labels import THREAD, normalize_thread_text, thread_callout

TOOL_THREAD = re.compile(
    rf"(?<![\w.]){THREAD}(?:[ -]+(?P<tolerance>\d{{1,2}}h))?"
    r"(?!\w|\.\d|\s*x\s*\d)"
)
INVENTORY_HEADER = (
    "Номенклатура, Базовая единица измерения",
    "Конечный остаток",
)


def resource_id(kind, *evidence):
    data = json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode()
    return f"{kind}-{sha256(data).hexdigest()[:20]}"


@dataclass(frozen=True)
class Catalog:
    machines: tuple | None = None
    tools: tuple | None = None
    inventory: tuple | None = None

    @classmethod
    def from_paths(cls, machine_path, inventory_path):
        machines = read_machines(machine_path) if machine_path else None
        if inventory_path is None:
            return cls(machines)
        inventory = inventory_rows(inventory_path)
        return cls(machines, inventory_taps(inventory), inventory)

    def find_inventory(self, query, *, thread=None, limit=6):
        requested = re.search(
            r"(?<!\w)[MМ]\s*\d{1,3}(?:\s*[xх×]\s*\d+(?:[,.]\d+)?)?(?:\s*-\s*\d+[HН])?(?!\w)",
            query,
            re.IGNORECASE,
        )
        if requested and (thread or "метчик" in query.casefold()):
            code = thread_callout(re.sub(r"\s+", "", requested[0]).upper())
            if code:
                merged = dict(thread or code)
                for key in ("diameter_mm", "pitch_mm", "tolerance"):
                    if code[key] is None:
                        continue
                    if merged[key] is not None and merged[key] != code[key]:
                        return []
                    merged[key] = code[key]
                thread = merged
                query = (
                    query[: requested.start()] + " " + query[requested.end() :]
                )
        tokens = inventory_tokens(query)
        if not tokens and thread is None:
            return []
        matches = []
        for item in self.inventory or ():
            if not tokens.issubset(inventory_tokens(item["name"])):
                continue
            if thread is not None:
                tap = tap_record(
                    item["name"], item["quantity"], item["source"]
                )
                if tap is None or any(
                    thread[key] is not None
                    and tap["thread"][key] != thread[key]
                    for key in tap["thread"]
                ):
                    continue
                item = {**item, "thread": tap["thread"]}
            matches.append(item)
        matches.sort(
            key=lambda item: (item["quantity"] <= 0, item["source"]["row"])
        )
        return matches[:limit]

    def find_machines(self, operation):
        return [
            item
            for item in self.machines or ()
            if operation in item["operations"]
        ]

    def find_taps(self, thread):
        matches = []
        for item in self.tools or ():
            tool = item["thread"]
            if tool["diameter_mm"] != thread["diameter_mm"]:
                continue
            pitch, tool_pitch = thread["pitch_mm"], tool["pitch_mm"]
            if (
                pitch is not None
                and tool_pitch is not None
                and pitch != tool_pitch
            ):
                continue
            tolerance, tool_tolerance = thread["tolerance"], tool["tolerance"]
            if tolerance and tool_tolerance and tolerance != tool_tolerance:
                continue
            checks = [
                "Применимость к материалу и его состоянию",
                "Хвостовик и оснастка",
            ]
            if pitch is None or tool_pitch is None:
                checks.append("Шаг по документации")
            if not tolerance or not tool_tolerance:
                checks.append("Допуск резьбы по документации")
            matches.append({**item, "checks": checks})
        return sorted(
            matches,
            key=lambda item: (
                item["status"] != "listed_in_stock",
                len(item["checks"]),
                item["source"]["row"],
            ),
        )[:20]


def read_machines(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list):
        raise TypeError("Каталог станков должен быть списком.")
    machines = []
    seen = set()
    inventory_numbers = set()
    for row in data:
        if not isinstance(row, dict):
            raise TypeError("Каждая запись станка должна быть объектом.")
        name, shop, document = (
            row.get(key) for key in ("model", "shop", "document")
        )
        page = row.get("page")
        operations = row.get("operations")
        evidence = row.get("evidence")
        if (
            not all(
                isinstance(value, str) and value.strip()
                for value in (name, shop, document, evidence)
            )
            or type(page) is not int
            or page < 1
            or not isinstance(operations, list)
            or not operations
            or not all(
                isinstance(value, str) and value.strip()
                for value in operations
            )
        ):
            raise ValueError(
                "У станка нужны модель, участок, документ, страница, основание и операции."
            )
        key = (shop.strip().casefold(), name.strip().casefold())
        inventory_number = row.get("inventory_number", "")
        if not isinstance(inventory_number, str):
            raise ValueError("Инвентарный номер должен быть строкой.")
        inventory_number = inventory_number.strip()
        if inventory_number:
            if inventory_number.casefold() in inventory_numbers:
                raise ValueError("Повтор инвентарного номера станка.")
            inventory_numbers.add(inventory_number.casefold())
        key += (inventory_number.casefold(),)
        if key in seen:
            raise ValueError(f"Повтор модели {name} на участке {shop}.")
        seen.add(key)
        machines.append(
            {
                "id": resource_id(
                    "machine",
                    name,
                    shop,
                    document,
                    page,
                    operations,
                    evidence,
                    *([inventory_number] if inventory_number else []),
                ),
                **(
                    {"inventory_number": inventory_number}
                    if inventory_number
                    else {}
                ),
                "model": name.strip(),
                "shop": shop.strip(),
                "operations": operations,
                "evidence": evidence.strip(),
                "source": {"document": document.strip(), "page": page},
                "status": "needs_review",
            }
        )
    return tuple(machines)


def tap_record(name, quantity, source):
    if not isinstance(name, str) or not re.match(
        r"^метчик\b", name, re.IGNORECASE
    ):
        return None
    if not isinstance(quantity, (int, float)) or not math.isfinite(quantity):
        return None
    if type(quantity) is bool:
        return None
    threads = list(TOOL_THREAD.finditer(normalize_thread_text(name)))
    if len(threads) != 1:
        return None
    match = threads[0]
    return {
        "id": resource_id("tap", name, quantity, source),
        "name": name,
        "quantity": quantity,
        "unit": inventory_unit(name),
        "thread": {
            "diameter_mm": int(match["diameter"]),
            "pitch_mm": float(match["pitch"]) if match["pitch"] else None,
            "tolerance": match["tolerance"].upper()
            if match["tolerance"]
            else None,
        },
        "forming": bool(
            re.search(r"бесструж|раскат|формующ", name, re.IGNORECASE)
        ),
        "status": "listed_in_stock" if quantity > 0 else "no_stock",
        "source": source,
    }


def inventory_unit(name):
    unit = re.search(r",\s*([а-яёa-z.]+)\s*$", name, re.IGNORECASE)
    return unit[1] if unit else ""


def inventory_tokens(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    text = re.sub(r"\bм(?=\d)", "m", text)
    text = re.sub(r"(?<=\d)[х×](?=\d)", "x", text)
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"\bшлиц(?:евые|евой|евая|евых|ев|ы)?\b", "шлиц", text)
    text = re.sub(r"\bфрез(?:ы|у|ой)\b", "фреза", text)
    text = re.sub(r"\bметчик(?:и|а|ов)\b", "метчик", text)
    tokens = re.findall(r"[^\W_]+(?:[./-]\d+)*", text)
    return {
        token.rstrip("0").rstrip(".")
        if re.fullmatch(r"\d+\.\d+", token)
        else token
        for token in tokens
    }


def inventory_rows(path):
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise ValueError(
            "Для XLSX установите engineer-helper[plant-catalog]."
        ) from error
    data = path.read_bytes()
    file_id = sha256(data).hexdigest()
    workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        rows = sheet.iter_rows(max_col=2, values_only=True)
        date = None
        warehouse = None
        header_seen = False
        items = []
        for row_number, (name, quantity) in enumerate(rows, 1):
            if not header_seen:
                if isinstance(name, str) and name.startswith("Период:"):
                    dates = re.findall(r"\b\d{2}\.\d{2}\.\d{4}\b", name)
                    if dates:
                        date = (
                            datetime.strptime(dates[-1], "%d.%m.%Y")
                            .date()
                            .isoformat()
                        )
                header_seen = (name, quantity) == INVENTORY_HEADER
                continue
            if isinstance(name, str) and name.startswith("Склад "):
                warehouse = name.strip()
                continue
            source = {
                "document": path.name,
                "file_id": file_id,
                "sheet": sheet.title,
                "row": row_number,
                "date": date,
                "warehouse": warehouse,
            }
            if (
                warehouse
                and isinstance(name, str)
                and name.strip()
                and type(quantity) in (int, float)
                and math.isfinite(quantity)
                and not name.strip().casefold().startswith("итого")
            ):
                items.append(
                    {
                        "name": name,
                        "quantity": quantity,
                        "unit": inventory_unit(name),
                        "source": source,
                    }
                )
        if not header_seen or not date or not warehouse:
            raise ValueError(
                "В ведомости нужны заголовки остатков, дата и склад."
            )
        return tuple(items)
    finally:
        workbook.close()


def inventory_taps(items):
    return tuple(
        tap
        for item in items
        if (tap := tap_record(item["name"], item["quantity"], item["source"]))
    )


def read_inventory(path):
    return inventory_taps(inventory_rows(path))


def operation_resources(dimension, catalog):
    raw = dimension["raw"]
    thread = thread_callout(raw)
    if not thread:
        raise ValueError(
            "Выберите подпись внутренней резьбы, например «7 отв. M5-6Н»."
        )
    return {
        "raw": raw,
        "feature": dimension["feature"],
        "region": dimension["region"],
        "thread": thread,
        "machines": catalog.find_machines("drilling"),
        "tools": catalog.find_taps(thread),
        "sources_loaded": {
            "machines": catalog.machines is not None,
            "tools": catalog.tools is not None,
        },
        "checks": [
            "Глубина и тип отверстия по выбранному виду",
            "Установ, доступ к отверстиям и способ получения резьбы",
            "Наладка и нормы времени по принятой методике",
        ],
    }
