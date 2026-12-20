"""Verify proposed transition resources against the local search results."""

import re

from .norm_sources import machine_table, table_values
from .plant_resources import check_text
from .route_plan import positive
from .thread_labels import external_thread_callout, thread_callout
from .time_coverage import CUTTING
from .turning_norms import model_profile


def incompatibility(item, callout, method, step):
    if not item.get("quantity") or item["quantity"] <= 0:
        return "Нет положительного остатка"
    name = item["name"].casefold()
    if method == "threading" and callout:
        if step.get("phase") == "tap" and (
            "метчик" not in name
            or re.search(r"бесструж|раскат|формующ|выдавлив", name)
        ):
            return "Для этой строки нужен режущий метчик"
        if (callout.get("tolerance") or "").endswith(
            ("g", "h")
        ) and "метчик" in name:
            return "Метчик не подходит для наружной резьбы"
        thread = item.get("thread", {})
        if not callout["pitch_mm"] and thread.get("pitch_mm") != positive(
            step.get("feed")
        ):
            return "Проверить шаг инструмента по принятой подаче"
        for key in ("diameter_mm", "pitch_mm"):
            if callout[key] and callout[key] != thread.get(key):
                return "Диаметр или шаг метчика не совпадает с выноской"
        tolerance = thread.get("tolerance")
        if (
            tolerance
            and callout["tolerance"]
            and tolerance != callout["tolerance"]
        ):
            return "Не совпадает поле допуска метчика"
    if method == "drilling":
        if "сверл" not in name:
            return "Не сверло"
        diameter = positive(step.get("diameter"))
        if not diameter or not includes_number(name, diameter):
            return "Диаметр сверла не подтверждён"
    if method == "turning" and "отрезн" in name:
        return "Отрезной резец не подтверждает обработку профиля"
    if method == "turning" and step.get("cut") and "проходн" not in name:
        return "Не подтверждён проходной резец для продольного точения"
    return ""


def includes_number(text, target):
    return any(
        positive(token) == target
        for token in re.findall(r"\d+(?:[.,]\d+)?", text)
    )


def tool_review(operation, step, raw, label):
    method = step["method"]
    if method not in CUTTING:
        return
    callout = external_thread_callout(label) or thread_callout(label)
    candidates = []
    rejected = {}
    for item in operation["sources"]:
        if item["kind"] != "xlsx":
            continue
        reason = incompatibility(item, callout, method, step)
        if reason:
            rejected[item["id"]] = reason
        else:
            candidates.append(item["id"])
    tool = raw.get("tool_id")
    basis = check_text(raw.get("tool_basis"), 400)
    if tool not in candidates or not basis:
        tool = None
    step["resource"] = {
        "tool_id": tool,
        "basis": basis,
        "rejected": rejected,
        "status": "stock_candidate"
        if tool
        else ("cooperation" if raw.get("cooperation") is True else "purchase"),
    }


def apply_machine(operation, row, fields, book, stock=None):
    selected = [
        item
        for item in operation.get("sources", [])
        if item["id"] in operation.get("machines", [])
    ]
    machine = next(
        (item for item in selected if item["id"] == row.get("machine_id")),
        None,
    )
    if not machine and len(selected) == 1 and not row.get("machine_id"):
        machine = selected[0]
    if not machine:
        return
    text = machine["text"]
    bounds = {}
    for key, pattern in (
        ("rpm_limit", r"об\s*/\s*мин|мин[-−]1"),
        ("feed_limit", r"мм\s*/\s*мин"),
        ("capacity", r"(?:высота центров|диаметр сверления).*мм"),
    ):
        value = positive(row.get(key))
        quote = check_text(row.get(key + "_quote"), 250)
        if (
            value
            and quote
            and quote in text
            and re.search(pattern, quote, re.IGNORECASE)
            and includes_number(quote, value)
        ):
            bounds[key] = value
    fields["machine_id"] = machine["id"]
    profile = machine_table(text, book) or model_profile(text)
    if profile:
        fields["machine_table"] = profile
        bounds.update(profile["limits"])
    steel = "стал" in (stock or {}).get("material", "").casefold()
    fields["limits"] = bounds
    for setup in fields["setups"]:
        for step in setup["transitions"]:
            for key in (
                "rpm_limit",
                "feed_limit",
                "rpm_min",
                "rpm_steps",
                "stroke_mm",
            ):
                if key in bounds:
                    step[key] = bounds[key]
            if (
                step.get("method") == "drilling"
                and steel
                and "steel_drill_mm" in bounds
            ):
                step["diameter_limit"] = bounds["steel_drill_mm"]
            if operation["kind"] == "splines" and "cutter_mm" in bounds:
                step["diameter_limit"] = bounds["cutter_mm"]
            if (
                operation["kind"] == "turning"
                and step["method"]
                in {
                    "drilling",
                    "boring",
                }
                and (
                    not bounds.get("steel_drill_mm")
                    or step["method"] == "boring"
                )
            ):
                step.setdefault("issues", []).append(
                    "Подтвердите возможность обработки отверстия на выбранном станке"
                )
            if step["method"] == "turning" and "swing_mm" in bounds:
                step["diameter_limit"] = bounds["swing_mm"]
    if not book:
        return
    if (
        operation["kind"] == "turning"
        and profile
        and profile["model"] in {"16К20", "1К625"}
    ):
        return
    fixture = check_text(row.get("fixture"), 40)
    tools = positive(row.get("tool_count"))
    if "steel_drill_mm" in bounds and steel:
        bounds["capacity"] = bounds["steel_drill_mm"]
    kind = operation["kind"]
    if kind == "splines" and not re.search(
        r"шлице[\s-]*фрез|5350А", text, re.IGNORECASE
    ):
        return
    if kind == "drilling" and not re.search(
        r"(?:вертикально|радиально)[\s-]*сверл|2Н135", text, re.IGNORECASE
    ):
        return
    mechanical_feed = (
        row.get("mechanical_feed") is True
        or fixture == "radial_two_bolts"
        and row.get("mechanical_feed") is not False
    )
    capacity = bounds.get("capacity")
    if kind == "drilling" and "steel_drill_mm" in bounds:
        # This is the machine class in tables 6.1 and 6.4, not a limit for cast iron.
        capacity = bounds["steel_drill_mm"]
    cells = table_values(
        kind, fixture, capacity, tools, mechanical_feed=mechanical_feed
    )
    if not cells:
        return
    fields["norms"] = []
    for page, table, value, unit in cells:
        if unit == "мин" and len(fields["setups"]) != 1:
            continue
        reference = f"{book['document']}, с. {page}, табл. {table}"
        fields["norms"].append(
            {
                **book,
                "page": page,
                "table": table,
                "unit": unit,
                "value": value,
                "fixture": fixture,
                "tool_count": tools,
                "capacity": capacity,
                "mechanical_feed": mechanical_feed
                if kind == "drilling"
                else None,
            }
        )
        if unit == "%":
            fields.update(
                service=None,
                rest=None,
                service_rest_percent=value,
                piece_reference=(
                    reference + " · " + fields["piece_reference"]
                )[:600],
            )
        else:
            setup = fields["setups"][0]
            setup.update(
                prepare=value,
                setup_reference=(
                    reference
                    + " · только наладка. "
                    + setup["setup_reference"]
                )[:600],
            )
