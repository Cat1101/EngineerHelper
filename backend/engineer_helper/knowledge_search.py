"""Hybrid lookup over reviewed, authorized fragments and numeric cells."""

import json
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from time import perf_counter

from .knowledge_store import canonical, digest
from .knowledge_tables import designation, lookup_table
from .knowledge_vectors import index_version, vector_search

TERMS = re.compile(r"[^\W_]+", re.UNICODE)


def exact_search(store, question, kinds, limit):
    variants = [question, designation(question)]
    variants.extend(
        re.findall(
            r"[MМ]\d+\s*[xх×]\s*\d+(?:[.,]\d+)?", question, re.IGNORECASE
        )
    )
    tokens = {}
    for value in variants:
        for term in TERMS.findall(value):
            if len(term) > 1 or term.isdigit():
                tokens[term.casefold()] = None
    if not tokens:
        return []
    query = " OR ".join(f'"{term}"' for term in list(tokens)[:32])
    with store.connect() as db:
        records = db.execute(
            """SELECT p.id, json_extract(e.metadata,'$.kind') AS kind
            FROM passages p JOIN fragments f ON f.id=p.id
            JOIN active a ON a.edition=f.edition JOIN editions e ON e.id=f.edition
            WHERE passages MATCH ? AND (e.access=? OR e.access=?)
            AND (e.external OR NOT ?) ORDER BY p.rank,p.id""",
            (query, *store.filters()),
        )
        result = []
        for record in records:
            if not kinds or record["kind"] in kinds:
                result.append(record["id"])
                if len(result) == limit:
                    break
        return result


def ranked_ids(*groups):
    scores = defaultdict(float)
    for group in groups:
        for rank, key in enumerate(group, 1):
            scores[key] += 1 / (60 + rank)
    return sorted(scores, key=scores.get, reverse=True)


def safe_hit(item):
    keys = (
        "id",
        "document_id",
        "revision",
        "key",
        "text",
        "page",
        "printed_page",
        "sheet",
        "row",
        "column",
        "unit",
        "value",
        "conditions",
        "raw",
        "rejected",
        "missing",
        "links",
        "notes",
        "review_required",
    )
    result = {key: item[key] for key in keys if key in item}
    result["edition"] = item["metadata"]["edition"]
    return result


def retrieve(store, request, encoder):
    question = request["question"]
    kinds = request["kinds"]
    limit = request["limit"]
    exact = exact_search(store, question, kinds, 40)
    vectors = []
    issues = []
    if encoder:
        try:
            vectors = vector_search(store, encoder, question, kinds, 40)
        except (sqlite3.Error, ValueError, RuntimeError, OSError) as exc:
            issues.append("Векторный поиск недоступен · " + str(exc))
    elif request["method"] != "fts":
        issues.append("Векторный поиск отключён")
    order = ranked_ids(exact, vectors)
    result = {"matches": [], "unknown": [], "rejected": [], "issues": issues}
    if request["parameter"] and request["method"] == "tables":
        data = lookup_table(
            store,
            request["parameter"],
            request["unit"],
            request["conditions"],
            kinds=kinds,
        )
        for group in ("matches", "unknown", "rejected"):
            available = {item["id"]: item for item in data[group]}
            ordered = ranked_ids(
                list(available), [key for key in order if key in available]
            )
            result[group] = [safe_hit(available[key]) for key in ordered]
        result["conflict"] = data["conflict"]
    else:
        for key in order:
            item = store.fragment(key)
            if (
                item.get("type") == "cell"
                and request["parameter"]
                and item["parameter"] != request["parameter"]
            ):
                continue
            result["matches"].append(safe_hit(item))
            if len(result["matches"]) >= limit:
                break
    return result


def search_knowledge(
    store,
    question,
    *,
    encoder=None,
    method="tables",
    kinds=(),
    parameter=None,
    unit=None,
    conditions=None,
    limit=5,
    cache=True,
):
    started = perf_counter()
    if (
        not question.strip()
        or len(question) > 1000
        or method not in {"fts", "hybrid", "tables"}
    ):
        raise ValueError("Проверьте вопрос или метод поиска")
    if method == "fts":
        encoder = None
    request = {
        "question": question,
        "method": method,
        "kinds": sorted(kinds),
        "conditions": conditions or {},
        "parameter": parameter,
        "unit": unit,
        "access": sorted(store.access),
        "external": store.external,
        "index": index_version(store, encoder),
        "limit": max(1, min(5, limit)),
    }
    key = digest(canonical(request).encode())
    with store.connect() as db:
        hit = (
            db.execute(
                "SELECT result FROM queries WHERE cache_key=? ORDER BY event DESC LIMIT 1",
                (key,),
            ).fetchone()
            if cache
            else None
        )
        result = (
            json.loads(hit[0]) if hit else retrieve(store, request, encoder)
        )
        if index_version(store, encoder) != request["index"]:
            raise ValueError("Изменилась редакция, повторите поиск")
        elapsed = perf_counter() - started
        event = db.execute(
            "INSERT INTO queries VALUES (NULL,?,?,?,?,?,?)",
            (
                None if result.get("issues") and encoder else key,
                canonical(request),
                canonical(result),
                elapsed,
                bool(hit),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
    return {
        **result,
        **{
            group: result[group][: request["limit"]]
            for group in ("matches", "unknown", "rejected")
        },
        "event": event.lastrowid,
        "seconds": elapsed,
        "cached": bool(hit),
        "index": request["index"],
    }
