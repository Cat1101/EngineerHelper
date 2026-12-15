import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

import requests
from engineer_helper.auth import (
    Account,
    Authentication,
    AuthSettings,
    ProviderUnavailable,
)
from engineer_helper.qwen import TITLE_FIELDS
from engineer_helper.server import AnalysisServer
from engineer_helper.work import WorkStore, identity
from PIL import Image

ISSUER = "http://localhost:8080/realms/test"


def snapshot(raw="R12"):
    return {
        "size": [40, 30],
        "card": {
            "document_type": "part_drawing",
            "title": dict.fromkeys(TITLE_FIELDS),
            "stock": None,
            "dimensions": [
                {"raw": raw, "kind": "size", "feature": "Bore", "region": "d1"}
            ],
            "requirements": [],
            "operations": [],
            "review": [],
        },
        "regions": {"d1": {"class": "dimension", "box": [1, 2, 20, 10]}},
        "process_draft": {
            "operations": [],
            "evidence": {},
            "sources_loaded": {},
        },
    }


class WorkApiTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store_path = Path(temporary.name)
        settings = SimpleNamespace(
            client_dir=Path(__file__).resolve().parents[1] / "client",
            work_store=WorkStore(self.store_path),
        )
        self.server = AnalysisServer(("127.0.0.1", 0), settings)
        self.addCleanup(self.server.server_close)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.auth = Authentication(
            AuthSettings(self.origin, ISSUER, "test", "test-secret")
        )
        self.auth.provider_endpoints = dict
        self.server.authentication = self.auth
        self.senior = Account(
            ISSUER, "principal", "Senior Engineer", ("senior_engineer",)
        )
        self.engineer = Account(
            ISSUER, "assigned", "Assigned Engineer", ("engineer",)
        )
        self.other = Account(ISSUER, "other", "Other Engineer", ("engineer",))
        self.no_role = Account(ISSUER, "guest", "Signed in")
        self.headers = {}
        worker = Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}
        )
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)
        for account in (self.senior, self.engineer, self.other, self.no_role):
            token, session = self.auth.create_session(
                account, ISSUER + "/logout"
            )
            self.headers[account] = {
                "Cookie": f"{self.auth.session_cookie}={token}",
                "X-CSRF-Token": session.csrf_token,
                "Origin": self.origin,
            }
            self.assertEqual(
                self.request(account, "GET", "/api/session").status_code, 200
            )
        with BytesIO() as data:
            Image.new("RGB", (40, 30), "white").save(data, "PNG")
            self.image = data.getvalue()

    def request(self, account, method, path, **options):
        with requests.Session() as client:
            client.trust_env = False
            return client.request(
                method,
                self.origin + path,
                headers=self.headers.get(account),
                timeout=5,
                **options,
            )

    def create(self, account, *, assignee=None, draft=None):
        data = {"title": "Корпус 2", "page": "1"}
        if assignee:
            data["assignee"] = identity(assignee)
        if draft is not None:
            data["snapshot"] = json.dumps(draft)
        return self.request(
            account,
            "POST",
            "/api/work",
            data=data,
            files={"file": ("Корпус 2.png", self.image, "image/png")},
        )

    def created(self, account, **kwargs):
        response = self.create(account, **kwargs)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["work"]

    def change(self, account, work, action, **data):
        return self.request(
            account,
            "POST",
            f"/api/work/{work['id']}/{action}",
            json={"revision": work["revision"], **data},
        )

    def changed(self, account, work, action, **data):
        response = self.change(account, work, action, **data)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["work"]

    def open(self, account, work, suffix=""):
        return self.request(account, "GET", f"/api/work/{work['id']}{suffix}")

    def test_build_progress_is_private_and_cleared_on_failure(self):
        token = "b" * 32
        path = "/api/process-progress"
        for account in (self.engineer, self.other):
            self.headers[account]["X-Build-Id"] = token

        def stage(account):
            return self.request(account, "GET", path).json()["stage"]

        def simulate(*args, progress):
            self.assertEqual(stage(self.engineer), "Чтение листа")
            progress("Подбор ресурсов")
            self.assertEqual(stage(self.engineer), "Подбор ресурсов")
            self.assertIsNone(stage(self.other))
            self.headers[self.engineer]["X-Build-Id"] = "a" * 32
            self.assertIsNone(stage(self.engineer))
            self.headers[self.engineer]["X-Build-Id"] = token
            raise ValueError("Ошибка сборки")

        self.headers[self.engineer]["Content-Type"] = "application/pdf"
        with patch.object(self.server, "process_draft", side_effect=simulate):
            result = self.request(
                self.engineer, "POST", "/api/process-draft?page=1",
                data=b"%PDF-test",
            )
        self.assertEqual(result.status_code, 400, result.text)
        self.assertIn("Ошибка сборки", result.json()["error"])
        self.assertIsNone(stage(self.engineer))

    def test_provider_outage_blocks_data_but_allows_logout(self):
        with patch.object(
            self.auth, "provider_endpoints", side_effect=ProviderUnavailable
        ):
            response = self.request(self.engineer, "GET", "/api/work")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["code"], "provider")
            response = self.request(self.engineer, "POST", "/api/logout")
            self.assertEqual(response.status_code, 200)

    def test_archive_uses_only_approved_snapshot(self):
        self.server.knowledge = unittest.mock.Mock()
        work = self.created(self.engineer, draft=snapshot())
        payload = {
            "action": "archive",
            "work_id": work["id"],
            "revision": 1,
            "author": "fake",
            "roles": ["senior_engineer"],
            "draft": {"status": "approved", "approval": {"author": "fake"}},
        }
        for account in (self.engineer, self.senior):
            response = self.request(
                account, "POST", "/api/experience", json=payload
            )
            self.assertEqual(response.status_code, 403)
        forged = snapshot()
        forged["process_draft"].update(payload["draft"])
        self.assertEqual(
            self.change(
                self.engineer, work, "save", snapshot=forged
            ).status_code,
            400,
        )
        work = self.changed(self.engineer, work, "submit")
        work = self.changed(self.senior, work, "approve")
        payload["revision"] = work["revision"]
        with patch(
            "engineer_helper.server.experience", return_value={}
        ) as archive:
            response = self.request(
                self.senior, "POST", "/api/experience", json=payload
            )
            self.assertEqual(response.status_code, 200)
            saved = archive.call_args.args[1]
            self.assertEqual(
                saved["draft"]["approval"]["author"], self.senior.display_name
            )
            self.assertEqual(saved["draft"]["operations"], [])
        payload.update(action="activate", id="edition")
        response = self.request(
            self.engineer, "POST", "/api/knowledge", json=payload
        )
        self.assertEqual(response.status_code, 403)
        self.server.knowledge.editions.return_value = []
        response = self.request(
            self.senior, "POST", "/api/knowledge", json=payload
        )
        self.assertEqual(response.status_code, 200)
        self.server.knowledge.activate.assert_called_once_with(
            "edition", self.senior.display_name
        )

    def test_assignment_permissions_and_private_files(self):
        work = self.created(self.senior, assignee=self.engineer)
        self.assertEqual(work["assignee_name"], self.engineer.display_name)
        self.assertEqual(work["filename"], "Корпус 2.png")
        for suffix in ("", "?version=1", "/source", "/sheet"):
            self.assertEqual(self.open(None, work, suffix).status_code, 401)
            self.assertEqual(
                self.open(self.no_role, work, suffix).status_code, 403
            )
            self.assertEqual(
                self.open(self.other, work, suffix).status_code, 403
            )
            self.assertEqual(
                self.open(self.engineer, work, suffix).status_code, 200
            )
        self.assertEqual(
            self.open(self.engineer, work, "/source").content, self.image
        )
        self.assertEqual(
            self.request(self.other, "GET", "/api/work").json()["works"], []
        )
        self.assertEqual(
            self.request(
                self.engineer, "GET", "/api/work/engineers"
            ).status_code,
            403,
        )
        self.assertEqual(
            self.create(self.engineer, assignee=self.other).status_code, 403
        )
        self.assertEqual(
            self.change(self.engineer, work, "approve").status_code, 403
        )
        work = self.changed(
            self.senior, work, "assign", assignee=identity(self.other)
        )
        self.assertEqual(self.open(self.engineer, work).status_code, 403)
        self.assertEqual(self.open(self.other, work).status_code, 200)
        self.assertEqual(self.open(self.senior, work).status_code, 200)
        self.assertEqual(
            self.request(
                self.senior, "GET", "/api/work?status=approved"
            ).json()["works"],
            [],
        )

    def test_submit_and_approve_recheck_stored_routes(self):
        for flag in ({"decisions_pending": True}, {"status": "stale"}):
            draft = snapshot()
            draft["process_draft"].update(flag)
            work = self.created(self.engineer, draft=draft)
            response = self.change(self.engineer, work, "submit")
            self.assertEqual(response.status_code, 422, response.text)

        draft = snapshot()
        draft["process_draft"]["standard"] = {"rows": [{"piece": None}]}
        work = self.created(self.engineer, draft=draft)
        work = self.changed(self.engineer, work, "submit")
        # A legacy version already in review, with another execution stale.
        draft["process_runs"] = {
            "other": {"stale": True, "draft": {"status": "draft"}}
        }
        with self.server.works.connect() as db:
            db.execute(
                "UPDATE versions SET snapshot=? WHERE work_id=?",
                (json.dumps(draft), work["id"]),
            )
        response = self.change(self.senior, work, "approve")
        self.assertEqual(response.status_code, 422, response.text)
        self.changed(self.senior, work, "return", comment="Пересобрать")

    def test_review_round_trip_and_immutable_history(self):
        work = self.created(self.senior, assignee=self.engineer)
        work = self.changed(
            self.engineer,
            work,
            "save",
            snapshot=snapshot(),
            actor={"sub": "spoof"},
        )
        self.assertEqual(work["version"], 2)
        work = self.changed(self.engineer, work, "submit")
        self.assertEqual(work["status"], "in_review")
        self.assertEqual(
            self.change(
                self.engineer, work, "save", snapshot=snapshot("R13")
            ).status_code,
            403,
        )
        self.assertEqual(
            self.change(self.senior, work, "return", comment=" ").status_code,
            400,
        )
        work = self.changed(
            self.senior, work, "return", comment="Уточните радиус", region="d1"
        )
        self.assertEqual(work["status"], "changes_requested")
        fixed = snapshot("R13")
        fixed["card"]["dimensions"][0]["region"] = ""
        fixed["regions"] = {}
        work = self.changed(self.engineer, work, "save", snapshot=fixed)
        work = self.changed(self.engineer, work, "submit")
        self.assertEqual(
            self.change(
                self.senior, work, "save", snapshot=snapshot("R14")
            ).status_code,
            403,
        )
        work = self.changed(self.senior, work, "approve")
        self.assertEqual(work["approved_version"], 3)
        self.assertEqual(work["status"], "approved")
        self.assertEqual(
            self.change(
                self.senior, work, "save", snapshot=snapshot("R15")
            ).status_code,
            403,
        )
        state = self.open(self.engineer, work).json()
        self.assertEqual(
            state["snapshot"]["card"]["dimensions"][0]["raw"], "R13"
        )
        self.assertEqual(state["snapshot"]["process_draft"]["operations"], [])
        events = state["history"]
        self.assertEqual(
            [event["action"] for event in reversed(events)],
            [
                "create",
                "assign",
                "save",
                "submit",
                "return",
                "save",
                "submit",
                "approve",
            ],
        )
        self.assertEqual(events[-3]["actor"]["sub"], self.engineer.sub)
        remark = next(event for event in events if event["action"] == "return")
        self.assertEqual(remark["reference"], {"region": "d1", "version": 2})
        self.assertEqual(remark["comment"], "Уточните радиус")
        old = self.open(self.engineer, work, "?version=2").json()
        self.assertEqual(
            old["snapshot"]["regions"]["d1"]["box"], [1, 2, 20, 10]
        )
        self.assertEqual(
            old["snapshot"]["card"]["dimensions"][0]["raw"], "R12"
        )
        work = self.changed(
            self.senior, work, "return", comment="Изменилось задание"
        )
        self.assertEqual(work["status"], "changes_requested")
        self.assertIsNone(work["approved_version"])
        self.assertEqual(
            self.change(
                self.engineer, work, "save", snapshot=snapshot("R15")
            ).status_code,
            200,
        )

    def test_stale_writes_are_atomic_and_versions_persist(self):
        work = self.created(self.engineer)
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(
                workers.map(
                    lambda raw: self.change(
                        self.engineer, work, "save", snapshot=snapshot(raw)
                    ),
                    ["R1", "R2"],
                )
            )
        self.assertEqual(
            sorted(result.status_code for result in results), [200, 409]
        )
        reopened = WorkStore(self.store_path).get(self.engineer, work["id"])
        self.assertEqual(reopened["work"]["version"], 2)
        self.assertEqual(
            [event["action"] for event in reopened["history"]],
            ["save", "create"],
        )
        self.assertEqual(
            self.change(self.engineer, work, "submit").status_code, 409
        )

    def test_history_failure_rolls_back_version_and_work(self):
        work = self.created(self.engineer)
        with patch.object(
            self.server.works, "event", side_effect=sqlite3.OperationalError
        ):
            self.assertEqual(
                self.change(
                    self.engineer, work, "save", snapshot=snapshot()
                ).status_code,
                503,
            )
        opened = self.open(self.engineer, work).json()
        self.assertEqual(opened["work"]["version"], 1)
        self.assertEqual(opened["work"]["revision"], work["revision"])
        self.assertEqual(
            [event["action"] for event in opened["history"]], ["create"]
        )
        self.assertEqual(
            self.open(self.engineer, work, "?version=2").status_code, 404
        )

    def test_import_uses_original_and_shared_processing_requires_edit_access(
        self,
    ):
        draft = snapshot()
        draft["source"] = {"page": 1, "sha256": "wrong"}
        self.assertEqual(
            self.create(self.engineer, draft=draft).status_code, 400
        )
        self.assertEqual(
            self.request(self.engineer, "GET", "/api/work").json()["works"], []
        )
        draft["source"]["sha256"] = sha256(self.image).hexdigest()
        draft["image"] = "https://example.test/other-image"
        work = self.created(self.engineer, draft=draft)
        opened = self.open(self.engineer, work).json()
        self.assertEqual(
            opened["snapshot"]["image"], f"/api/work/{work['id']}/sheet"
        )
        with (
            patch.object(
                self.server, "configuration", return_value={"available": True}
            ),
            patch.object(
                self.server, "analyze", return_value=snapshot("R18")
            ) as analyze,
        ):
            self.assertEqual(
                self.change(self.other, work, "analyze").status_code, 403
            )
            self.assertEqual(
                self.change(self.engineer, work, "analyze").status_code, 200
            )
            analyze.assert_called_once_with(self.image, "image/png", 1)
            work = self.changed(self.engineer, work, "submit")
            self.assertEqual(
                self.change(self.engineer, work, "analyze").status_code, 403
            )

    def test_shared_process_preserves_variant_changes_and_review_reference(
        self,
    ):
        original = b"%PDF-test"
        variant = {"id": "variant-a", "name": "Исполнение А"}
        preview = self.server.preview(self.image, "image/png", 1)
        preview.update({**snapshot(), "process_variants": [variant]})
        # A PDF preview contains the card and variant list, before any route exists.
        preview.pop("process_draft")
        with patch.object(
            self.server, "preview", side_effect=lambda *_: preview.copy()
        ):
            response = self.request(
                self.engineer,
                "POST",
                "/api/work",
                data={"title": "Деталь с исполнениями"},
                files={"file": ("drawing.pdf", original, "application/pdf")},
            )
            self.assertEqual(response.status_code, 201, response.text)
            work = response.json()["work"]
            self.assertEqual(
                self.open(self.engineer, work, "/variants").json()["variants"],
                [variant],
            )
            self.assertEqual(
                self.open(self.other, work, "/variants").status_code, 403
            )
        changes = {
            "sha256": sha256(original).hexdigest(),
            "page": 1,
            "records": [],
            "removed": [],
            "variant": variant["id"],
        }
        with patch.object(
            self.server, "process_draft", return_value={"variant": variant}
        ) as build:
            rejected = self.change(
                self.engineer,
                work,
                "process",
                variant=variant["id"],
                changes={**changes, "page": 2},
            )
            self.assertEqual(rejected.status_code, 400)
            result = self.change(
                self.engineer,
                work,
                "process",
                variant=variant["id"],
                changes=changes,
            )
            self.assertEqual(result.status_code, 200, result.text)
            build.assert_called_once_with(original, 1, variant["id"], changes)

        draft = {
            **snapshot(),
            "process_draft": None,
            "process_variants": [variant],
            "process_variant": variant["id"],
            "process_runs": {
                variant["id"]: {
                    "draft": {
                        "evidence": {"sheet1": {"box": [0, 0, 10, 10]}},
                        "operations": [{"number": "030"}],
                        "source": {
                            "sha256": sha256(original).hexdigest(),
                            "page": 1,
                        },
                        "variant": variant,
                    }
                }
            },
        }
        route = draft["process_runs"][variant["id"]]["draft"]
        for key, value in (
            ("source", {"sha256": "wrong", "page": 1}),
            ("variant", {"id": "wrong"}),
            ("status", "approved"),
        ):
            invalid = {
                **draft,
                "process_runs": {
                    variant["id"]: {"draft": {**route, key: value}}
                },
            }
            response = self.change(
                self.engineer, work, "save", snapshot=invalid
            )
            self.assertEqual(response.status_code, 400)
        work = self.changed(self.engineer, work, "save", snapshot=draft)
        work = self.changed(self.engineer, work, "submit")
        invalid = self.change(
            self.senior, work, "return", comment="Нет операции", operation="099"
        )
        self.assertEqual(invalid.status_code, 400)
        work = self.changed(
            self.senior,
            work,
            "return",
            comment="Уточните зону",
            operation="030",
            region="sheet1",
            variant=variant["id"],
        )
        reopened = self.open(self.engineer, work, "?version=2").json()
        self.assertEqual(
            reopened["snapshot"]["process_runs"], draft["process_runs"]
        )
        self.assertEqual(
            reopened["history"][0]["reference"],
            {
                "version": 2,
                "region": "sheet1",
                "variant": variant["id"],
                "operation": "030",
            },
        )
