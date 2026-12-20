"""Rebuild dependencies for a versioned operation from its saved inputs."""

from .nii_links import link_dependencies
from .parameters import derive, parameter, status_of
from .route_plan import positive
from .thread_preparation import checked_card
from .time_coverage import CUTTING, input_steps
from .time_holds import held
from .turning_norms import PASSPORT, model_profile
from .turning_schedule import CATALOG, SETTINGS, verified_passes

UNITS = {
    "batch_size": "шт.",
    "auxiliary": "мин/шт.",
    "service": "мин/шт.",
    "rest": "мин/шт.",
    "service_rest_percent": "%",
    "prepare": "мин/партию",
    "finish": "мин/партию",
    "setup_total": "мин/партию",
    "before": "мм",
    "after": "мм",
    "diameter": "мм",
    "length": "мм",
    "approach": "мм",
    "overrun": "мм",
    "count": "шт.",
    "load": "шт.",
    "passes": "проход",
    "speed": "м/мин",
    "teeth": "шт.",
    "cycle": "мин",
    "minutes": "мин",
    "rpm_min": "об/мин",
    "rpm_limit": "об/мин",
    "feed_limit": "мм/мин",
    "diameter_limit": "мм",
    "stroke_mm": "мм",
}
OUTPUTS = {
    "main": "Основное",
    "piece": "Тшт",
    "setup": "Тпз",
    "batch": "Партия",
    "unit": "Тшт-к",
}


def numeric(value):
    return (
        float(str(value).replace(",", "."))
        if value not in (None, "")
        else None
    )


def step_units(step):
    method = step["method"]
    if method not in CUTTING:
        keys = ["minutes", "count"]
        if method == "heat_treatment" or step.get("load"):
            keys.extend(["load", "cycle"])
        return {key: UNITS[key] for key in keys}
    keys = [
        "before",
        "after",
        "passes",
        "speed",
        "diameter",
        "length",
        "count",
    ]
    if "approach" in step or "overrun" in step:
        keys.extend(["approach", "overrun"])
    if method == "milling":
        keys.append("teeth")
    keys.extend(
        key
        for key in (
            "rpm_min",
            "rpm_limit",
            "feed_limit",
            "diameter_limit",
            "stroke_mm",
        )
        if step.get(key) not in (None, "")
    )
    units = {key: UNITS[key] for key in keys}
    units["feed"] = {
        "milling": "мм/зуб",
        "grinding": "мм/мин",
        "splines": "мм/мин",
    }.get(method, "мм/об")
    return units


def trace_assumption(item, row, name):
    assumption = row.get("assumptions", {}).get(name)
    if not assumption:
        return
    item["proposal"] = assumption
    if item["value"] != assumption["value"]:
        item["issues"].append("Допущение расходится с выбранным значением")
        item["status"] = "incomplete"
        return
    item.update(
        origin="model",
        alternative=assumption["alternative"],
        verify=assumption["verify"],
        reason=assumption["reason"],
        status="incomplete" if item["issues"] else "estimate",
    )
    if name == "minutes":
        item["action"] = assumption["action"]


def inputs(graph, row, scope, units, reference, scenario, proposal, evidence):
    if not isinstance(proposal, dict):
        proposal = {}
    keys = []
    for name, unit in units.items():
        key = scope + "." + name
        value = numeric(row.get(name))
        reason = row.get(reference) or ""
        origin = "model" if scenario else "engineer"
        verify = "Сверить основание и условия у технолога" if scenario else ""
        ids = []
        problems = []
        if name in row.get("pilot_card", {}).get("values", {}):
            card = checked_card(row, evidence)
            if not card:
                problems.append("Проверить строку подготовки резьбы и выноску")
            else:
                origin = "document"
                ids = [row["drawing_ref"], card["material_ref"]]
                reason = card["source"] + " · " + card["id"]
                verify = "Проверить подготовку отверстия и допуск под режущий метчик"
        if name == "length" and row.get("length_source"):
            length = row["length_source"]
            ids = length.get("refs", [])
            if not ids or any(ref not in evidence for ref in ids):
                problems.append("Нет выноски выбранного исполнения")
            elif value != length.get("mm"):
                problems.append("Длина расходится с привязкой")
            else:
                origin = "drawing"
                reason = length["reason"]
                verify = "Проверить привязку осевых размеров и базу отсчёта"
                if length.get("review_required"):
                    verify += " · сверить отклонения " + ", ".join(
                        length["review_required"]
                    )
        if row.get("mode_table") and name in {"speed", "feed", "passes"}:
            reason = row["mode_table"]["reference"]
            verify = (
                "Проверить материал, инструмент и доступные ступени станка"
            )
        assumption = row.get("assumptions", {}).get(name, {})
        graph[key] = parameter(
            name,
            scope,
            value,
            unit,
            origin,
            assumption.get("reason", reason),
            evidence=ids,
            conditional=scenario
            or bool(
                name == "length"
                and row.get("length_source", {}).get("review_required")
            ),
            verify=verify,
            proposal=proposal.get(name),
            issues=problems,
            zero_reason=assumption.get("zero_reason")
            or row.get("zero_reason")
            or "",
        )
        trace_assumption(graph[key], row, name)
        keys.append(key)
    return keys


def trace_turning_mode(graph, step, scope):
    """Attribute verified P3 choices while preserving the original proposals."""
    mode = step.get("mode_table") or {}
    if mode.get("trace_version") != 2:
        return
    if not verified_passes(step):
        for field in ("speed", "feed", "passes", "diameter"):
            item = graph[f"{scope}.{field}"]
            item["status"] = "incomplete"
            item["issues"].append("Не воспроизведён подбор режима")
        return
    profile = model_profile("1К625")
    for field, column in (
        ("rpm_min", "rpm_min"),
        ("rpm_limit", "rpm_limit"),
        ("diameter_limit", "swing_mm"),
    ):
        key = f"{scope}.{field}"
        item = graph.get(key)
        if not item or item["value"] != profile["limits"][column]:
            continue
        item.update(
            origin="document",
            reason=f"{profile['document']} · {profile['table']} · {column}",
            evidence_ids=[PASSPORT],
            verify="Подтвердить модель и исполнение станка",
            status="incomplete" if item["issues"] else "estimate",
        )
    diameter = graph[scope + ".diameter"]
    diameter.update(
        origin="derived",
        depends=[scope + ".before"],
        reason="Для наружного точения принят диаметр до прохода",
        status=status_of([diameter, graph[scope + ".before"]]),
    )
    graph[scope + ".before"]["affects"].append(scope + ".diameter")
    for field, reason in (
        ("speed", "Верхняя граница диапазона скорости пластины"),
        ("passes", "Разбивка съёма по глубине и доступным оборотам"),
        ("feed", "Первая допустимая ступень продольной подачи"),
    ):
        key = f"{scope}.{field}"
        item = graph[key]
        dependencies = [
            f"{scope}.{name}"
            for name in ("before", "after", "rpm_min", "rpm_limit")
        ]
        item.update(
            origin="derived",
            reason=f"{reason} · {mode['insert']} · {mode['reference']}",
            depends=dependencies,
            evidence_ids=[CATALOG, SETTINGS],
            status="incomplete" if item["issues"] else "estimate",
        )
        for dependency in dependencies:
            graph[dependency]["affects"].append(key)
        item["status"] = status_of(
            [item, *(graph[name] for name in dependencies)]
        )


def step_graph(graph, operation, evidence):
    calculation = operation["calculation"]
    fields = calculation["fields"]
    raw = operation.get("proposal", {}).get("steps", {})
    if not isinstance(raw, dict):
        raw = {}
    steps = []
    for (i, j), step, result in input_steps(calculation):
        index = f"{i + 1}.{j + 1}"
        scope = "step." + index
        dependencies = inputs(
            graph,
            step,
            scope,
            step_units(step),
            "mode_reference",
            fields.get("scenario"),
            raw.get(index, {}),
            evidence,
        )
        trace_turning_mode(graph, step, scope)
        if positive(step.get("load")) or step["method"] == "heat_treatment":
            dependencies.append("order.batch_size")
        key = scope + ".main"
        derive(
            graph,
            key,
            result["minutes"],
            "мин/шт.",
            "То перехода",
            dependencies,
            [
                *result["missing"],
                *step.get("issues", []),
                *(
                    [str(held(operation, step))]
                    if held(operation, step)
                    else []
                ),
            ],
        )
        steps.append(key)
    return steps


def setup_graph(graph, fields):
    keys = []
    for index, row in enumerate(fields["setups"], 1):
        names = (
            ["setup_total"]
            if row.get("setup_total")
            else ["prepare", "finish"]
        )
        keys.extend(
            inputs(
                graph,
                row,
                f"setup.{index}",
                {key: UNITS[key] for key in names},
                "setup_reference",
                fields.get("scenario"),
                {},
                {},
            )
        )
    return keys


def action_graph(graph, fields):
    dependencies = {}
    for action in fields.get("actions", []):
        name = action["action"]
        key = "action." + name
        seconds = key + ".seconds"
        count = key + ".count"
        for field, identifier, unit in (
            ("seconds", seconds, "с"),
            ("count", count, "шт."),
        ):
            graph[identifier] = parameter(
                field,
                key,
                action[field],
                unit,
                "model",
                action["reason"],
                verify=action["verify"],
                proposal=action[field],
            )
            graph[identifier]["alternative"] = action["alternative"]
        derive(
            graph,
            key,
            action["minutes"],
            "мин",
            "t × k / 60",
            [seconds, count],
        )
        target = "operation.auxiliary"
        if action["scope"] == "batch":
            index = action.get("setup_index", 1)
            component = (
                "finish" if name.split("_")[0] == "finish" else "prepare"
            )
            target = f"setup.{index}.{component}"
        dependencies.setdefault(target, []).append(key)
        if action["scope"] == "batch" and fields.get("time_basis", {}).get(
            "shared_setup"
        ):
            for index in range(2, len(fields["setups"]) + 1):
                other = target.replace("setup.1.", f"setup.{index}.")
                dependencies.setdefault(other, []).append(key)
    for target, keys in dependencies.items():
        if target not in graph:
            continue
        item = graph[target]
        item["depends"] = keys
        item["origin"] = "derived"
        item["status"] = status_of([item, *(graph[key] for key in keys)])
        for key in keys:
            graph[key]["affects"].append(target)


def trace_operation(operation, evidence, gaps):
    calculation = operation["calculation"]
    fields = calculation["fields"]
    scenario = fields.get("scenario")
    graph = {}
    batch = inputs(
        graph,
        fields,
        "order",
        {"batch_size": "шт."},
        "batch_reference",
        fields.get("batch_assumption", scenario),
        {},
        evidence,
    )
    steps = step_graph(graph, operation, evidence)
    setup = setup_graph(graph, fields)
    extras = (
        ["service_rest_percent"]
        if fields.get("service_rest_percent")
        else ["service", "rest"]
    )
    piece = inputs(
        graph,
        fields,
        "operation",
        {key: UNITS[key] for key in ["auxiliary", *extras]},
        "piece_reference",
        scenario,
        operation.get("proposal", {}),
        evidence,
    )
    action_graph(graph, fields)
    for selected in fields.get("source_inputs", {}).values():
        key = selected["scope"] + "." + selected["parameter"]
        if key not in graph:
            link_dependencies(graph, selected)
            continue
        if graph[key]["value"] == selected["value"]:
            graph[key] = {**selected, "affects": graph[key]["affects"]}
            if scenario:
                graph[key]["status"] = "estimate"
                graph[key]["verify"] = (
                    "Проверить допущения по условиям выбора карты"
                )
    summary = {item["name"]: item for item in calculation["summary"]}
    dependencies = {
        "main": steps,
        "piece": ["main", *piece],
        "setup": setup,
        "batch": ["piece", "setup", *batch],
        "unit": ["batch", *batch],
    }
    hard = [reason for reason in gaps if reason not in calculation["missing"]]
    for key, names in dependencies.items():
        item = summary[OUTPUTS[key]]
        derive(
            graph,
            key,
            item["value"],
            item["unit"],
            item["formula"],
            names,
            hard if key == "main" else [],
        )
        item["status"] = graph[key]["status"]
    calculation["parameters"] = graph
    calculation["status"] = status_of(
        [graph["piece"], graph["setup"], graph["unit"]]
    )
    return graph
