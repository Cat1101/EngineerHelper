import json
import shutil
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from engineer_helper.casting import Foundry
from engineer_helper.plant_catalog import Catalog, tap_record
from engineer_helper.rules import round_stock_check
from engineer_helper.server import AnalysisServer, save_upload
from http_session import authenticate_test_server
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


class DrawingTest(unittest.TestCase):
    def test_round_stock_must_cover_outer_diameter(self):
        card = {
            "document_type": "part_drawing",
            "stock": {
                "raw": "45-В ГОСТ 2590-88",
                "form": "round",
                "region": "stock",
            },
            "dimensions": [
                {"raw": "⌀48", "kind": "external_diameter", "region": "outer"}
            ],
        }
        result = round_stock_check(card)
        self.assertEqual(result["status"], "nominal_conflict")
        self.assertEqual(result["evidence"], ["stock", "outer"])

    def test_upload_must_match_declared_image_type(self):
        data = BytesIO()
        Image.new("RGB", (40, 30), "white").save(data, "PNG")
        with TemporaryDirectory() as work:
            source = Path(work) / "drawing.png"
            save_upload(data.getvalue(), "image/png", source)
            with Image.open(source) as image:
                self.assertEqual(image.size, (40, 30))
            with self.assertRaises(ValueError):
                save_upload(data.getvalue(), "image/jpeg", source)


class LocalApiTest(unittest.TestCase):
    def setUp(self):
        settings = SimpleNamespace(
            client_dir=ROOT / "client",
            weights=ROOT / "weights",
            scene_weights=None,
        )
        self.server = AnalysisServer(("127.0.0.1", 0), settings)
        self.open_api = authenticate_test_server(self.server)
        self.addCleanup(self.server.server_close)
        self.worker = Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.worker.join)
        self.addCleanup(self.server.shutdown)
        self.address = f"http://127.0.0.1:{self.server.server_port}"

    def test_local_lookup_does_not_require_qwen(self):
        request = Request(
            f"{self.address}/api/operation-resources",
            data=json.dumps(
                {
                    "dimension": {
                        "raw": "M5-6H",
                        "feature": "Thread",
                        "region": "",
                    },
                }
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        with self.open_api(request, timeout=5) as response:
            result = json.load(response)
        self.assertEqual(result["thread"]["diameter_mm"], 5)
        self.assertEqual(
            result["sources_loaded"], {"machines": False, "tools": False}
        )

    def test_confirmed_operation_requires_evidence_and_resolves_catalog_ids(
        self,
    ):
        machine = {
            "id": "test-machine",
            "model": "Training 01",
            "shop": "Shop A",
            "operations": ["drilling"],
            "source": {"document": "equipment.pdf", "page": 3},
        }
        source = {"document": "stock.xlsx", "row": 10, "date": "2026-01-01"}
        tool = tap_record("Метчик M6-6H, шт", 4, source)
        self.server.catalog = Catalog((machine,), (tool,))
        dimension = {
            "raw": "3 отв. M6-6H",
            "feature": "Thread",
            "region": "d17",
        }
        fields = {
            "scope": "00 / view A",
            "hole": "From view A",
            "setup": "From setup sheet",
            "resource_evidence": "Passport and approved setup",
            "preparation": "drill",
            "threading": "cut",
            "count": "3",
            "author": "Technologist",
            "note": "Manual note",
            "machine": machine["id"],
            "tool": tool["id"],
            "confirm": True,
        }

        def request(values):
            return Request(
                f"{self.address}/api/operation-draft",
                data=json.dumps(
                    {"dimension": dimension, "fields": values}
                ).encode(),
                headers={"Content-Type": "application/json"},
            )

        with self.open_api(request(fields), timeout=5) as response:
            result = json.load(response)
        self.assertEqual(result["status"], "confirmed")
        self.assertEqual(
            result["reviewer"],
            {
                "issuer": "http://localhost:8080/realms/test",
                "sub": "test-technologist",
                "display_name": "Test Technologist",
            },
        )
        self.assertEqual(result["fields"]["author"], "Test Technologist")
        self.assertEqual(result["fields"]["note"], "Manual note")
        self.assertEqual(result["machine"]["source"]["page"], 3)
        self.assertEqual(result["tool"]["source"]["row"], 10)
        self.assertEqual(
            [step["count"] for step in result["transitions"]], [3] * 3
        )
        self.assertEqual(len(result["time_readiness"]["piece"]["missing"]), 2)
        self.assertEqual(len(result["time_readiness"]["setup"]["missing"]), 1)
        with self.open_api(
            request(
                {
                    **fields,
                    "setup_reference": "Setup worksheet row 2",
                    "batch_size": "20",
                }
            ),
            timeout=5,
        ) as response:
            timing = json.load(response)["time_readiness"]
        self.assertEqual(
            timing["setup"], {"missing": [], "unit": "мин/партию"}
        )
        self.assertEqual(timing["batch_size"], 20)
        for change in (
            {"count": "4"},
            {"machine": "unknown"},
            {"resource_evidence": ""},
            {"batch_size": "1.5"},
        ):
            with self.subTest(change=change):
                with self.assertRaises(HTTPError) as error:
                    self.open_api(request({**fields, **change}), timeout=5)
                self.assertEqual(error.exception.code, 400)
        with self.open_api(request({}), timeout=5) as response:
            draft = json.load(response)
        self.assertEqual(draft["status"], "draft")
        self.assertTrue(draft["missing"])

    def test_home_starts_with_an_empty_upload_screen(self):
        with self.open_api(self.address, timeout=5) as response:
            home = response.read().decode("utf-8")
        self.assertIn('id="upload-button"', home)
        self.assertIn('id="workspace" hidden', home)
        self.assertNotIn("demo-button", home)
        with self.open_api(
            f"{self.address}/card-editor.js", timeout=5
        ) as response:
            self.assertEqual(
                response.headers.get_content_type(), "text/javascript"
            )
        with self.assertRaises(HTTPError) as error:
            self.open_api(f"{self.address}/demo/shaft.svg", timeout=5)
        self.assertEqual(error.exception.code, 404)

    def test_upload_routes_to_analysis_and_rejects_text(self):
        request = Request(
            f"{self.address}/api/analyze",
            data=b"drawing bytes",
            headers={"Content-Type": "image/png"},
        )
        with (
            patch.object(
                self.server, "configuration", return_value={"available": True}
            ),
            patch.object(
                self.server, "analyze", return_value={"card": {}}
            ) as analyze,
        ):
            with self.open_api(request, timeout=5) as response:
                self.assertEqual(json.load(response), {"card": {}})
            analyze.assert_called_once_with(b"drawing bytes", "image/png")

        request = Request(
            f"{self.address}/api/analyze",
            data=b"text",
            headers={"Content-Type": "text/plain"},
        )
        with self.assertRaises(HTTPError) as error:
            self.open_api(request, timeout=5)
        self.assertEqual(error.exception.code, 415)

    @unittest.skipUnless(shutil.which("pdftoppm"), "Poppler is not installed")
    def test_pdf_preview_opens_selected_page_without_model(self):
        data = BytesIO()
        images = [
            Image.new("RGB", size, "white") for size in [(40, 30), (30, 60)]
        ]
        images[0].save(
            data, format="PDF", save_all=True, append_images=images[1:]
        )

        def request(page):
            return Request(
                f"{self.address}/api/preview?page={page}",
                data=data.getvalue(),
                headers={"Content-Type": "application/pdf"},
            )

        with self.open_api(request(2), timeout=12) as response:
            result = json.load(response)
        self.assertEqual(result["source"]["format"], "pdf")
        self.assertEqual(result["source"]["page"], 2)
        self.assertEqual(result["size"], [2400, 4800])
        self.assertTrue(result["image"].startswith("data:image/png;base64,"))
        with self.assertRaises(HTTPError) as error:
            self.open_api(request(3), timeout=12)
        self.assertEqual(error.exception.code, 400)

    def test_checks_accept_dimensions_entered_without_a_yolo_region(self):
        card = {
            "document_type": "part_drawing",
            "title": dict.fromkeys(
                (
                    "name",
                    "designation",
                    "material_grade",
                    "material_standard",
                    "scale",
                    "mass",
                )
            ),
            "stock": {"raw": "15", "form": "round", "region": ""},
            "dimensions": [
                {
                    "raw": "⌀16,2",
                    "feature": "Ступень вала",
                    "kind": "external_diameter",
                    "region": "",
                    "source": "engineer",
                }
            ],
            "requirements": [],
            "operations": [],
            "review": [],
        }
        request = Request(
            f"{self.address}/api/checks",
            data=json.dumps({"card": card, "regions": {}}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with self.open_api(request, timeout=5) as response:
            result = json.load(response)
        self.assertEqual(result["stock_check"]["status"], "nominal_conflict")
        self.assertEqual(result["stock_check"]["finished_mm"], 16.2)
        self.assertIn("⌀16,2", result["stock_check"]["message"])

    def test_foundry_uses_casting_mass_instead_of_stamp_mass(self):
        self.server.foundry = Foundry(7, 120, "Shop F", "limits.pdf", 4)
        card = {
            "document_type": "part_drawing",
            "title": dict.fromkeys(
                (
                    "name",
                    "designation",
                    "material_grade",
                    "material_standard",
                    "scale",
                    "mass",
                )
            ),
            "stock": {"raw": "Отливка", "form": "casting", "region": ""},
            "dimensions": [],
            "requirements": [],
            "operations": [],
            "review": [],
        }
        card["title"]["mass"] = {"raw": "6,4", "region": ""}

        def check():
            request = Request(
                f"{self.address}/api/checks",
                data=json.dumps({"card": card, "regions": {}}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with self.open_api(request, timeout=5) as response:
                return json.load(response)["stock_check"]

        self.assertEqual(check()["status"], "needs_input")
        card["stock"]["cast_mass_kg"] = "7,0"
        result = check()
        self.assertEqual(result["status"], "check_allowance")
        self.assertEqual(result["source"]["page"], 4)
        card["stock"]["cast_mass_kg"] = "6,9"
        self.assertEqual(check()["status"], "nominal_conflict")

    def test_checks_reject_malformed_card(self):
        request = Request(
            f"{self.address}/api/checks",
            data=b'{"card": [], "regions": {}}',
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as error:
            self.open_api(request, timeout=5)
        self.assertEqual(error.exception.code, 400)
