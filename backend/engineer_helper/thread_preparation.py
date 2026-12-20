"""Checked partial table for cut metric internal threads, never for forming taps."""

import math
import re
from copy import deepcopy

from .thread_labels import thread_callout

REFERENCE = "ГОСТ 19257-73, п. 1, таблица 1"
URL = "https://meganorm.ru/Data2/1/4294834/4294834071.htm"
# d: (coarse pitch, pilot nominal, upper deviation 6H, upper deviation 7H), mm.
ROWS = {
    3: (0.5, 2.50, 0.10, 0.14),
    4: (0.7, 3.30, 0.12, 0.16),
    5: (0.8, 4.20, 0.17, 0.22),
    6: (1.0, 4.95, 0.20, 0.26),
    8: (1.25, 6.70, 0.20, 0.26),
    10: (1.5, 8.43, 0.22, 0.30),
    12: (1.75, 10.20, 0.27, 0.36),
    14: (2.0, 11.90, 0.30, 0.40),
    16: (2.0, 13.90, 0.30, 0.40),
    18: (2.5, 15.35, 0.40, 0.53),
    20: (2.5, 17.35, 0.40, 0.53),
}
STEEL = re.compile(
    r"сталь\s+[а-яa-z0-9]+\s+гост\s*(?:4543-71|1050-88|380-94)",
    re.IGNORECASE,
)
TAPPING = re.compile(
    r"\bнарез\w*\s+(?:внутренн\w*\s+)?резьб|\bметчик\w*",
    re.IGNORECASE,
)


def normalized(text):
    return " ".join(text.casefold().replace("–", "-").split())


def material_ref(stock, evidence):
    material = normalized(stock.get("material") or "")
    if not STEEL.fullmatch(material):
        return None
    for ref in stock.get("drawing_refs", []):
        item = evidence.get(ref, {})
        if (
            item.get("status") == "extracted"
            and normalized(item.get("label", "")) == material
        ):
            return ref
    return None


def pilot_option(label, material_id):
    designation = thread_callout(label)
    if not material_id or not designation:
        return None
    diameter = designation["diameter_mm"]
    tolerance = designation["tolerance"]
    if diameter not in ROWS or tolerance not in ("6H", "7H"):
        return None
    pitch, nominal, upper6, upper7 = ROWS[diameter]
    if designation["pitch_mm"] not in (pitch, None):
        return None
    return {
        "id": f"19257-73/1/M{diameter}/{tolerance}",
        "source": REFERENCE,
        "url": URL,
        "material_ref": material_id,
        "diameter_mm": diameter,
        "pitch_mm": pitch,
        "pilot_mm": nominal,
        "upper_mm": upper6 if tolerance == "6H" else upper7,
        "process": "Нарезание внутренней резьбы режущим метчиком, крупный шаг",
    }


def plan_tapping(operations, evidence):
    """Expand explicit drilling and tapping work in the same setup, once per callout."""
    separate = {
        item["drawing_ref"]
        for op in operations
        if op["kind"] == "threading"
        for group in op.get("work", [])
        for item in group
    }
    for op in operations:
        if (
            op["kind"] != "drilling"
            or op.get("hold")
            or op.get("approval")
            or op.get("engineer_inputs")
            or not TAPPING.search(op.get("action", ""))
            or not op.get("work")
            or op.get("tapping_pairs")
        ):
            continue
        if not re.search(r"\b(?:про)?сверл", op["action"], re.IGNORECASE):
            continue
        items = [item for group in op["work"] for item in group]
        refs = [item.get("drawing_ref") for item in items]
        if len(refs) != len(set(refs)) or any(
            item.get("phase") for item in items
        ):
            continue
        groups = []
        pairs = []
        for setup, items in zip(op["setups"], op["work"], strict=True):
            group = []
            texts = []
            for item, text in zip(items, setup["transitions"], strict=True):
                ref = item["drawing_ref"]
                label = evidence.get(ref, {}).get("label", "")
                thread = thread_callout(label)
                if (
                    not thread
                    or not thread["tolerance"]
                    or ref in separate
                    or (thread["count"] or 1) != (item.get("count") or 1)
                    or item.get("zones")
                ):
                    group.append(item)
                    texts.append(text)
                    continue
                group.append({**item, "phase": "pilot"})
                group.append({**deepcopy(item), "phase": "tap"})
                texts.extend(
                    [
                        f"Сверление под резьбу · {label}",
                        f"Нарезание метчиком · {label}",
                    ]
                )
                pairs.append(ref)
            groups.append((group, texts))
        if not pairs or any(len(group) > 40 for group, _ in groups):
            continue
        op["tapping_pairs"] = pairs
        op["work"] = [group for group, _ in groups]
        for setup, (_, texts) in zip(op["setups"], groups, strict=True):
            setup["transitions"] = texts


def depth_groups(dimensions, box):
    """Offer dimensions drawn on one side of the same datum, without selecting a depth."""
    if not box:
        return []
    groups = {}
    for ref, dim in dimensions.items():
        if not dim.get("ends") or not dim.get("box"):
            continue
        axis = dim["axis"]
        along = 0 if axis == "horizontal" else 1
        across = 1 - along
        center = (box[along] + box[along + 2]) / 2
        low, high = dim["ends"]
        index = 0 if abs(center - low) < abs(center - high) else 1
        datum = dim["ends"][index]
        if dim["box"][across] > box[across + 2]:
            side = "below"
        elif dim["box"][across + 2] < box[across]:
            side = "above"
        else:
            continue
        if along == 1:
            side = "right" if side == "below" else "left"
        groups.setdefault((axis, datum, index, side), []).append(ref)

    candidates = []
    for (axis, datum, _, side), refs in groups.items():
        if len(refs) < 2:
            continue
        along = 0 if axis == "horizontal" else 1
        distance = abs(datum - (box[along] + box[along + 2]) / 2)
        candidates.append(
            {
                "axis": axis,
                "datum": datum,
                "side": side,
                "distance_px": distance,
                "lines": [
                    [ref, dimensions[ref]["mm"]]
                    for ref in sorted(refs, key=lambda k: dimensions[k]["mm"])
                ],
            }
        )
    if not candidates:
        return []
    nearest = min(item["distance_px"] for item in candidates)
    tolerance = max(box[2] - box[0], box[3] - box[1])
    return [
        item
        for item in candidates
        if item["distance_px"] <= nearest + tolerance
    ][:6]


def attach_options(requests, stock, evidence):
    material = material_ref(stock, evidence)
    for request in requests:
        if request["kind"] not in {"drilling", "threading"}:
            continue
        for item in request["steps"]:
            ref = item["drawing_ref"]
            label = item["labels"].get(ref, "")
            if item.get("phase") not in ("pilot", "tap"):
                continue
            if evidence.get(ref, {}).get("status") != "extracted":
                continue
            option = pilot_option(label, material)
            if option:
                item["pilot_option"] = option
                if item["phase"] == "tap":
                    item["depth_groups"] = depth_groups(
                        request.get("travel_dimensions", {}),
                        evidence[ref].get("box"),
                    )
                    if len(request["steps"]) == 2:
                        request["depth_groups"] = item["depth_groups"]


def surface_mode(kind, item):
    label = (item.get("label") or "").casefold()
    if kind == "turning":
        if re.search(r"\bотверсти\w*|\bотв\.", label):
            return "boring" if "растач" in label else "drilling"
        if re.match(r"(?:левый |правый )?тор(?:ец|цев)", label):
            return "facing"
        return "longitudinal"
    return kind


def method_for(kind, item):
    mode = surface_mode(kind, item)
    if mode in {"drilling", "boring"} and kind == "turning":
        return mode
    if kind == "drilling" and item.get("phase") == "tap":
        return "threading"
    return kind


def pilot_values(option, phase):
    pilot = option["pilot_mm"]
    target = option["diameter_mm"]
    if phase == "pilot":
        return {"diameter": pilot, "after": pilot}
    if phase == "tap":
        return {
            "before": pilot,
            "diameter": target,
            "after": target,
            "feed": option["pitch_mm"],
        }
    return {}


def numeric(value):
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def apply_pilot(step, request, raw):
    option = request.get("pilot_option")
    if not option or raw.get("thread_table_id") != option["id"]:
        return "Не подтверждена строка таблицы подготовки резьбы"
    if raw.get("thread_process") != "cut":
        return "Нужно подтвердить обработку режущим метчиком"
    if step["phase"] == "tap" and not step["internal"]:
        return "Нужно подтвердить внутреннюю резьбу"
    expected = pilot_values(option, step["phase"])
    for key, value in expected.items():
        if raw.get(key) is not None and numeric(raw[key]) != value:
            return f"{key} расходится с таблицей подготовки резьбы"
    step.update(expected)
    step["pilot_card"] = {**option, "values": expected}
    return ""


def checked_card(step, evidence):
    card = step.get("pilot_card", {})
    material = card.get("material_ref")
    stock = evidence.get(material, {})
    thread = evidence.get(step.get("drawing_ref"), {})
    if not STEEL.fullmatch(normalized(stock.get("label", ""))):
        return None
    if any(item.get("status") != "extracted" for item in (thread, stock)):
        return None
    option = pilot_option(thread.get("label", ""), material)
    if not option:
        return None
    values = pilot_values(option, step.get("phase"))
    if not values or card != {**option, "values": values}:
        return None
    if any(numeric(step.get(key)) != value for key, value in values.items()):
        return None
    return card


def verify_pair(pilot, tap):
    if (
        not pilot
        or pilot.get("phase") != "pilot"
        or any(
            tap.get(key) != pilot.get(key)
            for key in ("surface_id", "drawing_ref", "count")
        )
    ):
        return "Перед метчиком нужен переход сверления той же группы отверстий"
    if (
        not pilot.get("pilot_card")
        or not tap.get("pilot_card")
        or not tap.get("internal")
    ):
        return "Не подтверждены условия подготовки внутренней резьбы"
    if not pilot.get("after") or pilot.get("after") != tap.get("before"):
        return "Диаметр сверления не совпадает с подготовкой под метчик"
    hole_depth = numeric(pilot.get("length"))
    thread_depth = numeric(tap.get("length"))
    if not hole_depth or not thread_depth:
        return "Нужны глубины сверления и резьбы с раздельной привязкой"
    if thread_depth > hole_depth:
        return "Глубина резьбы превышает глубину сверления"
    if tap.get("hole_type") == "blind":
        drill_line = pilot.get("length_source", {})
        tap_line = tap.get("length_source", {})
        if drill_line.get("ends") and tap_line.get("ends"):
            shared = any(
                left == right
                for left, right in zip(
                    drill_line["ends"], tap_line["ends"], strict=True
                )
            )
            if not shared or drill_line.get("axis") != tap_line.get("axis"):
                return "Глубины сверления и резьбы требуют общей базы на одной оси"
        overrun = numeric(tap.get("overrun"))
        if (
            overrun is None
            or overrun <= 0
            or thread_depth + overrun >= hole_depth
        ):
            return "Для глухого отверстия нет запаса хода до дна"
    elif tap.get("hole_type") != "through":
        return "Уточнить глухое или сквозное отверстие"
    return ""
