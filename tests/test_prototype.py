import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image

from engineer_helper.rules import round_stock_check
from engineer_helper.server import AnalysisServer, save_upload


ROOT = Path(__file__).resolve().parents[1]


class DemoCardTest(unittest.TestCase):
    def test_demo_matches_stock_rule_and_regions(self):
        fixture_path = ROOT / "client" / "demo" / "card.json"
        demo = json.loads(fixture_path.read_text(encoding="utf-8"))
        self.assertTrue((ROOT / "client" / demo["image"]).is_file())
        result = round_stock_check(demo["card"])
        for field in ("status", "stock_mm", "finished_mm", "evidence"):
            self.assertEqual(result[field], demo["stock_check"][field])
        width, height = demo["size"]
        for region in demo["regions"].values():
            left, top, right, bottom = region["box"]
            self.assertTrue(0 <= left < right <= width)
            self.assertTrue(0 <= top < bottom <= height)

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
        self.addCleanup(self.server.server_close)
        self.worker = Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.worker.join)
        self.addCleanup(self.server.shutdown)
        self.address = f"http://127.0.0.1:{self.server.server_port}"

    def test_home_and_demo_are_served(self):
        with urlopen(self.address, timeout=5) as response:
            self.assertIn(b"EngineerHelper", response.read())
        with urlopen(f"{self.address}/demo/card.json", timeout=5) as response:
            result = json.load(response)
        self.assertEqual(result["stock_check"]["status"], "nominal_conflict")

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
            with urlopen(request, timeout=5) as response:
                self.assertEqual(json.load(response), {"card": {}})
            analyze.assert_called_once_with(b"drawing bytes", "image/png")

        request = Request(
            f"{self.address}/api/analyze",
            data=b"text",
            headers={"Content-Type": "text/plain"},
        )
        with self.assertRaises(HTTPError) as error:
            urlopen(request, timeout=5)
        self.assertEqual(error.exception.code, 415)
