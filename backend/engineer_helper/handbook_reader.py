"""Flexible read-only handbook queries, separate from normative cell selection."""

import re
from collections import Counter

from .knowledge_search import exact_search
from .plant_resources import check_text
from .transition_library import METHODS, TOPICS, search_handbook

WORD = re.compile(r"[а-яёa-z0-9]+", re.IGNORECASE)


def requested_topics(command):
    values = command.get("topics")
    if not isinstance(values, list):
        values = []
    result = []
    for value in (command.get("parameter"), command.get("topic"), *values[:5]):
        if not isinstance(value, str):
            continue
        name = value.rsplit(".", 1)[-1]
        if name in TOPICS and name not in result:
            result.append(name)
    return result[:3]


def stems(text):
    return {
        word[:5] if len(word) > 5 and word.isalpha() else word
        for word in WORD.findall(text.casefold())
        if len(word) >= 3 or word.isnumeric()
    }


def book_excerpt(text, terms):
    """Choose a contiguous window near the most query terms, including table headings."""
    if len(text) <= 650:
        return text
    starts = range(0, len(text), 260)
    best = max(
        starts,
        key=lambda start: len(
            terms.intersection(stems(text[start : start + 650]))
        ),
    )
    return ("… " if best else "") + text[best : best + 650]


def search_pages(store, method, query, *, limit=3):
    """Let the model search OCR freely within the permitted handbook editions."""
    terms = stems(query)
    if not terms:
        return []
    query_ids = exact_search(store, query, ["handbook"], 40)
    with store.connect() as db:
        records = db.execute(
            """SELECT p.id, p.text FROM passages p JOIN fragments f ON f.id=p.id
            JOIN active a ON a.edition=f.edition JOIN editions e ON e.id=f.edition
            WHERE json_extract(e.metadata,'$.kind')='handbook'
            AND (e.access=? OR e.access=?) AND (e.external OR NOT ?)
            ORDER BY p.id LIMIT 2000""",
            store.filters(),
        )
        scores = Counter()
        method_terms = stems(METHODS.get(method, ""))
        for record in records:
            text = record["text"]
            tokens = stems(text)
            overlap = terms & tokens
            if not overlap:
                continue
            score = 5 * len(overlap) + len(method_terms & tokens)
            if record["id"] in query_ids:
                score += 1 / (1 + query_ids.index(record["id"]))
            if "только массовое производство" in text.casefold():
                score /= 2
            scores[record["id"]] = score
    hits = []
    for key, _ in scores.most_common(limit + 5):
        row = store.fragment(key)
        if row.get("type") == "cell" or not row.get("page"):
            continue
        title = row["metadata"]["title"]
        hits.append(
            {
                "id": key,
                "document": title,
                "edition": row["metadata"]["edition"],
                "page": row["page"],
                "text": book_excerpt(row["text"], terms),
                "review_required": bool(row.get("review_required")),
                "use": "Методика для сверки. Числа из OCR не являются назначенной нормой.",
            }
        )
        if len(hits) >= limit:
            break
    return hits


def handbook_results(store, method, command, *, pages_only=False):
    topics = requested_topics(command)
    query = check_text(command.get("query"), 400)
    if not topics and not query:
        raise ValueError("Укажите поисковый запрос или тему справочника")
    question = query or " ".join(TOPICS[name] for name in topics)
    pages = search_pages(store, method, question)
    if pages_only:
        return {"matches": pages}
    hits = {}
    if pages:
        hits[pages[0]["id"]] = pages[0]
    for topic in topics:
        result = search_handbook(store, topic, method, query)
        for hit in result["matches"]:
            if hit["id"] not in hits:
                hits[hit["id"]] = hit
                break
    for hit in pages:
        hits.setdefault(hit["id"], hit)
    return {"matches": list(hits.values())[:3]}


def keep_readings(store, reply, log, results):
    """Retain model interpretations only for handbook pages actually sent."""
    if not isinstance(reply, dict):
        return
    notes = reply.get("readings")
    if not isinstance(notes, list):
        return
    opened = {
        event["result"].get("id")
        for event in results
        if event["result"].get("image_numbers")
    }
    for note in notes[:3]:
        if not isinstance(note, dict):
            continue
        key = check_text(note.get("id"), 80)
        method = check_text(note.get("method"), 450)
        verify = check_text(note.get("verify"), 300)
        if not method or not verify or key not in log["sent"]:
            continue
        try:
            item = store.fragment(key)
        except PermissionError:
            continue
        if item["metadata"]["kind"] != "handbook" or not item.get("page"):
            continue
        if note.get("applicable") is False:
            log.setdefault("not_applicable", {})[key] = {
                "page": item["page"],
                "document": item["metadata"]["title"],
                "reason": verify,
            }
            continue
        if note.get("applicable") is not True:
            continue
        if item.get("review_required") and key not in opened:
            log.setdefault("unverified_readings", []).append(key)
            continue
        log.setdefault("readings", {})[key] = {
            "id": key,
            "page": item["page"],
            "document": item["metadata"]["title"],
            "edition": item["metadata"]["edition"],
            "revision": item["revision"],
            "method": method,
            "verify": verify,
            "visual": key in opened,
            "use": "Интерпретация Qwen для оценки. Проверить у технолога.",
        }
