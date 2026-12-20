import json
import os
import re
from functools import lru_cache
from pathlib import Path

import pdfplumber
from PIL import Image

from .axial_profile import axial_profile
from .calculation_versions import calculation_versions
from .drawing_variants import REFERENCE_SIZE, mask_image, overlaps, project_box
from .pdf_dimensions import (
    DEVIATION,
    FIT,
    HOLES,
    NUMBER,
    page_labels,
    spline_signatures,
)
from .plant_resources import MODEL_ERRORS, check_text, find_sources
from .process_audit import (
    drawing_findings,
    group_conflicts,
    resource_assessment,
    review_decisions,
    route_gaps,
)
from .process_changes import scoped_changes
from .qwen import QwenClient, TruncatedResponse, parse_response
from .route_estimates import estimate_route, proposed_inputs
from .route_plan import plan_work, stock_review
from .route_totals import finalize
from .surfaces import (
    REFERENCE_FIELDS,
    add_surface_evidence,
    known_ids,
    link_operations,
    surface_map,
)
from .thread_labels import normalize_thread_text, thread_callout
from .time_coverage import CUTTING, input_steps
from .time_explanation import explain_results
from .time_holds import diameter_scope
from .turning_scope import review_turning_plan
from .vision import encode_image

MAX_OPERATIONS = 18
KINDS = {
    "blank": ("Заготовительная", "ленточнопильн"),
    "turning": ("Токарная", "токарн винторезн"),
    "milling": ("Фрезерная", "вертикально фрезерн"),
    "drilling": ("Сверлильная", "вертикально сверлил"),
    "boring": ("Расточная", "расточн"),
    "threading": ("Резьбонарезная", "сверлильн"),
    "splines": ("Обработка шлицев", "шлиц"),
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
DIAMETER_FIT = re.compile(
    r"[⌀Ø∅]\s*(\d+(?:[.,]\d+)?)\s*([A-Za-zА-Яа-я]{1,2})\s*(\d{1,2})(?!\d)",
    re.IGNORECASE,
)
DIAMETER_LABEL = re.compile(r"[⌀Ø∅]\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE)
MEASUREMENT = re.compile(
    r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:мм|кг)\b", re.IGNORECASE
)
THREAD_SPEC = re.compile(r"\bm(\d{1,3})(?:\s*x\s*(\d+(?:\.\d+)?))?(?!\d)")
FIT_ALIASES = str.maketrans("НнКк", "HhKk")
DIAMETER_DEVIATIONS = re.compile(
    rf"[⌀Ø∅]\s*({NUMBER})\s*({FIT})\s*"
    rf"\(\s*({DEVIATION})(?:\s*/\s*({DEVIATION}))?\s*\)"
)
EXECUTION_NOTE = re.compile(
    r"\bдля\s+исполнения\s+[^.;\n]{0,80}?[-–‑](\d{2})\b", re.IGNORECASE
)
CENTRAL_HOLE = re.compile(
    rf"(?:центральн|осев)\w*\s+отверсти\w*\s*[⌀Ø∅]\s*({NUMBER})", re.IGNORECASE
)
EXTERNAL_THREAD_SURFACE = re.compile(
    rf"наружн\w*\s+резьб\w*\s+[МM](\d+)(?:[×xх]{NUMBER})?(?:[-–]\d+[a-z])?"
    rf"\s+на\s+(?:ступени|поверхности|шейке)\s*[⌀Ø∅]\s*({NUMBER})",
    re.IGNORECASE,
)
PILOT_HOLE = re.compile(
    rf"[⌀Ø∅]\s*({NUMBER})\s*(?:мм\s*)?под\s+(?:резьбу\s*)?[МM](\d+)",
    re.IGNORECASE,
)
THREAD_TOTAL = re.compile(
    r"\b(\d+)\s*(?:резьбов\w*\s+)?(?:отверсти[йя]|отв\.?)\s+[MМ]\s*(\d+)\b",
    re.IGNORECASE,
)
NITRIDING_STEP = re.compile(
    r"(?:^|[:.!?;]\s*|\b(?:провести|выполнить|затем|далее)\s+)азотирование\b|\bазотировать\b",
    re.IGNORECASE,
)
ACTION_SENTENCE_END = re.compile(
    r"(?<!отв\.)(?<!п\.)(?<=[.!?])\s+(?=[А-ЯЁA-Z])"
)
UNSAFE_LAYER_REMOVAL = re.compile(
    r"\b(?:снять|удалить)\s+(?:весь\s+)?(?:азотированный|упрочн[её]нный)\s+слой",
    re.IGNORECASE,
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


@lru_cache(maxsize=2)
def handbook_skill(reading):
    directory = Path(__file__).parent / "skills/process-draft"
    filename = "handbook-reading.md" if reading else "handbook-search.md"
    return (directory / filename).read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def requirement_skill():
    path = Path(__file__).parent / "skills/requirement-review/SKILL.md"
    return path.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def tapping_skill():
    path = Path(__file__).parent / "skills/process-draft/tapping.md"
    return path.read_text(encoding="utf-8")


def sheet_text(
    path, page, variant=None, *, suppressed=(), size=None, evidence=None
):
    with pdfplumber.open(path) as document:
        sheet = document.pages[page - 1]
        if variant or suppressed:
            scale = (
                sheet.width / REFERENCE_SIZE[0],
                sheet.height / REFERENCE_SIZE[1],
            )
            masks = [
                tuple(
                    edge * scale[index % 2] for index, edge in enumerate(box)
                )
                for box in (variant.masks if variant else ())
            ]
            for box in suppressed:
                masks.append(
                    tuple(
                        edge * (sheet.width, sheet.height)[i % 2] / size[i % 2]
                        for i, edge in enumerate(box)
                    )
                )

            def retained(item):
                if item["object_type"] != "char":
                    return True
                box = (item["x0"], item["top"], item["x1"], item["bottom"])
                return not any(overlaps(box, mask) for mask in masks)

            sheet = sheet.filter(retained)
        labels = sorted(
            page_labels(sheet), key=lambda item: (item.box[1], item.box[0])
        )
        scale = (
            (size[0] / sheet.width, size[1] / sheet.height) if size else (1, 1)
        )
        texts = add_surface_evidence(
            evidence if evidence is not None else {}, labels, scale
        )
    compact = "\n".join(texts)
    if len(compact) > 4600:
        compact = compact[:1500] + "\n…\n" + compact[-3000:]
    if variant and variant.extra_text:
        compact += "\n" + variant.extra_text
    return compact


def sheet_inputs(raster, native, page, variant=None, changes=None):
    with Image.open(raster) as original:
        size = original.size
        masks = (
            [project_box(box, size) for box in variant.masks]
            if variant
            else []
        )
        suppressed, updates = scoped_changes(changes, native, size, masks)
        image = mask_image(original, [*masks, *suppressed.values()])
    evidence = dict(updates)
    candidates = native["card"]["dimensions"]
    ordered = sorted(
        candidates, key=lambda item: item["text_status"] != "extracted"
    )
    for item in ordered:
        key = item["region"]
        if key in suppressed:
            continue
        box = native["regions"][key]["box"]
        if any(overlaps(box, mask) for mask in masks):
            continue
        evidence[key] = {
            "label": item["raw"],
            "box": box,
            "status": item["text_status"],
        }
        if item.get("deviations"):
            evidence[key]["deviations"] = item["deviations"]
        binding = native["regions"][key].get("binding")
        if binding and not any(
            overlaps(binding["box"], mask) for mask in masks
        ):
            evidence[key]["binding"] = binding
        candidate = native["regions"][key].get("axial_candidate")
        if candidate and not any(
            overlaps(candidate["box"], mask) for mask in masks
        ):
            evidence[key]["axial_candidate"] = candidate

    with image:
        visuals = [
            {
                "type": "text",
                "text": "Лист в пределах выбранного исполнения"
                if variant
                else "Общий вид листа",
            },
            encode_image(image, max_side=3000, png=True),
        ]
        default_zones = (
            ("Верхняя левая часть", (0, 0, 0.60, 0.60)),
            ("Верхняя правая часть", (0.48, 0, 1, 0.60)),
            ("Нижняя левая часть", (0, 0.48, 0.60, 1)),
            ("Нижняя правая часть", (0.48, 0.48, 1, 1)),
        )
        zones = (
            [(label, project_box(box, size)) for label, box in variant.zones]
            if variant
            else [
                (
                    label,
                    tuple(
                        round(edge * size[index % 2])
                        for index, edge in enumerate(limits)
                    ),
                )
                for label, limits in default_zones
            ]
        )
        for index, (label, box) in enumerate(zones, 1):
            key = f"sheet{index}"
            evidence[key] = {"label": label, "box": box, "status": "zone"}
            visuals.extend(
                [
                    {"type": "text", "text": f"{key} · {label}"},
                    encode_image(image.crop(box), max_side=1600, png=True),
                ]
            )

    lines = [
        line
        for line in native.get("profile_lines", [])
        if not any(
            overlaps(line[:4], mask) for mask in [*masks, *suppressed.values()]
        )
    ]
    profile = axial_profile(evidence, lines) if lines else {}
    return (
        evidence,
        {
            "stage": "plan",
            "axial_profile": profile,
            "page": page,
            "sheet_text": sheet_text(
                raster.with_suffix(".pdf"),
                page,
                variant,
                suppressed=list(suppressed.values()),
                size=size,
                evidence=evidence,
            ),
            "engineer_records": updates,
            "removed_regions": list(suppressed),
            "drawing_evidence": evidence,
            "allowed_operations": {
                key: title for key, (title, _) in KINDS.items()
            },
        },
        visuals,
    )


def variant_preview(variant, evidence, raster):
    if not variant.length_box:
        return {**variant.public(), "lengths": []}
    with Image.open(raster) as image:
        length_box = project_box(variant.length_box, image.size)
    lengths = [
        {"id": key, "label": item["label"]}
        for key, item in evidence.items()
        if item["status"] != "zone"
        and item.get("section") != "annotation"
        and item["box"]
        and overlaps(item["box"], length_box)
    ]
    return {**variant.public(), "lengths": lengths}


def fit_signatures(text):
    return {
        (match[1].replace(",", "."), match[2].translate(FIT_ALIASES), match[3])
        for match in DIAMETER_FIT.finditer(text)
    }


def deviation_signatures(text):
    normalized = (
        text.translate(FIT_ALIASES).replace(",", ".").replace("−", "-")
    )
    return {
        match.groups() for match in DIAMETER_DEVIATIONS.finditer(normalized)
    }


def grouped_hole_diameters(operation, evidence):
    """Confirm only explicit grouped holes referenced by this drilling operation."""
    if operation.get("kind") != "drilling":
        return set()
    confirmed = set()
    for ref in operation.get("drawing_refs", []):
        spec = evidence.get(ref, {})
        label = spec.get("label", "").strip()
        if (
            spec.get("status") != "extracted"
            or spec.get("section", "dimensions") != "dimensions"
            or spec.get("kind") not in {None, "hole_diameter"}
            or not HOLES.fullmatch(label)
        ):
            continue
        count = int(re.match(r"\d+", label)[0])
        diameter = DIAMETER_LABEL.search(label)[1]
        pattern = (
            rf"(?<!\d){count}\s*отв(?:ерсти(?:е|я|й)|\.)?\s*"
            rf"[⌀Ø∅]\s*{re.escape(diameter)}(?!\d|[.,]\d)"
        )
        if count > 0 and re.search(
            pattern, operation["action"], re.IGNORECASE
        ):
            confirmed.add(diameter)
    return confirmed


def validate_variant_plan(
    operations, checks, variant, evidence=None, sheet_text=""
):
    fits = fit_signatures(sheet_text)
    splines = spline_signatures(sheet_text)
    diameters = {
        value.replace(",", ".") for value in DIAMETER_LABEL.findall(sheet_text)
    }
    source_text = "\n".join(
        [sheet_text, *(item["label"] for item in (evidence or {}).values())]
    )
    numbers = {
        n.replace(",", ".")
        for n in re.findall(r"\d+(?:[.,]\d+)?", source_text)
    }
    threads = set(THREAD_SPEC.findall(normalize_thread_text(source_text)))
    deviations = deviation_signatures(sheet_text)
    verified_holes = set()
    counts = {}
    for spec in (evidence or {}).values():
        label = spec["label"]
        if spec.get("source") == "engineer" and spec.get("deviations"):
            rows = spec["deviations"]
            values = "/".join(
                value for value in (rows["upper"], rows["lower"]) if value
            )
            label = f"{label.split('(')[0]}({values})"
        deviations.update(deviation_signatures(label))
        if (
            spec.get("kind") == "hole_diameter"
            and spec.get("source") == "engineer"
        ):
            verified_holes.update(DIAMETER_LABEL.findall(label))
        splines.update(spline_signatures(label))
        fits.update(fit_signatures(label))
        diameters.update(
            value.replace(",", ".") for value in DIAMETER_LABEL.findall(label)
        )
        thread = (
            thread_callout(spec["label"])
            if spec["status"] == "extracted"
            and spec.get("section", "dimensions") == "dimensions"
            else None
        )
        if thread and thread["count"]:
            key = thread["diameter_mm"]
            counts[key] = max(counts.get(key, 0), thread["count"])

    def unverified(text):
        if not source_text.strip():
            return False
        if any(
            float(diameter.replace(",", ".")) < int(nominal)
            for nominal, diameter in EXTERNAL_THREAD_SURFACE.findall(text)
        ):
            return True
        if any(
            n.replace(",", ".") not in numbers
            for n in MEASUREMENT.findall(text)
        ):
            return True
        for nominal, pitch in THREAD_SPEC.findall(normalize_thread_text(text)):
            if not any(
                nominal == n and (not pitch or pitch == p) for n, p in threads
            ):
                return True
        if spline_signatures(text) - splines:
            return True
        if deviation_signatures(text) - deviations:
            return True
        if (
            set(CENTRAL_HOLE.findall(text))
            - verified_holes
            - set(CENTRAL_HOLE.findall(sheet_text))
        ):
            return True
        if set(PILOT_HOLE.findall(text)) - set(
            PILOT_HOLE.findall(source_text)
        ):
            return True
        if fit_signatures(text) - fits:
            return True
        claimed = {
            value.replace(",", ".") for value in DIAMETER_LABEL.findall(text)
        }
        if claimed - diameters:
            return True
        proposed = {}
        for match in THREAD_TOTAL.finditer(text):
            diameter = int(match[2])
            proposed[diameter] = proposed.get(diameter, 0) + int(match[1])
        return any(
            diameter in counts and count > counts[diameter]
            for diameter, count in proposed.items()
        )

    def foreign_variant(text):
        if not variant:
            return False
        return variant.conflicts(text) or any(
            not variant.name.endswith("-" + suffix)
            for suffix in EXECUTION_NOTE.findall(text)
        )

    findings = []
    for operation in operations:
        action = operation["action"]
        if operation.get("kind") in {"drilling", "boring"} or re.search(
            r"\bрасточ\w*", action, re.IGNORECASE
        ):
            unresolved = set(DIAMETER_LABEL.findall(action)) - verified_holes
            unresolved -= grouped_hole_diameters(operation, evidence or {})
            if unresolved:
                labels = ", ".join(f"⌀{value}" for value in sorted(unresolved))
                operation["hold"] = (
                    f"Подтвердите назначение {labels}. Диаметр на виде может "
                    "относиться к окружности расположения или наружной поверхности."
                )
                diameter_scope(
                    operation, evidence or {}, unresolved, DIAMETER_LABEL
                )
                operation["searches"] = [
                    search
                    for search in operation["searches"]
                    if search[0] == "search_equipment" or search[2] is not None
                ]
        foreign = foreign_variant(operation["action"])
        if foreign or unverified(operation["action"]):
            sentences = ACTION_SENTENCE_END.split(operation["action"])
            retained = [
                text
                for text in sentences
                if not foreign_variant(text) and not unverified(text)
            ]
            if unverified(" ".join(retained)):
                retained = [
                    text for text in retained if not THREAD_TOTAL.search(text)
                ]
            if not retained and operation.get("kind") == "inspection":
                retained = [
                    "Провести окончательный контроль по подтверждённым требованиям выбранного исполнения."
                ]
            operation["action"] = (
                " ".join(retained)
                or "Переход требует сверки по выбранному исполнению."
            )
            operation["hold"] = (
                "Qwen предложила обозначение соседнего исполнения. Сверить переход по выделенному виду."
                if foreign
                else "Сверить числовой параметр с размерной линией или отдельной выноской."
            )
            operation["searches"] = [
                search
                for search in operation["searches"]
                if not foreign
                and (
                    search[2] is not None
                    or (
                        search[0] == "search_equipment"
                        and not re.search(r"\d", search[1])
                    )
                )
            ]
            findings.append(operation["number"])
        else:
            operation["searches"] = [
                search
                for search in operation["searches"]
                if not foreign_variant(search[1])
            ]
        operation["checks"] = [
            text
            for text in operation["checks"]
            if not foreign_variant(text) and not unverified(text)
        ]
    checks[:] = [
        text
        for text in checks
        if not foreign_variant(text) and not unverified(text)
    ]
    if findings:
        checks.append(
            f"В операциях {', '.join(findings)} требуется сверка переходов с видом выбранного исполнения."
        )


def text_list(value, limit=4):
    if not isinstance(value, list):
        return []
    return list(
        dict.fromkeys(
            text for item in value[:limit] if (text := check_text(item, 350))
        )
    )


def thread_references(action, evidence):
    nominal = set(
        re.findall(r"\bm([1-9]\d{0,2})(?!\d)", normalize_thread_text(action))
    )
    verified = {}
    for key, item in evidence.items():
        if (
            item["status"] != "extracted"
            or item.get("section", "dimensions") != "dimensions"
        ):
            continue
        thread = thread_callout(item["label"])
        if thread and str(thread["diameter_mm"]) in nominal:
            code = (
                thread["diameter_mm"],
                thread["pitch_mm"],
                thread["tolerance"],
            )
            binding = item.get("binding") or {}
            target = (
                tuple(binding["path"][-1])
                if binding.get("kind") == "thread_leader"
                else None
            )
            verified.setdefault((*code, target), key)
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
    if kind == "splines" or (
        kind == "milling" and "шлиц" in operation["action"].casefold()
    ):
        for fallback in (
            ("search_equipment", "шлиц", None),
            ("search_warehouse", "фреза шлицевая", None),
        ):
            if fallback not in searches:
                searches.append(fallback)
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
        if operation["kind"] == "heat_treatment" and NITRIDING_STEP.search(
            operation["action"]
        ):
            treated = True
            found = True
            search = ("search_equipment", "ионн азотир", None)
            if search not in operation["searches"]:
                operation["searches"].append(search)
        elif treated and operation["kind"] in SURFACE_REMOVAL:
            sentences = ACTION_SENTENCE_END.split(operation["action"])
            retained = [
                sentence
                for sentence in sentences
                if not UNSAFE_LAYER_REMOVAL.search(sentence)
            ]
            operation["action"] = (
                " ".join(retained)
                or "Согласовать допустимый переход по упрочнённой поверхности."
            )
            operation.setdefault(
                "hold",
                (
                    "До снятия материала согласовать поверхность, припуск и контроль "
                    "остаточной глубины азотированного слоя."
                ),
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
        refs = known_ids(item.get("drawing_refs"), evidence, limit=32)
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


def stage_instructions(stage):
    instructions = process_skill()
    if stage == "estimate_tapping":
        return (
            instructions.partition("## Границы исполнения")[0]
            + tapping_skill()
        )
    instructions, _, partition = instructions.partition("## Этап partition")
    if stage == "partition":
        return instructions.partition("## Границы исполнения")[0] + partition
    instructions, _, repair = instructions.partition("## Этап repair_direct")
    if stage == "repair_direct":
        return instructions.partition("## Границы исполнения")[0] + repair
    instructions, _, direct = instructions.partition("## Этап direct_work")
    if stage == "direct_work":
        return (
            instructions.partition("## Границы исполнения")[0]
            + "## Этап direct_work"
            + direct
        )
    instructions, _, fill = instructions.partition(
        "## Этап fill_missing_parameters"
    )
    if stage == "fill_missing_parameters":
        header = instructions.partition("## Границы исполнения")[0]
        return header + "## Этап fill_missing_parameters" + fill
    common, _, estimates = instructions.partition("## Этап estimate")
    common, _, scope = common.partition("## Этап turning_scope")
    if stage in {"observe", "plan"}:
        return common.replace(
            "## Этап observe", requirement_skill() + "\n## Этап observe"
        )
    scope, _, grip = scope.partition("## Этап grip_review")
    if stage == "grip_review":
        return (
            common.partition("## Границы исполнения")[0]
            + "## Этап grip_review"
            + grip
        )
    if stage == "turning_scope":
        return (
            common.partition("## Границы исполнения")[0]
            + "## Этап turning_scope"
            + scope
        )
    if stage not in {
        "estimate",
        "batch_plan",
        "actions",
        "knowledge",
        "explain",
        "diameter_review",
    }:
        return common
    header = common.partition("## Границы исполнения")[0]
    inputs, _, explanation = estimates.partition("## Этап explain")
    inputs, _, actions = inputs.partition("## Этап actions")
    inputs, _, batch = inputs.partition("## Этап batch_plan")
    if stage == "batch_plan":
        return header + "## Этап batch_plan" + batch
    inputs, _, diameters = inputs.partition("## Этап diameter_review")
    if stage == "diameter_review":
        return header + "## Этап diameter_review" + diameters
    actions, _, knowledge = actions.partition("## Этап knowledge")
    if stage == "knowledge":
        return (
            header
            + "## Этап knowledge"
            + knowledge
            + "\n"
            + handbook_skill(False)
        )
    if stage == "actions":
        return header + "## Этап actions" + actions
    section = explanation if stage == "explain" else inputs
    return header + "## Этап " + stage + section


def time_payload(task, text):
    """Accept an unambiguous final JSON object, never repair its contents."""
    try:
        return parse_response(text)
    except json.JSONDecodeError:
        stage = task.get("stage")
        if stage in {"actions", "direct_work", "repair_direct"}:
            expected = set(task.get("operations", {}))
        elif stage == "knowledge":
            expected = {"calls"}
        elif stage == "fill_missing_parameters":
            expected = {"tool", "values"}
        else:
            raise
        content = text.strip()
        if (
            not content.endswith("}")
            or content.startswith(("{", "[", "```"))
            or len(content) > 100000
            or content.count("{") > 250
        ):
            raise
        decoder = json.JSONDecoder()
        start = 0
        matches = []
        for match in re.finditer(r"\{", content):
            if match.start() < start:
                continue
            try:
                value, end = decoder.raw_decode(content, match.start())
            except json.JSONDecodeError:
                continue
            start = end
            if expected and set(value) == expected:
                matches.append((value, end))
        if len(matches) != 1 or matches[0][1] != len(content):
            raise
        return matches[0][0]


def model_json(client, task, *, images=(), max_tokens):
    if task.get("stage") == "direct_work" and task.get("repair"):
        task = {**task, "stage": "repair_direct"}
    content = json.dumps(task, ensure_ascii=False)
    if images:
        content = [{"type": "text", "text": content}, *images]
    effort = os.getenv("QWEN_PROCESS_REASONING_EFFORT")
    if effort is None and client.model == "qwen/qwen4-35b-a3b":
        effort = "none"
    instructions = stage_instructions(task.get("stage"))
    if task.get("stage") == "estimate" and any(
        step.get("phase") == "tap"
        for operation in task.get("operations", [])
        for step in operation.get("steps", [])
    ):
        instructions += "\n" + tapping_skill()
    if task.get("stage") == "knowledge" and task.get("reading_pages"):
        instructions += "\n" + handbook_skill(True)

    def request(system, limit):
        return client.complete(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            max_tokens=limit,
            reasoning_effort=effort,
            json_object=True,
        )

    try:
        reply = request(instructions, max_tokens)
    except TruncatedResponse:
        if task.get("stage") not in {"observe", "plan"}:
            raise
        if task["stage"] == "observe":
            instructions = instructions.partition("## Этап plan")[0]
        instructions += (
            "\nОтвет не поместился. Верни целый JSON без отступов. "
            "Сохрани все привязки, используй короткие формулировки."
        )
        reply = request(instructions, 16384)
    return time_payload(task, reply.get("content") or "")


def inspect_sheet(
    client, task, images, evidence, raster, native, variant, changes
):
    answer = model_json(client, task, images=images, max_tokens=11000)
    if not isinstance(answer, dict):
        raise TypeError("Ожидался ответ по листу.")
    requested = known_ids(answer.get("get_drawing_region"), evidence)
    keys = [key for key in requested if evidence[key].get("box")]
    if not keys:
        return answer

    with Image.open(raster) as original:
        masks = (
            [project_box(box, original.size) for box in variant.masks]
            if variant
            else []
        )
        suppressed, _ = scoped_changes(changes, native, original.size, masks)
        image = mask_image(original, [*masks, *suppressed.values()])
    details = []
    with image:
        for key in keys:
            left, top, right, bottom = evidence[key]["box"]
            margin = max(60, round(min(image.size) * 0.045))
            crop = (
                max(0, left - margin),
                max(0, top - margin),
                min(image.width, right + margin),
                min(image.height, bottom + margin),
            )
            details.append({"type": "text", "text": f"Фрагмент {key}"})
            details.append(
                encode_image(image.crop(crop), max_side=1800, png=True)
            )
    return model_json(
        client,
        {**task, "inspected": keys},
        images=[*images, *details],
        max_tokens=11000,
    )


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
    return selections


def thread_without_diameter(labels):
    return any(
        THREAD_SPEC.search(normalize_thread_text(label)) for label in labels
    ) and not any(DIAMETER_LABEL.search(label) for label in labels)


def estimate_operations(
    client,
    operations,
    surfaces,
    evidence,
    blank,
    checks,
    *,
    stock=None,
    book=None,
    images=(),
    retrieval=None,
    revision=None,
    findings=None,
):
    labels = {
        row["id"]: [evidence[key]["label"] for key in row["dimension_refs"]]
        for row in surfaces
    }

    def ask(task):
        with_drawing = task.get("axial_dimensions") or task.get(
            "travel_dimensions"
        )
        with_drawing = (
            with_drawing
            or any(
                row.get("geometry") for row in task.get("targets", {}).values()
            )
            if isinstance(task.get("targets"), dict)
            else with_drawing
        )
        visuals = images[:2] if with_drawing else ()
        return model_json(client, task, images=visuals, max_tokens=8500)

    def legacy(row, operation):
        return estimate_fields(row, operation, labels)

    def retrieve(operation):
        def consult(task, visuals, limit):
            answer = model_json(client, task, images=visuals, max_tokens=limit)
            return answer, getattr(client, "last_usage", None)

        retrieval.run(consult, operation, stock or {})

    if retrieval:
        retrieval.prepare_references(operations, stock)
    estimate_route(
        ask,
        operations,
        surfaces,
        evidence,
        blank,
        stock,
        book,
        legacy,
        retrieve=retrieve if retrieval else None,
        usage=lambda: getattr(client, "last_usage", None),
        revision=revision,
        maximum=MAX_OPERATIONS,
        findings=findings,
    )
    if retrieval:
        for operation in operations:
            fields = operation.get("calculation", {}).get("fields", {})
            basis = fields.get("time_basis", {})
            if (
                basis.get("shared_setup")
                or basis.get("batch_setups")
                or operation.get("partition")
            ):
                retrieval.nii.link(operation, stock or {})
    if any("calculation" not in op for op in operations):
        checks.append(
            "Часть операций без расчёта. Проверьте незавершённые запросы."
        )


def estimate_fields(row, operation, labels):
    """Only numeric inputs and annotated assumptions can cross this boundary."""
    if not isinstance(row, dict):
        raise TypeError("Нет полей сценария.")
    step = row["transition"]
    if step["surface_id"] not in operation["surface_ids"]:
        raise ValueError("Поверхность не относится к операции.")
    if thread_without_diameter(labels[step["surface_id"]]):
        raise ValueError("Нет независимого источника диаметра под резьбу.")
    callouts = [thread_callout(label) for label in labels[step["surface_id"]]]
    counts = [item["count"] for item in callouts if item and item["count"]]
    if counts and float(step.get("count") or 0) > max(counts):
        raise ValueError(
            "Не суммируйте группы. Выберите одну выноску и проверьте count."
        )
    request = {
        "steps": [
            {
                "id": "1.1",
                "surface_id": step["surface_id"],
                "drawing_ref": None,
                "labels": dict(enumerate(labels[step["surface_id"]])),
                "count": step.get("count") or 1,
            }
        ]
    }
    return proposed_inputs(
        operation, request, {"steps": {"1.1": step}}, None, None
    )


def build_process_draft(
    raster,
    native,
    page,
    documents,
    catalog,
    *,
    client=None,
    norms=None,
    variant=None,
    changes=None,
    retrieval=None,
    progress=None,
):
    if client is None:
        client = QwenClient()
        client.model = (
            os.getenv("QWEN_PROCESS_MODEL")
            or os.getenv("QWEN_PLANT_MODEL")
            or client.model
        )
    evidence, inputs, images = sheet_inputs(
        raster, native, page, variant, changes
    )
    updates = inputs.get("engineer_records", {})
    decisions = review_decisions(changes, variant)
    inputs["engineer_decisions"] = decisions
    inputs["stock_sources"] = (norms or {}).get("stock", {})
    prior = (changes or {}).get("route")
    if prior is not None:
        if (
            changes.get("variant") != (variant.id if variant else "")
            or not isinstance(prior, dict)
            or len(json.dumps(prior, ensure_ascii=False)) > 60000
        ):
            raise ValueError("Проверьте исполнение и размер правок маршрута.")
        inputs["engineer_route"] = prior
    removed = inputs.get("removed_regions", [])
    bound_refs = [key for key, item in evidence.items() if item.get("binding")]
    variant_info = (
        variant_preview(variant, evidence, raster) if variant else None
    )
    if variant_info:
        inputs["drawing_variant"] = variant_info
    try:
        visual_input = {
            "stage": "observe",
            "page": page,
            "sheet_text": inputs["sheet_text"],
            "engineer_records": updates,
            "engineer_decisions": decisions,
            "removed_regions": removed,
            "zones": {
                key: item["label"]
                for key, item in evidence.items()
                if item["status"] == "zone"
            },
            "bound_annotations": {key: evidence[key] for key in bound_refs},
            "axial_profile": inputs.get("axial_profile"),
            "labels": {
                key: [item["label"], item.get("box")]
                for key, item in evidence.items()
                if item["status"] != "zone"
            },
        }
        if variant_info:
            visual_input["drawing_variant"] = variant_info
        if progress:
            progress("Карта поверхностей")
        visual = inspect_sheet(
            client,
            visual_input,
            images,
            evidence,
            raster,
            native,
            variant,
            changes,
        )
        observations = design_observations(visual, evidence)
        surfaces = surface_map(visual, evidence, variant)
        inputs["surfaces"] = surfaces
        inputs["visual_observations"] = [
            item
            for item in observations
            if not variant or not variant.conflicts(item["text"])
        ]
        if inputs.get("axial_profile"):
            for key, zone in inputs["axial_profile"]["zones"].items():
                evidence[key]["profile_candidates"] = zone["candidates"]
        if progress:
            progress("Построение маршрута")
        plan = model_json(client, inputs, max_tokens=10000)
        operations, checks = normalize_plan(plan, evidence)
        revision = {}
        if not inputs.get("engineer_route") and not decisions and not updates:
            scope_audit = {}
            expanded = review_turning_plan(
                lambda task: model_json(client, task, max_tokens=3000),
                plan,
                surfaces,
                evidence,
                variant,
                MAX_OPERATIONS,
                audit=scope_audit,
                sources=inputs["stock_sources"],
                revision=revision,
            )
            if expanded is not plan:
                plan = expanded
                operations, checks = normalize_plan(plan, evidence)
                checks.extend(plan.get("scope_warnings", []))
                for op, raw in zip(operations, plan["operations"]):
                    if raw.get("scope_hold"):
                        op["hold"] = raw["scope_hold"]
                    if raw.get("scope_review"):
                        op["scope_review"] = raw["scope_review"]
                        op["checks"].append(raw["scope_review"]["reason"])
                        replacement = raw["scope_review"].get(
                            "replaced_common_pass"
                        )
                        if replacement:
                            op["checks"].append(
                                "Замена общего прохода · "
                                + replacement["reason"]
                            )
                for index, event in scope_audit.items():
                    op = operations[index]
                    op["scope_audit"] = event
                    op["checks"].extend(event["rejected"])
        link_operations(surfaces, operations, plan)
    except MODEL_ERRORS as error:
        raise ProcessUnavailable(
            "Qwen не собрала маршрут. Повторите построение."
        ) from error

    if progress:
        progress("Проверка маршрута и противоречий")
    validate_variant_plan(
        operations, checks, variant, evidence, inputs["sheet_text"]
    )
    if variant and not variant.length_box:
        checks.append(
            "Сверьте общие поверхности, сечения и применимость технических требований к выбранному исполнению."
        )
    requirements = [
        item["label"]
        for item in updates.values()
        if item["section"] == "requirements"
    ]
    checks.extend(
        require_nitrided_layer_review(
            operations,
            "\n".join([inputs["sheet_text"], *requirements]),
            checks,
        )
    )

    for index, operation in enumerate(operations):
        setup = ""
        if index < len(plan["operations"]):
            setup = check_text(plan["operations"][index].get("setup"), 200)
        if variant and variant.conflicts(setup):
            setup = ""
        operation["setups"] = [
            {
                "name": setup or "Установ 1",
                "transitions": [operation["action"]],
            }
        ]
    preliminary = plan_work(plan, operations, surfaces, evidence, variant)
    stock = stock_review(plan, evidence, inputs["stock_sources"])
    blank = check_text(plan.get("blank"), 600)
    if variant and variant.conflicts(blank):
        blank = ""
    for record in updates.values():
        if record.get("section") == "stock":
            blank = record["label"]
    nitriding_numbers = {
        op["number"]
        for op in operations
        if op["kind"] == "heat_treatment"
        and NITRIDING_STEP.search(op["action"])
    }
    findings = route_gaps(
        surfaces, operations, nitriding_numbers=nitriding_numbers
    )
    findings.extend(group_conflicts(evidence, surfaces))
    audit_status = "unavailable"
    try:
        audit_task = {
            **visual_input,
            "stage": "audit",
            "surfaces": surfaces,
            "operations": [
                {
                    key: value
                    for key, value in operation.items()
                    if key != "searches"
                }
                for operation in operations
            ],
            "route_gaps": findings,
        }
        audit = inspect_sheet(
            client,
            audit_task,
            images,
            evidence,
            raster,
            native,
            variant,
            changes,
        )
        issues, incomplete = drawing_findings(
            audit, evidence, surfaces, operations, variant
        )
        findings.extend(issues)
        audit_status = "partial" if incomplete or not surfaces else "reviewed"
    except MODEL_ERRORS:
        checks.append(
            "Qwen не завершила проверку противоречий. Повторите построение."
        )

    if progress:
        progress("Подбор ресурсов")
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
    selections = {}
    sources_loaded = {
        "equipment": documents is not None,
        "inventory": catalog.inventory is not None,
    }
    if any(operation["sources"] for operation in operations):
        try:
            task = {
                "stage": "select",
                "sources_loaded": sources_loaded,
                "surfaces": [
                    {
                        "id": surface["id"],
                        "name": surface["name"],
                        "dimensions": [
                            evidence[key]["label"]
                            for key in surface["dimension_refs"]
                        ],
                    }
                    for surface in surfaces
                ],
                "operations": [
                    {
                        key: operation[key]
                        for key in (
                            "number",
                            "title",
                            "action",
                            "surface_ids",
                            "checks",
                            "sources",
                        )
                    }
                    for operation in operations
                ],
            }
            selections = source_selections(
                model_json(client, task, max_tokens=8500), operations
            )
        except MODEL_ERRORS:
            warning = "Qwen не выбрала ресурсы. По каждой операции доступна выдача поиска."

    for operation in operations:
        proposal = selections.get(operation["number"])
        operation["feasibility"] = resource_assessment(
            operation,
            proposal if isinstance(proposal, dict) else {},
            **sources_loaded,
        )

    if progress:
        progress("Нормирование")
    estimate_operations(
        client,
        operations,
        surfaces,
        evidence,
        blank,
        checks,
        stock=stock,
        book=(norms or {}).get("handbook"),
        images=images,
        retrieval=retrieval,
        revision=None
        if changes or inputs.get("engineer_route") or removed
        else revision,
        findings=findings,
    )
    for operation in operations:
        if operation["kind"] not in CUTTING or not operation.get(
            "calculation"
        ):
            continue
        operation["tools"] = list(
            dict.fromkeys(
                item["resource"]["tool_id"]
                for _, item, _ in input_steps(operation["calculation"])
                if item.get("resource", {}).get("tool_id")
            )
        )
    if not surfaces:
        checks.append(
            "Qwen не вернула карту с привязками. Полнота маршрута не подтверждена."
        )
    refs = {
        key for operation in operations for key in operation["drawing_refs"]
    }
    for surface in surfaces:
        for field in REFERENCE_FIELDS:
            refs.update(surface[field])
    for issue in findings:
        refs.update(issue["drawing_refs"])
    if variant_info:
        refs.update(item["id"] for item in variant_info["lengths"])
    refs.update(bound_refs)
    refs.update(updates)
    refs.update(stock["drawing_refs"])
    for operation in operations:
        for _, step, _ in input_steps(operation.get("calculation", {})):
            refs.update(step.get("length_source", {}).get("refs", []))
    draft = finalize(
        {
            "status": "draft",
            "parameter_version": 2,
            "versions": calculation_versions(
                "\n".join(
                    [
                        process_skill(),
                        requirement_skill(),
                        handbook_skill(False),
                        handbook_skill(True),
                        tapping_skill(),
                    ]
                ),
                norms,
            ),
            "axial_profile": inputs.get("axial_profile", {}),
            "preliminary": preliminary,
            "route_review": revision,
            "stock": stock,
            "blank": blank,
            "operation_kinds": {
                key: title for key, (title, _) in KINDS.items()
            },
            "history": [],
            "corrections": len(set(removed) | set(updates)),
            "model": client.model,
            "variant": variant_info,
            "surfaces": surfaces,
            "audit_status": audit_status,
            "findings": findings,
            "decisions": decisions,
            "operations": operations,
            "bound_refs": bound_refs,
            "evidence": {
                key: item for key, item in evidence.items() if key in refs
            },
            "checks": checks,
            "warning": warning,
            "sources_loaded": sources_loaded,
        }
    )

    def explain(task):
        return model_json(client, task, max_tokens=3500)

    explain_results(explain, draft)
    if retrieval:
        draft["retrieval"] = retrieval.report()
    return draft
