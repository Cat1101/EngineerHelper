import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from engineer_helper.pdf_geometry import (
    execute_geometry_tool,
    review_pdf_geometry,
    review_with_retry,
)


class FixtureModel:
    model = "qwen-fixture"

    def __init__(self):
        self.calls = []

    def complete(self, messages, **options):
        self.calls.append((list(messages), options))
        if len(self.calls) == 1:
            return {
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "route_stage",
                            "arguments": '{"stage":"time"}',
                        },
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {
                            "name": "inspect_pdf_region",
                            "arguments": '{"region":"pdf1","scope":"context"}',
                        },
                    },
                ],
            }
        return {
            "content": json.dumps(
                {
                    "pdf1": {
                        "status": "linked",
                        "view": "Main",
                        "feature": "Counterbore",
                        "evidence": "Arrow points to the inner contour",
                        "visual_reading": "999",
                    },
                    "pdf2": {"status": "linked"},
                    "pdf9": {"status": "excluded"},
                }
            )
        }


class PdfGeometryTest(unittest.TestCase):
    def test_scoped_tools_and_model_cannot_overwrite_pdf_text(self):
        native = {
            "card": {
                "dimensions": [
                    {
                        "region": "pdf1",
                        "raw": "R10",
                        "text_status": "extracted",
                    },
                    {
                        "region": "pdf2",
                        "raw": "25",
                        "text_status": "needs_review",
                    },
                ]
            },
            "regions": {
                "pdf1": {
                    "box": [30, 30, 60, 42],
                    "class": "dimension",
                    "angle": 0,
                },
                "pdf2": {
                    "box": [130, 70, 155, 82],
                    "class": "dimension",
                    "angle": 0,
                },
            },
        }
        client = FixtureModel()
        with TemporaryDirectory() as work:
            raster = Path(work) / "sheet.png"
            Image.new("RGB", (240, 160), "white").save(raster)
            result = review_pdf_geometry(
                raster, native, ["pdf1", "pdf2"], client
            )
        self.assertEqual(native["card"]["dimensions"][0]["raw"], "R10")
        self.assertEqual(result["associations"]["pdf1"]["status"], "linked")
        self.assertNotIn("visual_reading", result["associations"]["pdf1"])
        self.assertEqual(
            result["associations"]["pdf2"]["status"], "needs_review"
        )
        self.assertNotIn("pdf9", result["associations"])
        self.assertEqual(
            result["tools_used"], ["route_stage", "inspect_pdf_region"]
        )
        followup, _ = client.calls[1]
        self.assertTrue(
            any(
                "Тпз" in message["content"]
                for message in followup
                if message["role"] == "tool"
            )
        )
        self.assertTrue(
            any(
                part["type"] == "image_url" for part in followup[-1]["content"]
            )
        )

    def test_tool_cannot_request_other_region(self):
        result, image = execute_geometry_tool(
            "inspect_pdf_region",
            {"region": "pdf9", "scope": "label"},
            None,
            {"pdf1"},
        )
        self.assertIn("error", result)
        self.assertIsNone(image)

    def test_truncated_batch_retries_with_single_labels(self):
        length_error = RuntimeError("Ответ Qwen прерван по лимиту токенов")
        with patch(
            "engineer_helper.pdf_geometry.review_batch",
            side_effect=[
                length_error,
                ({"pdf1": {"status": "linked"}}, []),
                length_error,
            ],
        ) as review:
            values, tools, errors = review_with_retry(
                None,
                None,
                {},
                ["pdf1", "pdf2"],
            )
        self.assertEqual(review.call_count, 3)
        self.assertIn("pdf1", values)
        self.assertEqual(tools, [])
        self.assertEqual(errors[0]["regions"], ["pdf2"])
