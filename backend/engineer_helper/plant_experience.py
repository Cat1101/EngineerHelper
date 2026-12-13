"""Local-only approved examples, observations and reviewable plant decisions."""

import json
from collections import defaultdict
from datetime import datetime, timezone
from statistics import mean

from .knowledge_store import canonical, digest
from .knowledge_tables import designation
from .machining_time import calculate_operation
from .route_plan import positive
from .route_totals import summarize

SCHEMA = """
CREATE TABLE IF NOT EXISTS approved_routes (
    job TEXT PRIMARY KEY, split TEXT NOT NULL, recorded TEXT NOT NULL,
    approval TEXT NOT NULL, snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS examples (
    job TEXT REFERENCES approved_routes, number TEXT, process TEXT, scope TEXT,
    decision TEXT, data TEXT NOT NULL, PRIMARY KEY(job, number)
);
CREATE INDEX IF NOT EXISTS by_process ON examples(process, scope);
CREATE TABLE IF NOT EXISTS observations (
    job TEXT, number TEXT, minutes REAL NOT NULL, author TEXT NOT NULL,
    observed TEXT, reason TEXT, PRIMARY KEY(job,number,observed),
    FOREIGN KEY(job,number) REFERENCES examples(job,number)
);
CREATE TABLE IF NOT EXISTS publication_events (
    event INTEGER PRIMARY KEY, scope TEXT, decision TEXT, active INTEGER,
    author TEXT, reason TEXT, recorded TEXT
);
"""


def required(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 600:
        raise ValueError(f"Уточните поле {key}")
    return value.strip()


def now():
    return datetime.now(timezone.utc).isoformat()


def conditions(stock, operation, state):
    fields = operation.get("calculation", {}).get("fields", {})
    return {
        "material": designation(stock.get("material") or ""),
        "state": state,
        "process": operation["kind"],
        "production": "Мелкосерийное",
        "machine": fields.get("machine_table", {}).get("model"),
        "fixture": fields.get("time_basis", {})
        .get("conditions", {})
        .get("fixture"),
        "form": stock.get("form"),
        "dimensions": stock.get("dimensions"),
        "diameter": positive(stock.get("diameter")),
        "length": positive(stock.get("length")),
        "mass_kg": positive(stock.get("mass_kg")),
        "turning_phase": operation.get("turning_phase"),
        "zones": len(operation.get("surface_ids", [])),
    }


def decision_for(operation):
    decision = operation.get("time_decision")
    if not decision or decision["action"] not in {"accept", "source"}:
        return None
    references = operation["calculation"]["fields"].get("source_inputs", {})
    return canonical(
        {
            "action": decision["action"],
            "reason": required(decision, "reason"),
            "cells": sorted(
                item["source"]["id"] for item in references.values()
            ),
        }
    )


def archive(db, request):
    draft = request["draft"]
    approval = draft.get("approval")
    if (
        not approval
        or draft.get("status") != "approved"
        or draft.get("decisions_pending")
    ):
        raise ValueError("Нужен согласованный маршрут")
    for field in ("author", "at", "note"):
        required(approval, field)
    job = required(request, "job")
    state = required(request, "state")
    split = request.get("split")
    if split not in {"reference", "holdout"}:
        raise ValueError("Укажите назначение заказа")
    if not draft.get("parameter_version") or not draft["operations"]:
        raise ValueError("Требуется маршрут с происхождением параметров")
    if db.execute(
        "SELECT 1 FROM approved_routes WHERE job=?", (job,)
    ).fetchone():
        raise ValueError("Заказ уже зарегистрирован")
    snapshot = canonical(draft)
    for operation in draft["operations"]:
        if calculation := operation.get("calculation"):
            operation["calculation"] = calculate_operation(
                calculation["fields"]
            )
    standard = summarize(draft)
    if json.loads(canonical(standard)) != json.loads(
        canonical(draft["standard"])
    ):
        raise ValueError("Изменились итоги. Требуется повторное согласование")
    db.execute(
        "INSERT INTO approved_routes VALUES (?,?,?,?,?)",
        (job, split, now(), canonical(approval), snapshot),
    )
    for operation, row in zip(
        draft["operations"], standard["rows"], strict=True
    ):
        scope = conditions(draft["stock"], operation, state)
        if not scope["material"] or not scope["dimensions"]:
            raise ValueError("Укажите материал и размеры заготовки")
        data = {
            "scope": scope,
            "piece": row["piece"],
            "setup": row["setup"],
            "status": row["states"]["piece"],
            "machines": row["machines"],
            "decision": operation.get("time_decision"),
        }
        db.execute(
            "INSERT INTO examples VALUES (?,?,?,?,?,?)",
            (
                job,
                row["number"],
                operation["kind"],
                digest(canonical(scope).encode()),
                decision_for(operation),
                canonical(data),
            ),
        )
    return {"job": job, "operations": len(draft["operations"])}


def observe(db, request):
    job = required(request, "job")
    number = required(request, "number")
    minutes = positive(request.get("minutes"))
    if not minutes:
        raise ValueError("Укажите фактические минуты на одну деталь")
    observed = datetime.fromisoformat(
        required(request, "observed")
    ).isoformat()
    if not db.execute(
        "SELECT 1 FROM examples WHERE job=? AND number=?", (job, number)
    ).fetchone():
        raise ValueError("Не найден заказ или операция")
    if db.execute(
        "SELECT 1 FROM observations WHERE job=? AND number=? AND observed=?",
        (job, number, observed),
    ).fetchone():
        raise ValueError("Этот замер уже зарегистрирован")
    db.execute(
        "INSERT INTO observations VALUES (?,?,?,?,?,?)",
        (
            job,
            number,
            minutes,
            required(request, "author"),
            observed,
            required(request, "reason"),
        ),
    )
    return {"job": job, "number": number, "minutes": minutes}


def publication(db, scope, decision):
    if not decision:
        return None
    last = db.execute(
        "SELECT * FROM publication_events WHERE scope=? AND decision=? ORDER BY event DESC LIMIT 1",
        (scope, decision),
    ).fetchone()
    return dict(last) if last else None


def suggestions(db):
    rows = db.execute(
        """SELECT scope, decision, data, count(DISTINCT job) AS jobs
           FROM examples JOIN approved_routes USING(job)
           WHERE split='reference' AND decision IS NOT NULL
           GROUP BY scope,decision HAVING count(DISTINCT job)>=2"""
    )
    return [
        {
            "id": digest((row["scope"] + row["decision"]).encode()),
            "scope": row["scope"],
            "decision": row["decision"],
            "conditions": json.loads(row["data"])["scope"],
            "jobs": row["jobs"],
            "latest": publication(db, row["scope"], row["decision"]),
        }
        for row in rows
    ]


def publish(db, request):
    item = next(
        (row for row in suggestions(db) if row["id"] == request["id"]), None
    )
    if not item:
        raise ValueError("Нет повторяющихся решений в разных заказах")
    active = request["action"] == "publish"
    if bool((item["latest"] or {}).get("active")) == active:
        raise ValueError("Статус решения уже изменён")
    db.execute(
        "INSERT INTO publication_events VALUES (NULL,?,?,?,?,?,?)",
        (
            item["scope"],
            item["decision"],
            active,
            required(request, "author"),
            required(request, "reason"),
            now(),
        ),
    )
    return {"active": active}


def analogues(db, request):
    draft = request["draft"]
    operation = next(
        (
            op
            for op in draft["operations"]
            if op["number"] == request["number"]
        ),
        None,
    )
    if not operation:
        raise ValueError("Не найдена операция")
    context = conditions(draft["stock"], operation, required(request, "state"))
    rows = db.execute(
        """SELECT e.*, avg(o.minutes) AS actual, count(o.minutes) AS samples
           FROM examples e JOIN approved_routes USING(job)
           LEFT JOIN observations o USING(job,number)
           WHERE split='reference' AND process=? AND job<>?
           GROUP BY e.job,e.number ORDER BY e.job,e.number""",
        (operation["kind"], request.get("job", "")),
    )
    matches = []
    for row in rows:
        event = publication(db, row["scope"], row["decision"])
        if event and not event["active"]:
            continue
        data = json.loads(row["data"])
        scope = data["scope"]
        same = [
            key
            for key, value in context.items()
            if value not in (None, "") and value == scope[key]
        ]
        if "material" not in same or "form" not in same:
            continue
        changed = {
            key: [scope[key], value]
            for key, value in context.items()
            if key not in same and (value or scope[key])
        }
        matches.append(
            {
                "job": row["job"],
                "number": row["number"],
                "same": same,
                "different": changed,
                "piece": data["piece"],
                "status": data["status"],
                "actual": row["actual"],
                "samples": row["samples"],
                "machines": data["machines"],
                "decision": data["decision"]
                if event and not changed
                else None,
                "publication": event if not changed else None,
                "verify": "Пересчитать припуски, режимы, Тшт и Тпз для текущей геометрии и партии",
            }
        )
    return sorted(
        matches, key=lambda row: (len(row["different"]), -len(row["same"]))
    )[:5]


def validation(db):
    rows = db.execute(
        """SELECT job, process, number, data, count(minutes) AS samples,
                  avg(minutes) AS actual
           FROM examples JOIN approved_routes USING(job)
           LEFT JOIN observations USING(job,number)
           WHERE split='holdout' GROUP BY job,number ORDER BY process,job,number"""
    )
    by_process = defaultdict(list)
    for row in rows:
        data = json.loads(row["data"])
        piece = data["piece"]
        actual = row["actual"]
        error = None
        if piece is not None and actual is not None:
            error = piece - actual
        by_process[row["process"]].append(
            {
                "job": row["job"],
                "number": row["number"],
                "status": data["status"],
                "piece": piece,
                "actual": actual,
                "samples": row["samples"],
                "error_minutes": error,
            }
        )
    return [
        summarize_process(name, cases) for name, cases in by_process.items()
    ]


def summarize_process(name, cases):
    """Average observations within one operation before comparing operations."""
    paired = [case for case in cases if case["error_minutes"] is not None]
    errors = [case["error_minutes"] for case in paired]
    return {
        "process": name,
        "jobs": len({case["job"] for case in cases}),
        "paired_jobs": len({case["job"] for case in paired}),
        "total": len(cases),
        "operations": len(paired),
        "samples": sum(case["samples"] for case in cases),
        "missing_time": sum(case["piece"] is None for case in cases),
        "missing_observation": sum(case["actual"] is None for case in cases),
        "mae_minutes": mean(map(abs, errors)) if errors else None,
        "bias_minutes": mean(errors) if errors else None,
        "cases": cases,
    }


def experience(store, request):
    if store.external or "plant" not in store.access:
        raise PermissionError("Требуется локальный доступ предприятия")
    action = request["action"]
    with store.connect() as db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if action == "archive":
            return archive(db, request)
        if action == "observe":
            return observe(db, request)
        if action == "analogues":
            return {"matches": analogues(db, request)}
        if action == "review":
            return {"decisions": suggestions(db), "validation": validation(db)}
        if action in {"publish", "withdraw"}:
            return publish(db, request)
        raise ValueError("Неизвестное действие с архивом")
