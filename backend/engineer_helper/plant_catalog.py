import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime

THREAD = r"m(?P<diameter>[1-9]\d{0,2})(?:\s*x\s*(?P<pitch>\d+(?:\.\d+)?))?"
CALLOUT = re.compile(
    rf"(?:(?P<count>[1-9]\d{{0,3}})\s*отв\.?\s*)?{THREAD}"
    r"(?:\s*[- ]\s*(?P<tolerance>\d{1,2}h))?"
    r"(?:\s*[-.]?\s*(?P<suffix_count>[1-9]\d{0,3})\s*отв\.?)?"
)
TOOL_THREAD = re.compile(
    rf"(?<![\w.]){THREAD}(?:[ -]+(?P<tolerance>\d{{1,2}}h))?"
    r"(?!\w|\.\d|\s*x\s*\d)"
)
INVENTORY_HEADER = (
    "Номенклатура, Базовая единица измерения",
    "Конечный остаток",
)


def normalize(text):
    return (
        unicodedata.normalize("NFKC", text)
        .casefold()
        .translate(str.maketrans("мхн×,−–—", "mxhx.---"))
    )


def thread_callout(raw):
    if re.search(r"\d[hн]\b", raw):
        return None
    match = CALLOUT.fullmatch(normalize(raw).strip())
    if not match or (match["count"] and match["suffix_count"]):
        return None
    count = match["count"] or match["suffix_count"]
    return {
        "diameter_mm": int(match["diameter"]),
        "pitch_mm": float(match["pitch"]) if match["pitch"] else None,
        "tolerance": match["tolerance"].upper()
        if match["tolerance"]
        else None,
        "count": int(count) if count else None,
    }


@dataclass(frozen=True)
class Catalog:
    machines: tuple | None = None
    tools: tuple | None = None

    @classmethod
    def from_paths(cls, machine_path, inventory_path):
        return cls(
            read_machines(machine_path) if machine_path else None,
            read_inventory(inventory_path) if inventory_path else None,
        )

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
        if key in seen:
            raise ValueError(f"Повтор модели {name} на участке {shop}.")
        seen.add(key)
        machines.append(
            {
                "id": f"machine-{len(machines) + 1}",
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
    threads = list(TOOL_THREAD.finditer(normalize(name)))
    if len(threads) != 1:
        return None
    match = threads[0]
    unit = re.search(r",\s*([а-яёa-z.]+)\s*$", name, re.IGNORECASE)
    return {
        "id": f"tap-{source['row']}",
        "name": name,
        "quantity": quantity,
        "unit": unit[1] if unit else "",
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


def read_inventory(path):
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise ValueError(
            "Для XLSX установите engineer-helper[plant-catalog]."
        ) from error
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        rows = sheet.iter_rows(max_col=2, values_only=True)
        date = None
        warehouse = None
        header_seen = False
        tools = []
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
            source = {
                "document": path.name,
                "sheet": sheet.title,
                "row": row_number,
                "date": date,
                "warehouse": warehouse,
            }
            if item := tap_record(name, quantity, source):
                tools.append(item)
        if not header_seen or not date or not warehouse:
            raise ValueError(
                "В ведомости нужны заголовки остатков, дата и склад."
            )
        return tuple(tools)
    finally:
        workbook.close()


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
