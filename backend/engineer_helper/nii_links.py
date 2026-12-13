"""Link the existing turning calculator to the exact reviewed local edition."""

import math
from collections import defaultdict

from .knowledge_tables import applicability
from .nii_tables import EDITION
from .parameters import document_input, status_of
from .route_plan import positive
from .turning_norms import CITATION, transition_minutes


def turning_context(fields, stock):
    basis = fields["time_basis"]
    profile = fields.get("machine_table", {})
    limits = profile.get("limits", {})
    context = {
        **basis["conditions"],
        "production": "Мелкосерийное",
        "process": "turning",
        "swing": {"value": limits.get("swing_mm"), "unit": "мм"},
    }
    if profile.get("model") in {"1К625", "16К20"}:
        context["machine_group"] = "screw_cutting"
    if context.get("fixture") in {"chuck", "centres", "chuck_centre"}:
        context["fixture_group"] = "universal"
    powers = limits.get("power_kw")
    if powers:
        values = powers if isinstance(powers, list) else [powers]
        context["power_kw_in_range"] = all(
            4.5 <= item <= 14 for item in values
        )
    if basis.get("handling") and stock.get("round_mass"):
        context["mass"] = {"value": stock["round_mass"]["kg"], "unit": "кг"}
        context["stock_length"] = {"value": stock.get("length"), "unit": "мм"}
    return context


def components(fields, stock):
    basis = fields["time_basis"]
    context = turning_context(fields, stock)
    for name in ("service_percent", "rest_percent"):
        yield name, "operation", basis[name], context
    if positions := basis.get("batch_setups"):
        for index, (setup, position) in enumerate(
            zip(fields["setups"], positions, strict=True), 1
        ):
            if not setup.get("setup_total"):
                continue
            conditions = {
                **context,
                **{
                    name: position[name]
                    for name in ("complexity", "tool_count", "change_fixture")
                },
            }
            yield (
                "setup_total",
                f"setup.{index}",
                setup["setup_total"],
                conditions,
            )
        return
    if len(fields["setups"]) != 1 and not basis.get("shared_setup"):
        return
    setup = fields["setups"][0]
    if setup.get("setup_total") and setup["setup_reference"].startswith(
        CITATION
    ):
        for index, row in enumerate(fields["setups"], 1):
            yield "setup_total", f"setup.{index}", row["setup_total"], context
    if len(fields["setups"]) != 1:
        return
    if basis.get("handling"):
        yield (
            "handling_gross",
            "operation",
            basis["handling"]["gross"],
            context,
        )
    for index, step in enumerate(setup["transitions"], 1):
        item = transition_minutes(step)
        if not item:
            continue
        repeats = positive(step["passes"]) * positive(step["count"])
        conditions = {
            **context,
            "turning_class": step["turning_class"],
            "diameter": {"value": step["after"], "unit": "мм"},
            "length": {"value": step["length"], "unit": "мм"},
            "parallel": False,
        }
        yield (
            "transition_time",
            f"step.1.{index}",
            item[0] / repeats,
            conditions,
        )


class NiiIndex:
    def __init__(self, store):
        self.store = store
        self.cells = defaultdict(list)
        self.revision = None
        for meta in store.editions():
            if meta["format"] == "nii_html" and meta["sha256"] == EDITION:
                self.revision = meta["id"]
                for cell in store.preview(self.revision, limit=100):
                    self.cells[cell["parameter"]].append(cell)
                break

    def link(self, operation, stock):
        fields = operation.get("calculation", {}).get("fields", {})
        if (
            not self.revision
            or fields.get("time_basis", {}).get("document") != CITATION
        ):
            return
        if not any(
            meta["id"] == self.revision for meta in self.store.editions()
        ):
            return
        for name, scope, value, context in components(fields, stock):
            offered = [
                cell["id"]
                for cell in self.cells[name]
                if applicability(cell, context)["applicable"]
            ]
            if len(offered) != 1:
                continue
            key = offered[0]
            cell = applicability(self.store.fragment(key), context)
            if not cell["applicable"] or not math.isclose(
                cell["value"], value
            ):
                continue
            selected = document_input(
                name,
                scope,
                cell["unit"],
                {"evidence_id": key},
                offered,
                {key: {**cell, "scope": scope}}.get,
            )
            selected["conditions"] = context
            fields.setdefault("source_inputs", {})[scope + "." + name] = (
                selected
            )


def link_dependencies(graph, selected):
    key = selected["scope"] + "." + selected["parameter"]
    name = selected["parameter"]
    if name in {"service_percent", "rest_percent"}:
        target = "operation.service_rest_percent"
    elif name in {"handling_gross", "transition_time"}:
        target = "operation.auxiliary"
    else:
        return
    if target not in graph:
        return
    graph[key] = {
        **selected,
        "affects": [target],
        "status": "estimate",
        "verify": "Проверить допущения по условиям выбора карты",
    }
    destination = graph[target]
    destination["origin"] = "derived"
    destination["depends"].append(key)
    destination["status"] = status_of([destination, graph[key]])
