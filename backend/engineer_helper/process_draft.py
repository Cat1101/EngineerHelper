import json
import os
import re
from functools import lru_cache
from pathlib import Path

import pdfplumber
from PIL import Image

from .plant_resources import MODEL_ERRORS, check_text, find_sources
from .qwen import QwenClient, parse_response
from .thread_labels import normalize_thread_text, thread_callout
from .vision import encode_image

MAX_OPERATIONS = 18
KINDS = {
    "blank": ("Заготовительная", "ленточнопильн"),
    "turning": ("Токарная", "токарн винторезн"),
    "milling": ("Фрезерная", "вертикально фрезерн"),
    "drilling": ("Сверлильная", "вертикально сверлил"),
    "boring": ("Расточная", "расточн"),
    "threading": ("Резьбонарезная", "сверлильн"),
    "splines": ("Обработка шлицев", "шлицев"),
    "fitting": ("Доводочная", "доводочн"),
    "heat_treatment": ("Термическая", "термическ"),
    "grinding": ("Шлифовальная", "круглошлифовальн"),
    "deburring": ("Слесарная", ""),
    "marking": ("Маркировочная", "маркиров"),
    "inspection": ("Контрольная", "измерительн"),
    "other": ("Уточнить тип операции", ""),
}
RESOURCE_TOOLS = {"search_equipment", "search_warehouse"}
LAYER_LIMIT = re.compile(
    r"\b(hv|h)\s*([<>≤≥=]=?)\s*(\d+(?:[,.]\d+)?)", re.IGNORECASE
)
SURFACE_REMOVAL = {
    "turning",
    "milling",
    "drilling",
    "boring",
    "splines",
    "grinding",
    "fitting",
}


class ProcessUnavailable(RuntimeError):
    pass


@lru_cache(maxsize=1)
def process_skill():
    path = Path(__file__).parent / "skills/process-draft/SKILL.md"
    return path.read_text(encoding="utf-8")


def sheet_text(path, page):
    with pdfplumber.open(path) as document:
        text = document.pages[page - 1].extract_text() or ""
    lines = dict.fromkeys(
        line.strip() for line in text.splitlines() if line.strip()
    )
    compact = "\n".join(lines).replace("\uf0c7", "⌀").replace("\uf0c6", "⌀")
    if len(compact) <= 4600:
        return compact
    return compact[:1500] + "\n…\n" + compact[-3000:]


def sheet_inputs(raster, native, page):
    evidence = {}
    candidates = native["card"]["dimensions"]
    ordered = sorted(
        candidates, key=lambda item: item["text_status"] != "extracted"
    )
    for item in ordered[:180]:
        key = item["region"]
        evidence[key] = {
            "label": item["raw"],
            "box": native["regions"][key]["box"],
            "status": item["text_status"],
        }

    with Image.open(raster) as image:
        width, height = image.size
        visuals = [
            {"type": "text", "text": "Общий вид листа"},
            encode_image(image, max_side=3000, png=True),
        ]
        zones = (
            ("Верхняя левая часть", (0, 0, 0.60, 0.60)),
            ("Верхняя правая часть", (0.48, 0, 1, 0.60)),
            ("Нижняя левая часть", (0, 0.48, 0.60, 1)),
            ("Нижняя правая часть", (0.48, 0.48, 1, 1)),
        )
        for index, (label, limits) in enumerate(zones, 1):
            key = f"sheet{index}"
            dimensions = (width, height, width, height)
            box = [
                round(edge * size) for edge, size in zip(limits, dimensions)
            ]
            evidence[key] = {"label": label, "box": box, "status": "zone"}
            visuals.extend(
                [
                    {"type": "text", "text": f"{key} · {label}"},
                    encode_image(image.crop(box), max_side=1600, png=True),
                ]
            )

    return (
        evidence,
        {
            "stage": "plan",
            "page": page,
            "sheet_text": sheet_text(raster.with_suffix(".pdf"), page),
            "drawing_evidence": {
                key: {
                    "label": item["label"],
                    "status": item["status"],
                    "box": item["box"],
                }
                for key, item in evidence.items()
            },
            "allowed_operations": {
                key: title for key, (title, _) in KINDS.items()
            },
        },
        visuals,
    )


def text_list(value, limit=4):
    if not isinstance(value, list):
        return []
    return list(
        dict.fromkeys(
            text for item in value[:limit] if (text := check_text(item, 350))
        )
    )


def known_ids(values, allowed, limit=6):
    if not isinstance(values, list):
        return []
    return list(
        dict.fromkeys(
            key
            for key in values[:limit]
            if isinstance(key, str) and key in allowed
        )
    )


def thread_references(action, evidence):
    nominal = set(
        re.findall(r"\bm([1-9]\d{0,2})(?!\d)", normalize_thread_text(action))
    )
    verified = {}
    for key, item in evidence.items():
        if item["status"] != "extracted":
            continue
        thread = thread_callout(item["label"])
        if thread and str(thread["diameter_mm"]) in nominal:
            code = (
                thread["diameter_mm"],
                thread["pitch_mm"],
                thread["tolerance"],
            )
            verified.setdefault(code, key)
    return list(verified.values())


def searches_for(operation, kind, evidence):
    searches = []
    entries = operation.get("searches")
    for entry in entries[:5] if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            continue
        tool = entry.get("tool")
        query = check_text(entry.get("query"), 120)
        if (
            not isinstance(tool, str)
            or tool not in RESOURCE_TOOLS
            or not query
        ):
            continue
        ref = entry.get("thread_ref")
        thread = None
        if ref is not None:
            if (
                not isinstance(ref, str)
                or ref not in evidence
                or tool != "search_warehouse"
            ):
                continue
            label = evidence[ref]
            thread = (
                thread_callout(label["label"])
                if label["status"] == "extracted"
                else None
            )
            if thread is None:
                continue
        if (
            kind == "threading"
            and tool == "search_warehouse"
            and "метчик" in query.casefold()
            and thread is None
        ):
            continue
        request = (tool, query, thread)
        if request not in searches:
            searches.append(request)
    default = ("search_equipment", KINDS[kind][1], None)
    if default[1] and default not in searches:
        searches.append(default)
    if kind == "threading":
        for key in known_ids(operation.get("drawing_refs"), evidence):
            label = evidence[key]
            if label["status"] != "extracted":
                continue
            thread = thread_callout(label["label"])
            fallback = ("search_warehouse", "метчик", thread)
            if thread and fallback not in searches:
                searches.append(fallback)
    return searches


def require_nitrided_layer_review(operations, sheet_text, sheet_checks=None):
    if "азотир" not in sheet_text.casefold():
        return []
    readings = {}
    for line in sheet_text.splitlines():
        if "азотир" not in line.casefold():
            continue
        for match in LAYER_LIMIT.finditer(line.replace("\uf03e", ">")):
            readings.setdefault(match[1].casefold(), set()).add(
                match[2] + match[3]
            )
    limits = {
        key: next(iter(values))
        for key, values in readings.items()
        if len(values) == 1
    }

    def restore_limits(text):
        if "азотир" not in text.casefold():
            return text
        return LAYER_LIMIT.sub(
            lambda match: (
                match[1] + limits[match[1].casefold()]
                if match[1].casefold() in limits
                else match[0]
            ),
            text,
        )

    if sheet_checks is not None:
        sheet_checks[:] = [restore_limits(text) for text in sheet_checks]
    treated = False
    found = False
    for operation in operations:
        if operation["kind"] in {"heat_treatment", "inspection"}:
            operation["action"] = restore_limits(operation["action"])
        if (
            operation["kind"] == "heat_treatment"
            and "азотир" in operation["action"].casefold()
        ):
            treated = True
            found = True
            search = ("search_equipment", "ионн азотир", None)
            if search not in operation["searches"]:
                operation["searches"].append(search)
        elif treated and operation["kind"] in SURFACE_REMOVAL:
            operation["hold"] = (
                "До снятия материала согласовать поверхность, припуск и контроль "
                "остаточной глубины азотированного слоя."
            )
    if not found:
        return [
            "Сверить требование об азотировании с маршрутом. Отдельный переход в черновике не найден."
        ]
    return []


def normalize_plan(answer, evidence):
    raw = answer.get("operations") if isinstance(answer, dict) else None
    if not isinstance(raw, list) or not 2 <= len(raw) <= MAX_OPERATIONS:
        raise ValueError("Qwen не вернула полный список операций черновика.")
    operations = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise TypeError("В черновике ожидалась запись операции.")
        kind = item.get("kind")
        action = check_text(item.get("action"), 800)
        if not action:
            raise ValueError("В черновике есть операция без перехода.")
        refs = known_ids(item.get("drawing_refs"), evidence)
        checks = text_list(item.get("checks"))
        if not isinstance(kind, str) or kind not in KINDS:
            kind = "other"
            checks.insert(0, "Уточнить вид операции и требуемое оборудование.")
        if not refs:
            checks.insert(
                0, "Подтвердить основание и место перехода по чертежу."
            )
        if kind == "threading":
            checks.append(
                "Сверить исполнение, шаг и допуск резьбы по КД и каталогу инструмента."
            )
            refs = list(
                dict.fromkeys([*thread_references(action, evidence), *refs])
            )[:8]
        operations.append(
            {
                "number": str(index * 5).zfill(3),
                "kind": kind,
                "title": KINDS[kind][0],
                "action": action,
                "drawing_refs": refs,
                "checks": list(dict.fromkeys(checks)),
                "searches": searches_for(
                    {**item, "drawing_refs": refs}, kind, evidence
                ),
            }
        )
    if operations[-1]["kind"] != "inspection":
        operations.append(
            {
                "number": str((len(operations) + 1) * 5).zfill(3),
                "kind": "inspection",
                "title": KINDS["inspection"][0],
                "action": "Провести окончательный контроль по подтверждённым требованиям чертежа.",
                "drawing_refs": [],
                "checks": [
                    "Технологу задать программу и средства окончательного контроля."
                ],
                "searches": [],
            }
        )
    return operations, text_list(answer.get("sheet_checks"), limit=7)


def model_json(client, task, *, images=(), max_tokens):
    content = json.dumps(task, ensure_ascii=False)
    if images:
        content = [{"type": "text", "text": content}, *images]
    effort = os.getenv("QWEN_PROCESS_REASONING_EFFORT")
    if effort is None and client.model == "qwen/qwen4-35b-a3b":
        effort = "none"
    reply = client.complete(
        [
            {"role": "system", "content": process_skill()},
            {"role": "user", "content": content},
        ],
        max_tokens=max_tokens,
        reasoning_effort=effort,
        json_object=True,
    )
    return parse_response(reply.get("content") or "")


def design_observations(answer, evidence):
    raw = answer.get("observations") if isinstance(answer, dict) else None
    if not isinstance(raw, list):
        raise TypeError("Qwen не вернула наблюдения по листу.")
    observations = []
    for item in raw[:16]:
        if not isinstance(item, dict):
            continue
        text = check_text(item.get("text"), 350)
        refs = known_ids(item.get("drawing_refs"), evidence)
        if text and refs:
            observations.append({"text": text, "drawing_refs": refs})
    if not observations:
        raise ValueError("Визуальные наблюдения остались без ссылок на лист.")
    return observations


def source_selections(answer, operations):
    selections = answer.get("selections") if isinstance(answer, dict) else None
    if not isinstance(selections, dict):
        raise TypeError("Qwen не вернула ссылки для операций.")
    for operation in operations:
        proposal = selections.get(operation["number"])
        if not isinstance(proposal, dict):
            continue
        for field, kind in (("machines", "pdf"), ("tools", "xlsx")):
            allowed = {
                item["id"]
                for item in operation["sources"]
                if item["kind"] == kind
            }
            operation[field] = known_ids(proposal.get(field), allowed, limit=3)


def build_process_draft(
    raster, native, page, documents, catalog, *, client=None
):
    if client is None:
        client = QwenClient()
        client.model = (
            os.getenv("QWEN_PROCESS_MODEL")
            or os.getenv("QWEN_PLANT_MODEL")
            or client.model
        )
    evidence, inputs, images = sheet_inputs(raster, native, page)
    try:
        visual_input = {
            "stage": "observe",
            "page": page,
            "sheet_text": inputs["sheet_text"],
            "zones": {
                key: item["label"]
                for key, item in evidence.items()
                if item["status"] == "zone"
            },
        }
        visual = model_json(
            client, visual_input, images=images, max_tokens=11000
        )
        inputs["visual_observations"] = design_observations(visual, evidence)
        plan = model_json(client, inputs, max_tokens=10000)
        operations, checks = normalize_plan(plan, evidence)
    except MODEL_ERRORS as error:
        raise ProcessUnavailable(
            "Qwen не собрала маршрут. Повторите построение."
        ) from error

    checks.extend(
        require_nitrided_layer_review(operations, inputs["sheet_text"], checks)
    )

    for operation in operations:
        sources, queries = find_sources(
            documents, catalog, operation.pop("searches")
        )
        number = operation["number"]
        for item in sources:
            item["id"] = f"{number}/{item['id']}"
        operation.update(
            sources=sources, queries=queries, machines=[], tools=[]
        )

    warning = None
    if any(operation["sources"] for operation in operations):
        try:
            task = {
                "stage": "select",
                "operations": [
                    {
                        key: operation[key]
                        for key in (
                            "number",
                            "title",
                            "action",
                            "checks",
                            "sources",
                        )
                    }
                    for operation in operations
                    if operation["sources"]
                ],
            }
            source_selections(
                model_json(client, task, max_tokens=5200), operations
            )
        except MODEL_ERRORS:
            warning = "Qwen не выбрала ресурсы. По каждой операции доступна выдача поиска."

    refs = {
        key for operation in operations for key in operation["drawing_refs"]
    }
    return {
        "status": "draft",
        "model": client.model,
        "operations": operations,
        "evidence": {
            key: item for key, item in evidence.items() if key in refs
        },
        "checks": checks,
        "warning": warning,
        "sources_loaded": {
            "equipment": documents is not None,
            "inventory": catalog.inventory is not None,
        },
    }
