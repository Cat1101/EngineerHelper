import json
import logging
import os
from functools import lru_cache
from pathlib import Path

import requests

from .qwen import QwenClient, parse_response
from .thread_labels import thread_callout

TOOLS = {"search_equipment", "search_warehouse"}
MODEL_ERRORS = (ValueError, RuntimeError, TypeError, requests.RequestException)
LOGGER = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def resource_skill():
    path = Path(__file__).parent / "skills/plant-resources/SKILL.md"
    return path.read_text(encoding="utf-8")


def check_text(value, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        return ""
    return value.strip()


def find_sources(documents, catalog, searches):
    sources = []
    queries = []
    seen = {}
    for name, query, thread in searches:
        if name == "search_equipment":
            hits = documents.search(query, limit=4) if documents else []
            records = [{"kind": "pdf", **item} for item in hits]
        else:
            hits = catalog.find_inventory(query, thread=thread, limit=4)
            records = [{"kind": "xlsx", **item} for item in hits]
            if not hits and thread and thread["tolerance"]:
                without_tolerance = {**thread, "tolerance": None}
                candidates = catalog.find_inventory(
                    query, thread=without_tolerance, limit=12
                )
                records = [
                    {"kind": "xlsx", "match": "unknown_tolerance", **item}
                    for item in candidates
                    if item["thread"]["tolerance"] is None
                ][:4]
        queries.append(
            {
                "tool": name,
                "query": query,
                "matches": len(records),
                **({"thread": thread} if thread else {}),
            }
        )
        for record in records:
            if record["kind"] == "xlsx":
                location = record["source"]
                fingerprint = tuple(
                    location.get(key)
                    for key in (
                        "document",
                        "sheet",
                        "row",
                        "date",
                    )
                )
            else:
                fingerprint = (
                    record.get("source_id"),
                    record["page"],
                    record["text"],
                )
            if fingerprint in seen:
                existing = seen[fingerprint]
                for field in ("thread", "match"):
                    if field in record:
                        existing.setdefault(field, record[field])
                continue
            source = {"id": f"S{len(sources) + 1}", **record}
            seen[fingerprint] = source
            sources.append(source)
    return sources, queries


def lookup_plan(answer):
    calls = answer.get("searches") if isinstance(answer, dict) else None
    if not isinstance(calls, list):
        raise TypeError("В плане поиска ожидается список запросов.")
    plan = []
    for call in calls[:6]:
        if not isinstance(call, dict):
            continue
        name = call.get("tool")
        query = check_text(call.get("query"), 160)
        raw_thread = check_text(call.get("thread"), 60)
        thread = thread_callout(raw_thread) if raw_thread else None
        if not isinstance(name, str) or name not in TOOLS or not query:
            continue
        if name == "search_warehouse" and raw_thread and thread is None:
            continue
        request = (name, query, thread if name == "search_warehouse" else None)
        if request not in plan:
            plan.append(request)
    if not plan:
        raise ValueError("Qwen не вернула пригодные запросы к источникам.")
    return plan


def cited_advice(answer, sources):
    if not isinstance(answer, dict) or not isinstance(
        answer.get("items"), list
    ):
        raise TypeError("Qwen не вернула рекомендации в ожидаемой форме.")
    source_kinds = {source["id"]: source["kind"] for source in sources}
    items = []
    selected = answer.get("stock_ids")
    stock_ids = (
        [
            identity
            for identity in selected[:12]
            if isinstance(identity, str)
            and source_kinds.get(identity) == "xlsx"
        ]
        if isinstance(selected, list)
        else []
    )
    for item in answer["items"][:6]:
        if not isinstance(item, dict):
            continue
        ids = item.get("sources")
        if (
            isinstance(ids, list)
            and 1 <= len(ids) <= 6
            and all(
                isinstance(identity, str) and identity in source_kinds
                for identity in ids
            )
        ):
            warehouse = [
                identity
                for identity in ids
                if source_kinds[identity] == "xlsx"
            ]
            if warehouse:
                stock_ids.extend(warehouse)
            else:
                items.append({"sources": list(dict.fromkeys(ids))})
    checks = answer.get("checks")
    return {
        "items": items,
        "stock_ids": list(dict.fromkeys(stock_ids)),
        "checks": [
            text for item in checks[:6] if (text := check_text(item, 400))
        ]
        if isinstance(checks, list)
        else [],
    }


def ask_json(client, task):
    answer = client.complete(
        [
            {"role": "system", "content": resource_skill()},
            {"role": "user", "content": json.dumps(task, ensure_ascii=False)},
        ],
        json_object=True,
        max_tokens=4300 if task["stage"] == "answer" else 1600,
    )
    return parse_response(answer.get("content") or "")


def local_plan(question):
    return [
        ("search_equipment", question[:160], None),
        ("search_warehouse", question[:160], None),
    ]


def lookup_resources(
    documents, catalog, question, context, use_qwen, *, client=None
):
    plan = local_plan(question)
    result = {
        "question": question,
        "model": None,
        "advice": None,
        "error": None,
    }
    task = {"question": question, "drawing_context": context}
    if use_qwen:
        try:
            if client is None:
                client = QwenClient()
                client.model = os.getenv("QWEN_PLANT_MODEL") or client.model
            result["model"] = client.model
            plan = lookup_plan(ask_json(client, {**task, "stage": "plan"}))
        except MODEL_ERRORS as error:
            LOGGER.warning(
                "Plant search plan unavailable: %s", type(error).__name__
            )
            result["error"] = (
                "Qwen не подготовила поиск. Показаны локальные совпадения."
            )

    sources, queries = find_sources(documents, catalog, plan)
    if use_qwen and not result["error"] and sources:
        try:
            evidence = [
                {**source, "text": source["text"][:1600]}
                if source["kind"] == "pdf"
                else source
                for source in sources
            ]
            answer = ask_json(
                client, {**task, "stage": "answer", "sources": evidence}
            )
            result["advice"] = cited_advice(answer, sources)
            if not any(result["advice"].values()):
                result["error"] = (
                    "Qwen не привела подтверждённых рекомендаций."
                )
        except MODEL_ERRORS as error:
            LOGGER.warning(
                "Plant advice unavailable: %s", type(error).__name__
            )
            result["error"] = (
                "Qwen не собрала рекомендации. Источники доступны."
            )
    return {**result, "sources": sources, "queries": queries}
