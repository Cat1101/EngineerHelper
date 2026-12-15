import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from http import HTTPStatus
from uuid import uuid4

from .qwen import validate

STATUSES = {"draft", "in_review", "changes_requested", "approved"}
EDITABLE = {"draft", "changes_requested"}
REVIEW_ACTIONS = {"assign", "return", "approve"}
SNAPSHOT_LIMIT = 8 * 1024 * 1024
SNAPSHOT_FIELDS = {
    "card",
    "regions",
    "size",
    "review_state",
    "original_card",
    "model",
    "stock_check",
    "machine_hints",
    "manual",
    "layout_issue",
    "pdf_text",
    "pdf_geometry",
    "pdf_geometry_model",
    "operation",
    "operation_history",
    "operation_stale",
    "plant_lookup",
    "plant_lookup_stale",
    "process_draft",
    "process_review",
    "process_stale",
    "process_imported",
    "process_variants",
    "process_variant",
    "process_runs",
    "scan_dimension_skill",
    "scan_dimension_skill_version",
}


class WorkError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def forbidden():
    return WorkError(HTTPStatus.FORBIDDEN, "У вас нет прав на это действие.")


def identity(account):
    return sha256(
        json.dumps([account.issuer, account.sub]).encode()
    ).hexdigest()


def encoded(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def check_routes(snapshot, source, variants):
    """Match route provenance to the original sheet, including later revisions."""
    available = {item["id"] for item in variants}
    selected = snapshot.get("process_variant")
    if selected and selected not in available:
        raise ValueError
    runs = snapshot.get("process_runs") or {}
    if not runs.keys() <= available:
        raise ValueError
    if available and snapshot.get("process_draft"):
        raise ValueError
    drafts = [(None, snapshot.get("process_draft"))]
    for variant, run in runs.items():
        drafts.append((variant, run["draft"]))
    for variant, draft in drafts:
        if draft is None:
            continue
        if (
            draft.get("approval")
            or draft.get("approved")
            or draft.get("status") == "approved"
        ):
            raise ValueError
        if (draft.get("variant") or {}).get("id") != variant:
            raise ValueError
        if source.get("format") == "pdf" or draft.get("source") or variant:
            origin = draft["source"]
            if any(origin[key] != source[key] for key in ("sha256", "page")):
                raise ValueError


def snapshot_json(snapshot, size, source, variants):
    try:
        if not isinstance(snapshot, dict) or tuple(
            snapshot.get("size", ())
        ) != tuple(size):
            raise ValueError
        regions = snapshot["regions"]
        if not isinstance(regions, dict):
            raise TypeError
        width, height = size
        for region in regions.values():
            x1, y1, x2, y2 = region["box"]
            if not isinstance(region["class"], str) or not (
                0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height
            ):
                raise ValueError
        validate(snapshot["card"], regions, allow_unlinked=True)
        review = snapshot.get("review_state", {"checked": False, "note": ""})
        if (
            not isinstance(review, dict)
            or not isinstance(review.get("checked"), bool)
            or not isinstance(review.get("note"), str)
            or len(review["note"]) > 6000
        ):
            raise ValueError
        if not isinstance(snapshot.get("machine_hints", []), list):
            raise TypeError
        for key in (
            "operation",
            "original_card",
            "process_draft",
            "process_review",
            "process_runs",
            "review_state",
        ):
            if snapshot.get(key) is not None and not isinstance(
                snapshot[key], dict
            ):
                raise ValueError
        check_routes(snapshot, source, variants)
        snapshot = {**snapshot, "process_variants": variants}
        data = encoded(
            {
                "review_state": review,
                **{
                    key: value
                    for key, value in snapshot.items()
                    if key in SNAPSHOT_FIELDS
                },
            }
        )
        if len(data.encode()) > SNAPSHOT_LIMIT:
            raise ValueError
    except (
        TypeError,
        KeyError,
        ValueError,
        AttributeError,
        RecursionError,
        UnicodeError,
    ) as error:
        raise WorkError(
            HTTPStatus.BAD_REQUEST,
            "Проверьте данные карточки и привязки к листу.",
        ) from error
    return data


def require_current_routes(snapshot, action):
    runs = list((snapshot.get("process_runs") or {}).values())
    runs.append(
        {
            "draft": snapshot.get("process_draft"),
            "stale": snapshot.get("process_stale"),
        }
    )
    for run in runs:
        draft = run.get("draft")
        if not draft:
            continue
        if (
            run.get("stale")
            or draft.get("stale")
            or draft.get("status") == "stale"
            or draft.get("decisions_pending")
        ):
            instruction = (
                "Верните работу на доработку для пересборки по PDF."
                if action == "approve"
                else "Пересоберите маршрут по PDF и сохраните версию."
            )
            raise WorkError(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                "Маршрут устарел. " + instruction,
            )


def allowed(account, work):
    if not account.roles:
        raise forbidden()
    actor = identity(account)
    senior = "senior_engineer" in account.roles
    if not senior and actor not in (work["author"], work["assignee"]):
        raise forbidden()
    status = work["status"]
    editor = actor == (work["assignee"] or work["author"])
    actions = []
    if editor and status in EDITABLE:
        actions.append("save")
    if editor and status in EDITABLE:
        actions.append("submit")
    if senior and status != "approved":
        actions.append("assign")
    if senior and status in {"in_review", "approved"}:
        actions.append("return")
    if senior and status == "in_review":
        actions.append("approve")
    return actions


WORK_SELECT = """
    SELECT w.*, author.name AS author_name, assignee.name AS assignee_name
    FROM work w JOIN people author ON author.id = w.author
    LEFT JOIN people assignee ON assignee.id = w.assignee
"""


class WorkStore:
    def __init__(self, root):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = root / "works.sqlite3"
        with self.connect() as db:
            from .cowork_store import initialize

            initialize(db)
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS people (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, engineer INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS work (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, filename TEXT NOT NULL,
                    content_type TEXT NOT NULL, page INTEGER NOT NULL, source TEXT NOT NULL,
                    width INTEGER NOT NULL, height INTEGER NOT NULL,
                    author TEXT NOT NULL REFERENCES people(id), assignee TEXT REFERENCES people(id),
                    status TEXT NOT NULL, version INTEGER NOT NULL, revision INTEGER NOT NULL,
                    updated_at TEXT NOT NULL, approved_version INTEGER
                );
                CREATE TABLE IF NOT EXISTS versions (
                    work_id TEXT NOT NULL REFERENCES work(id), version INTEGER NOT NULL,
                    snapshot TEXT NOT NULL, PRIMARY KEY (work_id, version)
                );
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY, work_id TEXT NOT NULL REFERENCES work(id),
                    version INTEGER NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
                    at TEXT NOT NULL, comment TEXT NOT NULL, reference TEXT, assignee_name TEXT,
                    FOREIGN KEY (work_id, version) REFERENCES versions(work_id, version)
                );
                CREATE INDEX IF NOT EXISTS history_by_work ON history(work_id, id);
                CREATE INDEX IF NOT EXISTS work_by_author ON work(author, status);
                CREATE INDEX IF NOT EXISTS work_by_assignee ON work(assignee, status);
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    def register(self, account):
        with self.connect() as db:
            self.save_person(db, account)

    @staticmethod
    def save_person(db, account):
        db.execute(
            """INSERT INTO people VALUES (?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET name=excluded.name, engineer=excluded.engineer
               WHERE people.name != excluded.name OR people.engineer != excluded.engineer""",
            (
                identity(account),
                account.display_name,
                "engineer" in account.roles,
            ),
        )

    def engineers(self, account):
        if "senior_engineer" not in account.roles:
            raise forbidden()
        with self.connect() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id, name FROM people WHERE engineer = 1 ORDER BY name, id"
                )
            ]

    def list(self, account, status):
        if status and status not in STATUSES:
            raise WorkError(
                HTTPStatus.BAD_REQUEST, "Неизвестный статус работы."
            )
        actor = identity(account)
        with self.connect() as db:
            rows = db.execute(
                WORK_SELECT
                + """
                WHERE (? OR w.author = ? OR w.assignee = ?) AND (? = '' OR w.status = ?)
                ORDER BY w.updated_at DESC, w.rowid DESC""",
                (
                    "senior_engineer" in account.roles,
                    actor,
                    actor,
                    status,
                    status,
                ),
            )
            return [self.view(account, row) for row in rows]

    @staticmethod
    def view(account, row):
        fields = (
            "id",
            "title",
            "filename",
            "content_type",
            "page",
            "author_name",
            "assignee",
            "assignee_name",
            "status",
            "version",
            "revision",
            "approved_version",
            "updated_at",
        )
        return {
            **{field: row[field] for field in fields},
            "actions": allowed(account, row),
        }

    @staticmethod
    def record(db, account, work_id):
        row = db.execute(
            WORK_SELECT + " WHERE w.id = ?", (work_id,)
        ).fetchone()
        if row is None:
            raise WorkError(HTTPStatus.NOT_FOUND, "Работа не найдена.")
        allowed(account, row)
        return row

    @staticmethod
    def version(db, work_id, number):
        row = db.execute(
            "SELECT snapshot FROM versions WHERE work_id = ? AND version = ?",
            (work_id, number),
        ).fetchone()
        if row is None:
            raise WorkError(HTTPStatus.NOT_FOUND, "Версия не найдена.")
        return json.loads(row["snapshot"])

    @staticmethod
    def assignee_name(db, assignee):
        if assignee is None:
            return None
        row = db.execute(
            "SELECT name FROM people WHERE id = ? AND engineer = 1",
            (assignee,),
        ).fetchone()
        if row is None:
            raise WorkError(
                HTTPStatus.BAD_REQUEST, "Выберите инженера из списка."
            )
        return row["name"]

    @staticmethod
    def event(
        db,
        work_id,
        version,
        action,
        actor,
        at,
        *,
        comment="",
        reference=None,
        assignee_name=None,
    ):
        db.execute(
            """INSERT INTO history(work_id, version, action, actor, at, comment, reference, assignee_name)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                work_id,
                version,
                action,
                encoded(actor.payload()),
                at,
                comment,
                encoded(reference) if reference else None,
                assignee_name,
            ),
        )

    def create(self, account, fields, snapshot, original, sheet):
        assignee = fields.get("assignee") or None
        if not account.roles or (
            assignee and "senior_engineer" not in account.roles
        ):
            raise forbidden()
        title = fields["title"].strip()
        if not 1 <= len(title) <= 200:
            raise WorkError(
                HTTPStatus.BAD_REQUEST, "Введите название до 200 символов."
            )
        size = fields["size"]
        data = snapshot_json(
            snapshot, size, fields["source"], fields["variants"]
        )
        work_id = uuid4().hex
        at = timestamp()
        folder = self.root / work_id
        source_path = folder / "source"
        sheet_path = folder / "sheet.png"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.save_person(db, account)
            name = self.assignee_name(db, assignee)
            folder.mkdir()
            try:
                source_path.write_bytes(original)
                sheet_path.write_bytes(sheet)
                db.execute(
                    """INSERT INTO work VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', 1, 1, ?, NULL)""",
                    (
                        work_id,
                        title,
                        fields["filename"],
                        fields["content_type"],
                        fields["page"],
                        encoded(fields["source"]),
                        *size,
                        identity(account),
                        assignee,
                        at,
                    ),
                )
                db.execute(
                    "INSERT INTO versions VALUES (?, 1, ?)", (work_id, data)
                )
                self.event(db, work_id, 1, "create", account, at)
                if assignee:
                    self.event(
                        db,
                        work_id,
                        1,
                        "assign",
                        account,
                        at,
                        assignee_name=name,
                    )
                result = self.view(account, self.record(db, account, work_id))
                db.commit()
            except BaseException:
                source_path.unlink(missing_ok=True)
                sheet_path.unlink(missing_ok=True)
                folder.rmdir()
                raise
        return result

    def get(self, account, work_id, version=None):
        with self.connect() as db:
            db.execute("BEGIN")
            work = self.record(db, account, work_id)
            viewed = work["version"] if version is None else version
            snapshot = self.version(db, work_id, viewed)
            return {
                **self.change_view(db, account, work, viewed=viewed),
                "viewed_version": viewed,
                "snapshot": {
                    **snapshot,
                    "source": json.loads(work["source"]),
                    "image": f"/api/work/{work_id}/sheet",
                    "filename": work["filename"],
                },
            }

    def change_view(self, db, account, work, *, viewed=None):
        from .cowork_store import operations

        history = []
        for event in db.execute(
            "SELECT version, action, actor, at, comment, reference, assignee_name "
            "FROM history WHERE work_id = ? ORDER BY id DESC",
            (work["id"],),
        ):
            entry = dict(event)
            entry["actor"] = json.loads(entry["actor"])
            if entry["reference"]:
                entry["reference"] = json.loads(entry["reference"])
            history.append(entry)
        return {
            "work": self.view(account, work),
            "history": history,
            "cowork_operations": operations(
                db, work["id"], work["version"] if viewed is None else viewed
            ),
        }

    def file(self, account, work_id, *, sheet=False, revision=None):
        with self.connect() as db:
            work = self.record(db, account, work_id)
            if revision is not None:
                self.check_change(account, work, "save", revision)
        path = self.root / work_id / ("sheet.png" if sheet else "source")
        return work, path.read_bytes()

    @staticmethod
    def check_change(account, work, action, revision):
        if action in REVIEW_ACTIONS and "senior_engineer" not in account.roles:
            raise forbidden()
        if type(revision) is not int:
            raise WorkError(
                HTTPStatus.BAD_REQUEST, "Укажите номер состояния карточки."
            )
        if revision != work["revision"]:
            raise WorkError(
                HTTPStatus.CONFLICT,
                "Карточка изменилась. Откройте актуальное состояние.",
            )
        if action not in allowed(account, work):
            raise forbidden()

    def change(self, account, work_id, action, payload):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            work = self.record(db, account, work_id)
            self.check_change(account, work, action, payload.get("revision"))
            if action in {"submit", "approve"}:
                snapshot = self.version(db, work_id, work["version"])
                require_current_routes(snapshot, action)
            version, status, assignee, approved = (
                work["version"],
                work["status"],
                work["assignee"],
                work["approved_version"],
            )
            at = timestamp()
            comment, reference, name = "", None, None
            if action == "save":
                initial = self.version(db, work_id, 1)
                data = snapshot_json(
                    payload.get("snapshot"),
                    (work["width"], work["height"]),
                    json.loads(work["source"]),
                    initial.get("process_variants") or [],
                )
                previous = db.execute(
                    "SELECT snapshot FROM versions WHERE work_id = ? AND version = ?",
                    (work_id, version),
                ).fetchone()
                if data == previous["snapshot"]:
                    return self.change_view(db, account, work)
                version += 1
                db.execute(
                    "INSERT INTO versions VALUES (?, ?, ?)",
                    (work_id, version, data),
                )
                from .cowork_store import carry_operations

                carry_operations(
                    db,
                    work_id,
                    version,
                    json.loads(previous["snapshot"]),
                    json.loads(data),
                )
            elif action == "assign":
                assignee = payload.get("assignee")
                if not isinstance(assignee, str) or not assignee:
                    raise WorkError(
                        HTTPStatus.BAD_REQUEST, "Выберите исполнителя."
                    )
                name = self.assignee_name(db, assignee)
                if assignee == work["assignee"]:
                    return self.change_view(db, account, work)
            elif action == "submit":
                status = "in_review"
            elif action == "approve":
                status, approved = "approved", version
            elif action == "return":
                status, approved = "changes_requested", None
                value = payload.get("comment")
                if (
                    not isinstance(value, str)
                    or not 1 <= len(value.strip()) <= 2000
                ):
                    raise WorkError(
                        HTTPStatus.BAD_REQUEST,
                        "Укажите замечание до 2000 символов.",
                    )
                comment = value.strip()
                region = payload.get("region")
                operation = payload.get("operation")
                if region or operation is not None:
                    snapshot = self.version(db, work_id, version)
                    variant = payload.get("variant") or snapshot.get(
                        "process_variant"
                    )
                    runs = snapshot.get("process_runs") or {}
                    run = (
                        runs.get(variant) if isinstance(variant, str) else None
                    )
                    if variant and not run:
                        raise WorkError(
                            HTTPStatus.BAD_REQUEST,
                            "Проверьте исполнение выноски.",
                        )
                    draft = (
                        run.get("draft")
                        if isinstance(run, dict)
                        else snapshot.get("process_draft")
                    )
                    evidence = (
                        draft.get("evidence")
                        if isinstance(draft, dict)
                        else None
                    )
                    if region and (
                        not isinstance(region, str)
                        or not (
                            region in snapshot["regions"]
                            or isinstance(evidence, dict)
                            and isinstance(evidence.get(region), dict)
                            and evidence[region].get("box")
                        )
                    ):
                        raise WorkError(
                            HTTPStatus.BAD_REQUEST,
                            "Выберите выноску текущей версии.",
                        )
                    reference = {"version": version}
                    if region:
                        reference["region"] = region
                    if operation is not None:
                        if not (
                            isinstance(operation, str)
                            and operation
                            and isinstance(draft, dict)
                            and any(
                                isinstance(item, dict)
                                and item.get("number") == operation
                                for item in draft.get("operations", [])
                            )
                        ):
                            raise WorkError(
                                HTTPStatus.BAD_REQUEST,
                                "Выберите операцию текущей версии.",
                            )
                        reference["operation"] = operation
                    if run and (
                        operation
                        or isinstance(evidence, dict)
                        and region in evidence
                    ):
                        reference["variant"] = variant
            db.execute(
                """UPDATE work SET status=?, assignee=?, approved_version=?, version=?,
                   revision=revision+1, updated_at=? WHERE id=?""",
                (status, assignee, approved, version, at, work_id),
            )
            self.event(
                db,
                work_id,
                version,
                action,
                account,
                at,
                comment=comment,
                reference=reference,
                assignee_name=name,
            )
            return self.change_view(
                db, account, self.record(db, account, work_id)
            )
