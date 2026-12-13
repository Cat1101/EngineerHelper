"""Immutable source editions, staged extraction and atomic index selection."""

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path

KINDS = {
    "handbook",
    "equipment",
    "inventory",
    "standard",
    "passport",
    "capability",
    "tool_catalog",
    "plant_card",
}
ACCESS = {"general", "plant"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS editions (
    id TEXT PRIMARY KEY, document TEXT NOT NULL, access TEXT NOT NULL,
    external INTEGER NOT NULL, metadata TEXT NOT NULL, original BLOB NOT NULL,
    exported BLOB, reviewed_by TEXT
);
CREATE TABLE IF NOT EXISTS fragments (
    id TEXT PRIMARY KEY, edition TEXT NOT NULL REFERENCES editions(id),
    payload TEXT NOT NULL, UNIQUE(edition, id)
);
CREATE INDEX IF NOT EXISTS by_edition ON fragments(edition);
CREATE INDEX IF NOT EXISTS by_parameter ON fragments(json_extract(payload,'$.parameter'))
WHERE json_extract(payload,'$.type')='cell';
CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(id UNINDEXED, text);
CREATE TABLE IF NOT EXISTS active (
    document TEXT PRIMARY KEY, edition TEXT NOT NULL REFERENCES editions(id)
);
CREATE TABLE IF NOT EXISTS history (
    action INTEGER PRIMARY KEY, document TEXT, previous TEXT, edition TEXT,
    author TEXT, at TEXT
);
CREATE TABLE IF NOT EXISTS queries (
    event INTEGER PRIMARY KEY, cache_key TEXT, request TEXT, result TEXT,
    elapsed REAL, cached INTEGER, at TEXT
);
CREATE INDEX IF NOT EXISTS query_key ON queries(cache_key);
"""


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False
    )


def digest(value):
    return sha256(value).hexdigest()


def metadata_for(meta, original, exported):
    keys = ("document_id", "title", "edition", "rights", "extractor", "format")
    if not all(
        isinstance(meta.get(key), str) and meta[key].strip() for key in keys
    ):
        raise ValueError("Неполная карточка редакции")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,80}", meta["document_id"]):
        raise ValueError("Некорректный идентификатор документа")
    if meta.get("kind") not in KINDS or meta.get("access") not in ACCESS:
        raise ValueError("Источник не входит в справочный фонд")
    if meta.get("effective"):
        date.fromisoformat(meta["effective"])
    if not original or (meta["format"] == "doc" and not exported):
        raise ValueError("Нужен оригинал и связь DOC с экспортом PDF")
    return {
        **meta,
        "effective": meta.get("effective"),
        "external": meta.get("external") is True,
        "sha256": digest(original),
        "export_sha256": digest(exported) if exported else None,
    }


def checked_fragments(items):
    records = {}
    for item in items:
        key = item["key"]
        if (
            not isinstance(key, str)
            or not key
            or key in records
            or not item.get("text")
        ):
            raise ValueError("Пустой или повторный фрагмент")
        if not item.get("region") or not (
            item.get("page") or item.get("sheet")
        ):
            raise ValueError("Нет адреса фрагмента")
        records[key] = item
    if not records:
        raise ValueError("Нет данных для индекса")
    for item in records.values():
        if any(link not in records for link in item.get("links", [])):
            raise ValueError("Не найдена связь фрагментов")
    return records


class KnowledgeStore:
    def __init__(self, path, *, access=("general",), external=False):
        self.path = Path(path)
        self.access = frozenset(access)
        self.external = external
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def authorize(self, row, *, write=False):
        if (
            not row
            or row["access"] not in self.access
            or (self.external and (write or not row["external"]))
        ):
            raise PermissionError("Редакция недоступна")

    def stage(self, meta, original, extract, *, exported=None):
        metadata = metadata_for(meta, original, exported)
        self.authorize(metadata, write=True)
        edition = digest(canonical(metadata).encode())
        document = metadata["document_id"]
        with self.connect() as db:
            if db.execute(
                "SELECT id FROM editions WHERE id=?", (edition,)
            ).fetchone():
                return edition
        records = checked_fragments(extract(exported or original))
        ids = {key: digest((edition + ":" + key).encode()) for key in records}
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT access FROM editions WHERE document=? LIMIT 1",
                (document,),
            ).fetchone()
            if existing and existing["access"] != metadata["access"]:
                raise PermissionError("Область доступа документа изменилась")
            inserted = db.execute(
                "INSERT OR IGNORE INTO editions VALUES (?,?,?,?,?,?,?,NULL)",
                (
                    edition,
                    document,
                    metadata["access"],
                    metadata["external"],
                    canonical(metadata),
                    original,
                    exported,
                ),
            )
            if not inserted.rowcount:
                return edition
            for key, record in records.items():
                item = {
                    **record,
                    "links": [ids[k] for k in record.get("links", [])],
                }
                db.execute(
                    "INSERT INTO fragments VALUES (?,?,?)",
                    (ids[key], edition, canonical(item)),
                )
                db.execute(
                    "INSERT INTO passages VALUES (?,?)",
                    (ids[key], record["text"]),
                )
            db.execute(
                "INSERT INTO passages(passages) VALUES('integrity-check')"
            )
        return edition

    def activate(self, edition, author):
        if not isinstance(author, str) or not author.strip():
            raise ValueError("Укажите ответственного за сверку извлечения")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM editions WHERE id=?", (edition,)
            ).fetchone()
            self.authorize(row, write=True)
            meta = json.loads(row["metadata"])
            effective = meta.get("effective")
            if effective and date.fromisoformat(effective) > date.today():
                raise ValueError("Редакция ещё не вступила в силу")
            if digest(row["original"]) != meta["sha256"] or (
                row["exported"]
                and digest(row["exported"]) != meta["export_sha256"]
            ):
                raise ValueError("Изменился исходный файл")
            doc = row["document"]
            old = db.execute(
                "SELECT edition FROM active WHERE document=?", (doc,)
            ).fetchone()
            if old and old[0] == edition:
                return
            db.execute(
                "UPDATE editions SET reviewed_by=coalesce(reviewed_by, ?) WHERE id=?",
                (author, edition),
            )
            db.execute(
                "INSERT OR REPLACE INTO active VALUES (?,?)", (doc, edition)
            )
            db.execute(
                "INSERT INTO history VALUES (NULL,?,?,?,?,?)",
                (
                    doc,
                    old[0] if old else None,
                    edition,
                    author,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def editions(self, *, active=True):
        join = "JOIN active a ON a.edition=e.id" if active else ""
        if self.external and not active:
            raise PermissionError("Предпросмотр доступен только локально")
        with self.connect() as db:
            rows = db.execute(
                f"""SELECT e.id,e.metadata,e.reviewed_by FROM editions e {join}
                WHERE (e.access=? OR e.access=?) AND (e.external OR NOT ?) ORDER BY e.id""",
                self.filters(),
            )
            return [
                {
                    **json.loads(row["metadata"]),
                    "id": row["id"],
                    "reviewed_by": row["reviewed_by"],
                }
                for row in rows
            ]

    def filters(self):
        return (
            "general" if "general" in self.access else None,
            "plant" if "plant" in self.access else None,
            self.external,
        )

    def fragment(self, key, *, original=False, preview=False):
        with self.connect() as db:
            row = db.execute(
                """SELECT f.payload, f.edition, e.access, e.external, e.metadata, e.reviewed_by,
                        a.edition AS current FROM fragments f JOIN editions e ON e.id=f.edition
                        LEFT JOIN active a ON a.document=e.document WHERE f.id=?""",
                (key,),
            ).fetchone()
            self.authorize(row)
            if self.external and (
                original or preview or row["edition"] != row["current"]
            ):
                raise PermissionError(
                    "Открытие оригинала доступно только локально"
                )
            if not preview and not row["reviewed_by"]:
                raise PermissionError("Извлечение не проверено")
            meta = json.loads(row["metadata"])
            item = {
                **json.loads(row["payload"]),
                "id": key,
                "revision": row["edition"],
                "document_id": meta["document_id"],
                "sha256": meta["sha256"],
                "metadata": meta,
            }
            if original:
                data = db.execute(
                    "SELECT original, exported FROM editions WHERE id=?",
                    (row["edition"],),
                ).fetchone()
                if digest(data["original"]) != meta["sha256"] or (
                    data["exported"]
                    and digest(data["exported"]) != meta["export_sha256"]
                ):
                    raise ValueError("Нарушена целостность оригинала")
                item["original"] = data["original"]
                item["exported"] = data["exported"]
            return item

    def preview(self, edition, limit=50, offset=0):
        with self.connect() as db:
            row = db.execute(
                "SELECT access, external FROM editions WHERE id=?", (edition,)
            ).fetchone()
            self.authorize(row, write=True)
            records = db.execute(
                "SELECT id, payload FROM fragments WHERE edition=? ORDER BY rowid LIMIT ? OFFSET ?",
                (edition, min(500, max(1, limit)), max(0, offset)),
            )
            return [
                {**json.loads(record["payload"]), "id": record["id"]}
                for record in records
            ]
