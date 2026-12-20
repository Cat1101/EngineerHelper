"""Bind preliminary operations to individual drawing locations and stock."""

import math
import re
from copy import deepcopy

from .finishing_allowance import allowance_issue, declared_allowance
from .plant_resources import check_text
from .surfaces import known_ids
from .thread_preparation import plan_tapping
from .time_coverage import CUTTING, final_interval

GROUP = re.compile(r"(\d+)\s*(?:отв|сфер|паз|шт)", re.IGNORECASE)


def positive(value):
    text = str(value).strip().replace(",", ".")
    if re.fullmatch(r"\d{1,7}(?:\.\d{1,8})?", text) and float(text) > 0:
        return float(text)
    return None


def round_stock_mass(stock, evidence):
    diameter = stock["diameter"]
    length = stock["length"]
    if not diameter or not length:
        return None
    labels = [evidence[key]["label"] for key in stock["drawing_refs"]]
    grade = re.compile(r"(?<!\w)38Х2МЮА(?!\w)", re.IGNORECASE)
    if not grade.search(stock["material"]) or not any(
        grade.search(text) for text in labels
    ):
        return None
    density = 7710
    return {
        "kg": math.pi * diameter**2 * length * density / 4e9,
        "density": density,
        "source": "https://specsplav.ru/marochnik-stalej/stal-38h2myua/",
        "reference": "СпецСплав, 38Х2МЮА · физические свойства при 20 °C",
        "formula": "π × D² × L × ρ / (4 × 10⁹), мм и кг/м³",
    }


def stock_review(plan, evidence, sources):
    raw = plan.get("stock")
    if not isinstance(raw, dict):
        raw = {}
    stock = {
        key: check_text(raw.get(key), 450)
        for key in (
            "material",
            "form",
            "dimensions",
            "tolerance",
            "basis",
            "mass_basis",
        )
    }
    for key in ("diameter", "length", "mass_kg", "finished_kg"):
        stock[key] = positive(raw.get(key))
    stock["drawing_refs"] = known_ids(raw.get("drawing_refs"), evidence)
    limit = sources.get(stock["form"], {})
    stock["capability"] = limit
    stock["within_limits"] = None
    gaps = []
    for field, title in (
        ("material", "материал"),
        ("dimensions", "размеры"),
        ("basis", "основание выбора"),
        ("tolerance", "допуск заготовки"),
        ("drawing_refs", "привязка к чертежу"),
    ):
        if not stock[field]:
            gaps.append("Уточнить " + title)
    if not limit:
        gaps.append("Нет диапазона участка для этой заготовки")
    if stock["form"] == "casting":
        mass = stock["mass_kg"]
        if not mass or not stock["mass_basis"]:
            gaps.append("Нужны масса исходной отливки и её основание")
        elif stock["finished_kg"] and mass <= stock["finished_kg"]:
            gaps.append("Масса отливки должна учитывать удаляемый металл")
        elif limit:
            stock["within_limits"] = limit["min_kg"] <= mass <= limit["max_kg"]
        material = stock["material"].replace(" ", "").upper()
        if limit and not any(
            grade.replace(" ", "") in material for grade in limit["materials"]
        ):
            gaps.append("Подтвердить сплав у литейного участка")
    elif stock["form"] == "round":
        diameter, length = stock["diameter"], stock["length"]
        if mass := round_stock_mass(stock, evidence):
            stock["round_mass"] = mass
            stock["mass_kg"] = mass["kg"]
            stock["mass_basis"] = (
                f"Сценарий сплошного прутка · {mass['formula']}. "
                f"{mass['reference']}, ρ = {mass['density']} кг/м³. {mass['source']}"
            )
            if stock["finished_kg"] and mass["kg"] <= stock["finished_kg"]:
                gaps.append("Масса проката не учитывает удаляемый металл")
                stock.pop("round_mass")
        if not diameter or not length:
            gaps.append("Уточнить исходные диаметр и длину проката")
        elif limit:
            stock["within_limits"] = diameter >= limit["min_mm"] and any(
                diameter <= width and length <= size
                for width, size in limit["limits_mm"]
            )
    if stock["within_limits"] is False:
        gaps.append("За пределами возможностей участка, проверить кооперацию")
    stock["missing"] = gaps
    stock["status"] = "incomplete" if gaps else "estimate"
    return stock


def grouped_refs(surface, evidence):
    return [
        key
        for key in surface["dimension_refs"]
        if GROUP.search(evidence[key]["label"])
    ]


def work_items(operation, surface, evidence):
    refs = surface["dimension_refs"]
    grouped = grouped_refs(surface, evidence)
    for key in grouped or refs[:1]:
        match = GROUP.search(evidence[key]["label"])
        yield {
            "surface_id": surface["id"],
            "drawing_ref": key,
            "count": int(match[1]) if match else None,
            "requirement_refs": surface["requirement_refs"],
            "label": surface["name"],
            "operation": operation["number"],
        }


def turning_work(items, raw, operation):
    phase = raw.get("turning_phase")
    if phase in ("rough", "finish"):
        operation["turning_phase"] = phase
    if phase == "rough":
        allowance = declared_allowance(operation.get("action"))
        if allowance:
            operation["finishing_allowance"] = allowance
    if not raw.get("common_pass"):
        return items
    reason = check_text(raw.get("common_basis"), 300)
    if (
        phase != "rough"
        or not reason
        or len(items) < 2
        or len({item["surface_id"] for item in items}) != len(items)
        or any(item["count"] for item in items)
        or (isinstance(raw.get("setups"), list) and len(raw["setups"]) > 1)
    ):
        operation.setdefault("checks", []).append(
            "Общий проход требует обоснования, одного установа и разных одиночных зон"
        )
        operation["hold"] = "Уточнить состав общего прохода"
        return items
    zones = [
        {"surface_id": item["surface_id"], "drawing_ref": item["drawing_ref"]}
        for item in items
    ]
    return [
        {
            **items[0],
            "zones": zones,
            "common_basis": reason,
            "label": "Общий черновой проход · "
            + ", ".join(item["label"] for item in items),
        }
    ]


def check_rough_stock(operation, stock, items, evidence):
    allowance = operation.get("finishing_allowance")
    if (
        not allowance
        or not isinstance(stock, dict)
        or stock.get("form") != "round"
    ):
        return
    diameter = positive(stock.get("diameter"))
    for item in items:
        for zone in item.get("zones") or [item]:
            ref = zone["drawing_ref"]
            target = final_interval(evidence[ref]["label"])
            issue = allowance_issue(allowance, target, diameter, None)
            if issue:
                message = f"{zone['surface_id']} / {ref} · {issue}"
                operation.setdefault("allowance_issues", []).append(message)
                operation.setdefault("checks", []).append(message)


def plan_work(plan, operations, surfaces, evidence, variant):
    by_id = {row["id"]: row for row in surfaces}
    for operation, raw in zip(operations, plan["operations"]):
        if operation["kind"] not in CUTTING:
            continue
        items = []
        for identity in operation["surface_ids"]:
            items.extend(work_items(operation, by_id[identity], evidence))
        if not items:
            continue
        if operation["kind"] == "turning":
            items = turning_work(items, raw, operation)
            check_rough_stock(operation, plan.get("stock"), items, evidence)
        requested = raw.get("setups")
        setups = []
        if isinstance(requested, list):
            for row in requested[:19]:
                if not isinstance(row, dict):
                    continue
                name = check_text(row.get("name"), 200)
                if not name or (variant and variant.conflicts(name)):
                    continue
                selected = known_ids(row.get("surface_ids"), by_id, limit=100)
                held = known_ids(row.get("clamped_ids"), by_id, limit=100)
                overlap = sorted(set(held).intersection(selected))
                if overlap and not operation.get("hold"):
                    operation["hold"] = (
                        "Одновременный зажим и обработка · "
                        + ", ".join(overlap)
                    )
                    operation["hold_scope"] = {
                        "reason": operation["hold"],
                        "surfaces": overlap,
                    }
                elif overlap:
                    operation.pop("hold_scope", None)
                group = [
                    item for item in items if item["surface_id"] in selected
                ]
                if group:
                    setups.append((name, group))
                    items = [item for item in items if item not in group]
        if items:
            setups.append((operation["setups"][0]["name"], items))
        operation["setups"] = []
        operation["work"] = []
        for name, group in setups:
            for start in range(0, len(group), 40):
                batch = group[start : start + 40]
                texts = [
                    f"{operation['title']} · {item['surface_id']} · "
                    f"{item['label']} · {evidence[item['drawing_ref']]['label']}"
                    for item in batch
                ]
                operation["setups"].append(
                    {"name": name, "transitions": texts}
                )
                operation["work"].append(batch)
    plan_tapping(operations, evidence)
    return deepcopy(operations)
