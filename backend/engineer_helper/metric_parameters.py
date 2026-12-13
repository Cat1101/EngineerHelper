"""Link intermediate numerical results back to the inputs of each transition."""

from .parameters import derive
from .turning_schedule import SETTINGS

METRICS = {
    "Частота вращения": ("rpm", ("speed", "diameter", "rpm_min", "rpm_limit")),
    "Скорость при n": ("actual_speed", ("diameter", "rpm")),
    "Скорость на конечном диаметре": ("end_speed", ("after", "rpm")),
    "Загрузки": ("loads", ("load", "count", "order.batch_size")),
    "Занятость оборудования": ("occupancy", ("cycle", "loads")),
}
PASS_METRICS = {
    "V до": ("start_speed", ("before", "rpm")),
    "V после": ("end_speed", ("after", "rpm")),
    "Vf": ("minute_feed", ("feed", "rpm")),
    "То": ("minutes", ("travel", "length", "count", "minute_feed")),
}


def link_input(graph, target, source):
    if source in graph and source not in graph[target]["depends"]:
        graph[target]["depends"].append(source)
        graph[source]["affects"].append(target)


def trace_metric(graph, key, metric, inputs):
    derive(
        graph,
        key,
        metric["value"],
        metric["unit"],
        metric["formula"],
        [field for field in inputs if field in graph],
    )


def trace_pass(graph, prefix, index, row, metrics):
    scope = f"{prefix}pass.{index}."
    for field, formula in (
        ("before", "Dдо − 2 × ap × (i − 1)"),
        ("after", "Dдо − 2 × ap × i"),
    ):
        derive(
            graph,
            scope + field,
            row[field],
            "мм",
            formula,
            [prefix + "before", prefix + "depth"],
        )
    for label, metric in metrics.items():
        if label.startswith("Ø"):
            inputs = [scope + "before", scope + "after", prefix + "speed"]
            inputs.extend(prefix + key for key in ("rpm_min", "rpm_limit"))
            trace_metric(graph, scope + "rpm", metric, inputs)
            graph[scope + "rpm"]["evidence_ids"] = [SETTINGS]
        elif label in PASS_METRICS:
            key, names = PASS_METRICS[label]
            inputs = [
                (
                    prefix
                    if name in {"feed", "travel", "length", "count"}
                    else scope
                )
                + name
                for name in names
            ]
            trace_metric(graph, scope + key, metric, inputs)
    link_input(graph, prefix + "main", scope + "minutes")
    return scope + "minute_feed"


def trace_metrics(graph, prefix, step, result):
    feeds = []
    grouped = {}
    for metric in result["metrics"]:
        name = metric["name"]
        if name.startswith("Проход "):
            number, label = name.removeprefix("Проход ").split(" · ", 1)
            grouped.setdefault(int(number), {})[label] = metric
        elif name in METRICS:
            key, fields = METRICS[name]
            inputs = [
                field if field.startswith("order.") else prefix + field
                for field in fields
            ]
            trace_metric(graph, prefix + key, metric, inputs)
    schedule = step.get("mode_table", {}).get("passes", [])
    for index, metrics in grouped.items():
        row = schedule[index - 1]
        feeds.append(trace_pass(graph, prefix, index, row, metrics))
    if not feeds:
        feeds = [prefix + "feed"]
        if step["method"] not in {"grinding", "splines"}:
            feeds.extend([prefix + "rpm", prefix + "teeth"])
    for metric in result["metrics"]:
        if metric["name"] == "Минутная подача":
            trace_metric(graph, prefix + "minute_feed", metric, feeds)
        if metric["name"] == "Основное время":
            graph[prefix + "main"]["reason"] = metric["formula"]
    for field in ("travel", "loads", "minute_feed"):
        link_input(graph, prefix + "main", prefix + field)
