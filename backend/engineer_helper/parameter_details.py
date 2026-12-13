"""Attach supporting references and revision-aware alternatives to time inputs."""

from .metric_parameters import link_input, trace_metrics
from .parameters import derive
from .time_coverage import input_steps
from .turning_norms import CITATION, SOURCE, transition_minutes

ALTERNATIVES = {
    "batch_size": "Пересчитать по фактической партии из заказа",
    "before": "Проверить размер заготовки или выход предшествующего перехода",
    "after": "Сопоставить с допуском и припуском на следующую обработку",
    "length": "Проверить границы по соседним осевым размерам",
    "count": "Сверить количество по отдельной выноске группы",
    "approach": "Уточнить подвод по карте наладки",
    "overrun": "Уточнить выход инструмента по карте наладки",
    "feed": "Проверить другую допустимую ступень подачи по паспорту",
    "passes": "Сравнить с разбивкой по карте технолога",
    "speed": "Сверить с картой конкретной пластины и состоянием материала",
    "setup_total": "Сравнить с раздельной подготовкой и завершением наладки",
    "service_rest_percent": "Проверить норматив обслуживания и отдыха предприятия",
    "auxiliary": "Сравнить с хронометражем неперекрываемых действий",
}


def input_values(fields):
    values = {}
    for key in ("auxiliary", "service", "rest", "service_rest_percent"):
        values[f"operation.{key}"] = fields.get(key)
    values["order.batch_size"] = fields.get("batch_size")
    for i, setup in enumerate(fields.get("setups", []), 1):
        for key in ("prepare", "finish", "setup_total"):
            values[f"setup.{i}.{key}"] = setup.get(key)
        for j, step in enumerate(setup["transitions"], 1):
            for key, value in step.items():
                values[f"step.{i}.{j}.{key}"] = value
    return values


def record_edits(operation, previous, fields):
    if not fields.get("scenario"):
        operation.pop("engineer_inputs", None)
        return
    old = input_values(previous)
    edited = set(operation.get("engineer_inputs", []))
    for key, value in input_values(fields).items():
        if value is not None and value != old.get(key):
            edited.add(key)
    operation["engineer_inputs"] = sorted(edited)


def trace_dimensions(graph, calculation, evidence):
    for (i, j), step, result in input_steps(calculation):
        prefix = f"step.{i + 1}.{j + 1}."
        refs = [
            zone["drawing_ref"]
            for zone in step.get("zones") or [step]
            if zone.get("drawing_ref") in evidence
        ]
        if step.get("action_refs"):
            refs = [key for key in step["action_refs"] if key in evidence]
            graph[prefix + "minutes"]["drawing_refs"] = refs
            graph[prefix + "count"]["reason"] = (
                f"Зон {step['zones_count']} × повторений {step['repeats']}"
            )
        for key in ("before", "after", "count", "diameter"):
            item = graph.get(prefix + key)
            if item and refs:
                item["drawing_refs"] = refs
        for metric in result["metrics"]:
            if metric["name"] == "Припуск на сторону":
                key = "allowance"
                dependencies = ["before", "after"]
            elif metric["name"] == "Глубина за проход":
                key = "depth"
                dependencies = ["allowance", "passes"]
            elif metric["name"] == "Путь":
                key = "travel"
                dependencies = ["length", "approach", "overrun"]
            else:
                continue
            inputs = [
                prefix + field
                for field in dependencies
                if prefix + field in graph
            ]
            derive(
                graph,
                prefix + key,
                metric["value"],
                metric["unit"],
                metric["formula"],
                inputs,
            )
            graph[prefix + key]["drawing_refs"] = (
                refs
                if key != "travel"
                else list(step.get("length_source", {}).get("refs", []))
            )
        trace_metrics(graph, prefix, step, result)


def trace_action_counts(graph, calculation):
    rules = {
        "mount": "Одна установка на каждый установ",
        "remove": "Одно снятие на каждый установ",
        "change": "Число инструментов по условиям наладки минус один",
        "measure": "По одному измерению на переход без нормы из карты",
        "position": "Сумма произведений числа проходов и повторений",
    }
    for action in calculation["fields"].get("actions", []):
        name = action["action"]
        key = f"action.{name}.count"
        graph[key].update(
            origin="derived",
            reason=rules.get(name, "Один раз на общую наладку партии"),
            evidence_ids=["backend/engineer_helper/time_actions.py"],
        )
        if name != "position":
            continue
        for (i, j), step, _ in input_steps(calculation):
            if transition_minutes(step):
                continue
            for field in ("passes", "count"):
                link_input(graph, key, f"step.{i + 1}.{j + 1}.{field}")


def trace_supplements(graph, fields, calculation):
    basis = fields.get("time_basis", {})
    if basis.get("document") == CITATION:
        for key, item in graph.items():
            if item["origin"] != "model" or item["value"] is None:
                continue
            if key == "operation.service_rest_percent" or (
                key.endswith(".setup_total")
                and item["reason"].startswith(CITATION)
            ):
                item.update(origin="document", evidence_ids=[SOURCE])
    percent = "operation.service_rest_percent"
    if percent not in graph:
        return
    for metric in calculation["summary"]:
        label = metric["name"]
        names = {
            "Обслуживание": "service",
            "Отдых": "rest",
            "Обслуживание и отдых": "supplements",
        }
        if label not in names:
            continue
        key = "operation." + names[label]
        rate = key + "_percent"
        derive(
            graph,
            key,
            metric["value"],
            metric["unit"],
            metric["formula"],
            [
                "main",
                "operation.auxiliary",
                rate if rate in graph else percent,
            ],
        )
        graph[key]["affects"].append("piece")
        graph["piece"]["depends"].append(key)


def annotate_parameters(operation, graph, evidence):
    calculation = operation["calculation"]
    fields = calculation["fields"]
    trace_dimensions(graph, calculation, evidence)
    trace_action_counts(graph, calculation)
    trace_supplements(graph, fields, calculation)
    batch = graph["order.batch_size"]
    edits = set(operation.get("engineer_inputs", []))
    if (
        fields.get("batch_assumption")
        and batch["value"] == 10
        and "order.batch_size" not in edits
    ):
        batch.update(origin="document", evidence_ids=["docs/process-draft.md"])
    for key, item in graph.items():
        if item["origin"] == "derived" and "." in key:
            item["scope"], item["parameter"] = key.rsplit(".", 1)
        if key in edits and item["origin"] == "model":
            item["origin"] = "engineer"
            item["verify"] = "Проверить основание правки технолога"
        if item["status"] != "estimate" or item["origin"] == "derived":
            continue
        field = key.rsplit(".", 1)[-1]
        item.setdefault(
            "alternative",
            ALTERNATIVES.get(
                field, "Сопоставить с утверждённой картой предприятия"
            ),
        )
        if not item["verify"]:
            item["verify"] = "Сверить условия выбора с технологом"
