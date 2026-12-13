"""Versioned operation proposals and reviewed catalogue amendments."""

import json
from uuid import uuid4

from .work import WorkError, encoded, forbidden, identity, timestamp


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cowork_request(
            actor TEXT, key TEXT, payload TEXT NOT NULL, result TEXT NOT NULL,
            PRIMARY KEY(actor,key));
        CREATE TABLE IF NOT EXISTS cowork_operation(
            work_id TEXT, version INTEGER, region TEXT, data TEXT NOT NULL,
            PRIMARY KEY(work_id,version,region));
        CREATE TABLE IF NOT EXISTS cowork_change(
            id TEXT PRIMARY KEY, asset TEXT NOT NULL, revision INTEGER NOT NULL,
            data TEXT NOT NULL, confirmed_by TEXT, confirmed_at TEXT);
        CREATE INDEX IF NOT EXISTS cowork_asset ON cowork_change(asset,revision);
    """)


def once(db, account, key, payload, apply):
    if not 1 <= len(key) <= 128:
        raise ValueError("Укажите ключ запроса.")
    actor = identity(account)
    previous = db.execute(
        "SELECT payload,result FROM cowork_request WHERE actor=? AND key=?",
        (actor, key),
    ).fetchone()
    serialized = encoded(payload)
    if previous:
        if serialized != previous["payload"]:
            raise WorkError(
                409, "Этот ключ уже использован для другого запроса."
            )
        return json.loads(previous["result"])
    result = apply()
    db.execute(
        "INSERT INTO cowork_request VALUES(?,?,?,?)",
        (actor, key, serialized, encoded(result)),
    )
    return result


def operations(db, work_id, version):
    rows = db.execute(
        "SELECT region,data FROM cowork_operation WHERE work_id=? AND version=?",
        (work_id, version),
    )
    return {row["region"]: json.loads(row["data"]) for row in rows}


def carry_operations(db, work_id, version, previous, current, *, replace=None):
    """Keep proposals only while their original callout and binding survive."""
    proposals = operations(db, work_id, version - 1)
    if not proposals:
        return

    def bindings(snapshot):
        result = {}
        for row in snapshot["card"]["dimensions"]:
            region = row.get("region")
            if region in proposals and region in snapshot["regions"]:
                result[region] = row if region not in result else None
        return result

    before = bindings(previous)
    after = bindings(current)
    for region, entry in proposals.items():
        if (
            region != replace
            and before.get(region) is not None
            and before[region] == after.get(region)
            and previous["regions"][region] == current["regions"][region]
        ):
            db.execute(
                "INSERT INTO cowork_operation VALUES (?,?,?,?)",
                (work_id, version, region, encoded(entry)),
            )


def effective(db, asset):
    updates = {}
    revision = 0
    for row in db.execute(
        "SELECT revision,data,confirmed_at FROM cowork_change WHERE asset=? AND confirmed_at IS NOT NULL ORDER BY revision",
        (asset,),
    ):
        proposal = json.loads(row["data"])
        updates[proposal["field"]] = {
            "value": proposal["after"],
            "basis": proposal["basis"],
            "source": proposal["source"],
            "confirmed_at": row["confirmed_at"],
        }
        revision = row["revision"] + 1
    return revision, updates


def prepare(db, account, asset, revision, data):
    if "senior_engineer" not in account.roles:
        raise forbidden()
    if effective(db, asset)[0] != revision:
        raise WorkError(409, "Запись изменилась. Повторите поиск.")
    key = uuid4().hex
    data = {**data, "author": account.payload(), "created": timestamp()}
    db.execute(
        "INSERT INTO cowork_change VALUES(?,?,?,?,NULL,NULL)",
        (key, asset, revision, encoded(data)),
    )
    return {"id": key, **data}


def review(store, account, key, confirm=False):
    if "senior_engineer" not in account.roles:
        raise forbidden()
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE" if confirm else "BEGIN")
        row = db.execute(
            "SELECT * FROM cowork_change WHERE id=?", (key,)
        ).fetchone()
        if not row:
            raise WorkError(404, "Предложение не найдено.")
        at = row["confirmed_at"]
        if confirm and not at:
            if effective(db, row["asset"])[0] != row["revision"]:
                raise WorkError(409, "Предложение устарело.")
            at = timestamp()
            db.execute(
                "UPDATE cowork_change SET confirmed_at=?,confirmed_by=? WHERE id=?",
                (at, encoded(account.payload()), key),
            )
        return {**json.loads(row["data"]), "confirmed_at": at}
