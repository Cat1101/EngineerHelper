"""Bounded read-only retrieval with server-side selection and local replay."""

import math
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from time import perf_counter

from .handbook_reader import handbook_results, keep_readings, requested_topics
from .knowledge_search import search_knowledge
from .knowledge_store import KnowledgeStore, canonical
from .knowledge_tables import choose_cell, lookup_table
from .knowledge_vectors import index_version
from .machining_time import calculate_operation
from .nii_links import NiiIndex
from .plant_resources import MODEL_ERRORS, check_text
from .source_regions import open_source_region
from .time_assumptions import estimate_units
from .transition_library import (
    TOPICS,
    choose_transition,
    reference_context,
    transition_context,
    transition_targets,
)

TARGETS = {
    "setup_total": ("мин/партию", "setup.1"),
    "service_rest_percent": ("%", "operation"),
    "auxiliary": ("мин/шт.", "operation"),
}
TOOLS = (
    "search_handbook",
    "read_handbook",
    "search_knowledge",
    "lookup_table",
    "search_equipment",
    "search_warehouse",
    "open_source_region",
    "check_candidate",
)


@dataclass(frozen=True)
class SearchLimits:
    seconds: float = 180
    tokens: int = 48000
    rubles: float = 4
    rounds: int = 3
    visuals: int = 2
    prefetch: bool = True

    def __post_init__(self):
        for value in (self.seconds, self.tokens, self.rubles):
            if not math.isfinite(value) or value < 0:
                raise ValueError(
                    "Нужны конечные неотрицательные лимиты поиска"
                )
        if not 0 <= self.rounds <= 3 or not 0 <= self.visuals <= 2:
            raise ValueError("Разрешены до трёх раундов и двух сверок")


def command_signature(command):
    if command.get("tool") in ("search_handbook", "read_handbook"):
        return canonical(
            {
                "tool": command["tool"],
                "topics": requested_topics(command),
                "query": command.get("query"),
                "id": command.get("id"),
            }
        )
    keys = ("tool", "parameter", "kind", "query", "id", "evidence_id")
    if command.get("tool") == "lookup_table":
        keys = ("tool", "parameter", "kind")
    return canonical({key: command.get(key) for key in keys})


def outgoing_links(results):
    for event in results:
        output = event["result"]
        if output.get("id"):
            yield output["id"]
        for group in ("matches", "unknown", "rejected"):
            for hit in output.get(group, []):
                yield hit["id"]


def review_images(store, results, reply):
    """Compare transcriptions only against crops sent in this same round."""
    answers = reply.get("visual_checks") if isinstance(reply, dict) else None
    if not isinstance(answers, list):
        answers = []
    for event in results:
        output = event["result"]
        if not output.get("review_required") or not output.get(
            "image_numbers"
        ):
            continue
        key = output["id"]
        try:
            item = store.fragment(key)
        except (PermissionError, sqlite3.Error):
            yield {
                "id": key,
                "message": "OCR · редакция недоступна для сверки",
            }
            continue
        expected = item.get("raw") or item["text"]
        matches = [
            row
            for row in answers
            if isinstance(row, dict) and row.get("id") == key
        ]
        answer = matches[0] if len(matches) == 1 else {}
        reading = check_text(answer.get("reading"), 600)
        if not reading or answer.get("headers_match") is not True:
            reason = "Не подтверждены значение и заголовки"
        elif (
            item["metadata"]["kind"] == "handbook"
            and item.get("type") != "cell"
        ):
            line = " ".join(reading.split()).casefold()
            page = " ".join(str(expected).split()).casefold()
            reason = (
                "Строка найдена на странице, требуется проверка технолога"
                if len(line) >= 8 and line in page
                else "Не удалось сверить строку со страницей"
            )
        elif reading.strip() != str(expected).strip():
            reason = "Расхождение с оригиналом"
        else:
            reason = "Запись совпала, требуется проверка технолога"
        yield {
            "id": key,
            "reading": reading,
            "expected": expected if len(str(expected)) <= 600 else None,
            "message": f"OCR · {item['key']} · {reason}",
        }


def questions(calculation):
    grouped = defaultdict(list)
    for reason in calculation.get("missing", []):
        where, _, name = reason.rpartition(" · ")
        grouped[name].append(where or "операция")
    for i, setup in enumerate(
        calculation.get("fields", {}).get("setups", []), 1
    ):
        for j, step in enumerate(setup["transitions"], 1):
            for issue in step.get("issues", []):
                grouped[issue].append(f"{i}.{j}")
    return dict(grouped)


def missing_targets(fields):
    targets = []
    if not fields:
        return targets
    if fields.get("auxiliary") is None and not fields.get(
        "time_basis", {}
    ).get("handling"):
        targets.append("auxiliary")
    if all(
        fields.get(key) is None
        for key in ("service_rest_percent", "service", "rest")
    ):
        targets.append("service_rest_percent")
    if len(fields["setups"]) == 1 and all(
        fields["setups"][0].get(key) is None
        for key in ("prepare", "finish", "setup_total")
    ):
        targets.append("setup_total")
    return targets


def context_for(operation, stock):
    fields = operation["calculation"]["fields"]
    raw = operation.get("proposal", {})
    conditions = {
        name: raw.get(name)
        for name in (
            "fixture",
            "tool_count",
            "complexity",
            "change_fixture",
            "single_machine",
            "single_tool_cut",
            "clamping",
            "mechanical_feed",
        )
    }
    conditions.update(
        process=operation["kind"],
        material=stock.get("material"),
        machine=fields.get("machine_table", {}).get("model"),
        production="Мелкосерийное",
    )
    if stock.get("mass_kg"):
        conditions["mass"] = {"unit": "кг", "value": stock["mass_kg"]}
    return {
        key: value for key, value in conditions.items() if value is not None
    }


def apply_choice(fields, selected):
    target = selected["parameter"]
    if target not in missing_targets(fields) or selected["value"] <= 0:
        raise ValueError("Значение отсутствует или уже учтено")
    source = selected["source"]
    if source["conditions"].get("process") is None:
        raise ValueError("Не задана область применения методики")
    if target == "auxiliary" and source.get("includes_additions") is not False:
        raise ValueError(
            "Нужно подтверждение исключения обслуживания и отдыха"
        )
    address = f"{source['metadata']['title']} · {source['table']} · {source['row']}/{source['column']}"
    if target == "setup_total":
        fields["setups"][0].update(
            setup_total=selected["value"], setup_reference=address[:600]
        )
    else:
        fields[target] = selected["value"]
        fields["piece_reference"] = (
            address + " · " + fields.get("piece_reference", "")
        )[:600]
    fields.setdefault("source_inputs", {})[target] = selected


class RouteSearch:
    def __init__(self, store, encoder=None, limits=None, *, use_model=True):
        self.nii = NiiIndex(store)
        self.store = KnowledgeStore(
            store.path, access=store.access, external=True
        )
        self.encoder = encoder
        self.limits = limits or SearchLimits()
        self.requests = 0
        self.tokens = 0
        self.rubles = 0
        self.unpriced = False
        self.started = None
        self.version = index_version(self.store, encoder)
        self.use_model = use_model and bool(self.store.editions())
        self.references = {}
        with self.store.connect() as db:
            self.cell_names = {
                row[0]
                for row in db.execute(
                    """SELECT DISTINCT json_extract(f.payload,'$.parameter')
                    FROM fragments f JOIN active a ON a.edition=f.edition
                    JOIN editions e ON e.id=f.edition WHERE (e.access=? OR e.access=?)
                    AND (e.external OR NOT ?) AND json_extract(f.payload,'$.type')='cell'""",
                    self.store.filters(),
                )
            }

    def prepare_references(self, operations, stock=None):
        if (
            not self.use_model
            or not self.limits.rounds
            or not self.limits.prefetch
        ):
            return
        if not all(
            (self.limits.tokens, self.limits.rubles, self.limits.seconds)
        ):
            return
        for operation in operations:
            method = operation["kind"]
            key = (
                method,
                (stock or {}).get("material"),
                bool((stock or {}).get("round_mass")),
            )
            if key not in self.references:
                try:
                    self.references[key] = reference_context(
                        self.store, method, stock
                    )
                except (ValueError, PermissionError, sqlite3.Error, OSError):
                    self.references[key] = {}
            if (
                self.references[key]
                and index_version(self.store, self.encoder) == self.version
            ):
                operation["reference_context"] = self.references[key]

    def exhausted(self):
        return (
            self.unpriced
            or self.tokens >= self.limits.tokens
            or self.rubles >= self.limits.rubles
            or perf_counter() - self.started >= self.limits.seconds
        )

    def account(self, usage):
        if (
            not usage
            or usage.get("cost_rub") is None
            or usage.get("total_tokens") is None
        ):
            self.unpriced = True
            return
        self.tokens += int(usage["total_tokens"])
        self.rubles += float(usage["cost_rub"])

    def report(self):
        return {
            "index": self.version,
            "local_nii_revision": self.nii.revision,
            "requests": self.requests,
            "tokens": self.tokens,
            "cost_rub": None if self.unpriced else self.rubles,
            "seconds": self.elapsed if self.started else 0,
            "limits": vars(self.limits),
        }

    def execute(self, command, fields, context, offered, log, images):
        tool = command["tool"]
        if tool not in TOOLS:
            raise ValueError("Инструмент недоступен")
        if tool in {"open_source_region", "read_handbook"}:
            if log["visuals"] >= self.limits.visuals:
                raise ValueError("Лимит визуальных сверок")
            if tool == "read_handbook" and not command.get("id"):
                result = handbook_results(
                    self.store, context["process"], command, pages_only=True
                )
                if not result["matches"]:
                    return result
                key = result["matches"][0]["id"]
                offered.add(key)
            else:
                key = command["id"]
                if key not in log["sent"]:
                    raise ValueError("Ссылка вне отправленной выдачи")
                if (
                    tool == "read_handbook"
                    and self.store.fragment(key)["metadata"]["kind"]
                    != "handbook"
                ):
                    raise ValueError("Нужна страница справочника")
            region = open_source_region(self.store, key, offered=offered)
            self.append_region(region, images, log)
            return region
        target = command.get("parameter")
        if target is not None and not isinstance(target, str):
            raise TypeError("Требуется имя параметра")
        if tool == "search_handbook":
            result = handbook_results(self.store, context["process"], command)
            offered.update(item["id"] for item in result["matches"])
            return result
        transitions = transition_targets(fields)
        if target in transitions and tool == "check_candidate":
            item = choose_transition(
                self.store, target, command, offered, fields, context
            )
            return {
                "selected": item["evidence_ids"],
                "value": item["value"],
                "unit": item["unit"],
            }
        if (
            tool in {"lookup_table", "check_candidate"}
            and target not in missing_targets(fields)
            and target not in transitions
        ):
            raise ValueError("Неизвестный либо уже учтённый параметр")
        if tool == "check_candidate":
            unit, scope = TARGETS[target]
            item = choose_cell(
                self.store, target, scope, unit, command, offered, context
            )
            apply_choice(fields, item)
            return {
                "selected": item["evidence_ids"],
                "value": item["value"],
                "unit": unit,
            }
        kinds = {
            "search_warehouse": ["inventory"],
            "search_equipment": ["equipment", "passport"],
        }.get(tool, [])
        if not kinds and command.get("kind"):
            kinds = [check_text(command["kind"], 40)]
        table = tool == "lookup_table"
        unit = None
        if table and target in transitions:
            step, _, target, unit = transitions[target]
            context = transition_context(step, context, fields)
        elif table:
            unit = TARGETS[target][0]
        result = search_knowledge(
            self.store,
            check_text(command.get("query"), 400) or (target if table else ""),
            encoder=self.encoder,
            kinds=kinds,
            conditions=context,
            parameter=target if table else None,
            unit=unit,
        )
        remaining = 5
        for group in ("matches", "unknown", "rejected"):
            result[group] = result[group][:remaining]
            remaining -= len(result[group])
            for hit in result[group]:
                offered.add(hit["id"])
        return result

    def include_page(self, events, images, offered, log):
        """Deliver a requested handbook match before the final answer is due."""
        if log["visuals"] >= self.limits.visuals:
            return
        opened = {event["result"].get("id") for event in events}
        for event in events:
            if event["call"].get("tool") != "search_handbook":
                continue
            for hit in event["result"].get("matches", []):
                key = hit["id"]
                if (
                    key in opened
                    or key not in offered
                    or not hit.get("review_required")
                ):
                    continue
                try:
                    item = self.store.fragment(key)
                    if item["metadata"]["kind"] != "handbook":
                        continue
                    region = open_source_region(
                        self.store, key, offered=offered
                    )
                except (PermissionError, ValueError, sqlite3.Error, OSError):
                    continue
                if not region["images"]:
                    continue
                self.append_region(region, images, log)
                events.append(
                    {
                        "call": {
                            "tool": "read_handbook",
                            "id": key,
                            "prefetch": True,
                        },
                        "result": region,
                    }
                )
                return

    @staticmethod
    def append_region(region, images, log):
        log["visuals"] += 1
        start = len(images) + 1
        for view in region.pop("images"):
            images.append(
                {"type": "image_url", "image_url": {"url": view["image"]}}
            )
        region["image_numbers"] = list(range(start, len(images) + 1))

    def initial_tables(self, fields, context, offered, log):
        """Find eligible rows locally before the first choice by the model."""
        results = []
        for target in [*missing_targets(fields), *transition_targets(fields)]:
            if self.exhausted():
                break
            if (
                target.startswith("step.")
                and target.rsplit(".", 1)[-1] not in self.cell_names
            ):
                continue
            command = {"tool": "lookup_table", "parameter": target}
            try:
                output = self.execute(
                    command, fields, context, offered, log, []
                )
            except (ValueError, PermissionError, sqlite3.Error, OSError):
                log.setdefault("prefetch_errors", []).append(target)
                continue
            if target.startswith("step.") and not any(
                output.get(key) for key in ("matches", "unknown", "conflict")
            ):
                continue
            results.append({"call": command, "result": output})
        return results

    def protect_sources(self, operation, stock):
        fields = operation.get("calculation", {}).get("fields", {})
        if not self.use_model or not fields.get("scenario"):
            return
        context = context_for(operation, stock)
        blocked = set()
        for target in missing_targets(fields):
            if target not in self.cell_names:
                continue
            result = lookup_table(
                self.store, target, TARGETS[target][0], context
            )
            if result["matches"] or result["conflict"]:
                blocked.add(target)
        for i, setup in enumerate(fields["setups"], 1):
            for j, step in enumerate(setup["transitions"], 1):
                assumptions = step.get("assumptions", {})
                for name, unit in estimate_units(step).items():
                    if name not in self.cell_names:
                        continue
                    if step.get(name) is not None and name not in assumptions:
                        continue
                    conditions = transition_context(step, context, fields)
                    result = lookup_table(self.store, name, unit, conditions)
                    if not result["matches"] and not result["conflict"]:
                        continue
                    if name in assumptions:
                        assumptions.pop(name)
                        step[name] = None
                    step.setdefault("blocked_by_source", []).append(name)
                    blocked.add(f"step.{i}.{j}.{name}")
        if blocked:
            fields["blocked_by_source"] = sorted(blocked)
            operation["calculation"] = calculate_operation(fields)

    def run(self, ask, operation, stock):
        before = self.requests, self.tokens, self.rubles
        started = perf_counter()
        try:
            self.search_operation(ask, operation, stock)
            self.protect_sources(operation, stock)
            self.nii.link(operation, stock)
        finally:
            now = perf_counter()
            self.elapsed = now - self.started
            operation["retrieval"].update(
                requests=self.requests - before[0],
                tokens=self.tokens - before[1],
                cost_rub=None
                if self.unpriced and self.requests > before[0]
                else self.rubles - before[2],
                seconds=now - started,
            )

    def search_operation(self, ask, operation, stock):
        if self.started is None:
            self.started = perf_counter()
        calculation = operation.get("calculation", {})
        initial = (
            questions(calculation)
            if calculation
            else {"Нет входных данных": ["операция"]}
        )
        log = {
            "questions": initial,
            "events": [],
            "sent": [],
            "visuals": 0,
            "visual_checks": [],
            "stop": "Лимит раундов",
        }
        operation["retrieval"] = log
        fields = calculation.get("fields", {})
        if not self.use_model:
            log["stop"] = "Локальный режим поиска по справочникам"
            log["remaining"] = initial
            return
        if not initial or not (
            missing_targets(fields) or transition_targets(fields)
        ):
            log["stop"] = "Нет открытых вопросов для подключённых методик"
            log["remaining"] = initial
            return
        context = context_for(operation, stock)
        offered = set()
        seen = set()
        results = []
        images = []
        if self.limits.prefetch and self.limits.rounds:
            results = self.initial_tables(fields, context, offered, log)
            log["initial_tables"] = results
            seen.update(command_signature(event["call"]) for event in results)
        for index in range(self.limits.rounds):
            if self.exhausted():
                log["stop"] = "Бюджет поиска исчерпан или расход неизвестен"
                break
            if index_version(self.store, self.encoder) != self.version:
                log["stop"] = "Изменилась редакция, повторить поиск"
                break
            task = {
                "stage": "knowledge",
                "operation": operation["number"],
                "action": operation.get("action"),
                "rounds_left": self.limits.rounds - index - 1,
                "visuals_left": self.limits.visuals - log["visuals"],
                "reading_pages": bool(images),
                "conditions": context,
                "questions": initial,
                "parameters": [
                    *missing_targets(fields),
                    *transition_targets(fields),
                ],
                "topics": sorted(TOPICS),
                "results": results,
            }
            log["sent"].extend(outgoing_links(results))
            self.requests += 1
            try:
                reply, usage = ask(
                    task, images, min(1200, self.limits.tokens - self.tokens)
                )
                self.account(usage)
                if index_version(self.store, self.encoder) != self.version:
                    log["stop"] = "Изменилась редакция, повторить поиск"
                    break
                log["visual_checks"].extend(
                    review_images(self.store, results, reply)
                )
                keep_readings(self.store, reply, log, results)
            except MODEL_ERRORS:
                self.unpriced = True
                log["stop"] = "Ошибка API, сохранены локальные основания"
                break
            images = []
            results = []
            commands = reply.get("calls") if isinstance(reply, dict) else None
            if not isinstance(commands, list):
                commands = []
            for command in commands[:5]:
                if not isinstance(command, dict):
                    continue
                if not task["rounds_left"] and command.get("tool") in (
                    "read_handbook",
                    "open_source_region",
                ):
                    log.setdefault("deferred_views", []).append(command)
                    continue
                if (
                    command.get("tool") == "check_candidate"
                    and command.get("evidence_id") not in log["sent"]
                ):
                    results.append(
                        {
                            "call": command,
                            "result": {
                                "error": "Ссылка вне отправленной выдачи"
                            },
                        }
                    )
                    continue
                signature = command_signature(command)
                if signature in seen:
                    continue
                seen.add(signature)
                try:
                    output = self.execute(
                        command, fields, context, offered, log, images
                    )
                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    PermissionError,
                    sqlite3.Error,
                    OSError,
                ) as exc:
                    output = {"error": str(exc)}
                results.append({"call": command, "result": output})
            if (
                task["rounds_left"] == 1
                and self.limits.prefetch
                and not self.exhausted()
            ):
                self.include_page(results, images, offered, log)
            log["events"].append(results)
            if not missing_targets(fields) and not transition_targets(fields):
                log["stop"] = "Все доступные параметры найдены"
                break
            if not results:
                log["stop"] = "Нет новых данных"
                break
        operation["calculation"] = calculate_operation(fields)
        log["remaining"] = questions(operation["calculation"])
