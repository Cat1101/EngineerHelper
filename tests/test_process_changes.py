import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import requests
from engineer_helper.pdf_card import build_pdf_card
from engineer_helper.plant_catalog import Catalog
from engineer_helper.process_changes import scoped_changes
from engineer_helper.process_draft import build_process_draft
from engineer_helper.server import process_upload
from PIL import Image
from test_pdf_dimensions import example_pdf


class ProcessChangesTest(unittest.TestCase):
    def test_browser_payload_keeps_binary_pdf_and_unicode_values(self):
        data = example_pdf() + bytes(range(256))
        changes = {"records": [{"raw": "⌀22"}], "removed": []}
        request = requests.Request(
            "POST",
            "http://localhost/",
            files={"pdf": ("drawing.pdf", data, "application/pdf")},
            data={"changes": json.dumps(changes, ensure_ascii=False)},
        ).prepare()
        self.assertEqual(
            process_upload(request.headers["Content-Type"], request.body),
            (data, changes),
        )

    def test_changed_thread_replaces_old_value_in_observation_plan_and_search(
        self,
    ):
        with TemporaryDirectory() as work:
            path = Path(work) / "drawing.png"
            Image.new("RGB", (300, 180), "white").save(path)
            path.with_suffix(".pdf").write_bytes(
                example_pdf(
                    b"BT /F1 9 Tf 1 0 0 1 25 142 Tm (M8) Tj "
                    b"1 0 0 1 105 145 Tm (M9) Tj ET"
                )
            )
            native = build_pdf_card(path.with_suffix(".pdf"), 1, (300, 180))
            removed = [
                {"region": item["region"], "raw": item["raw"]}
                for item in native["card"]["dimensions"]
            ]
            key = next(row["region"] for row in removed if row["raw"] == "M8")
            changes = {
                "removed": removed,
                "records": [
                    {"region": key, "section": "dimensions", "raw": "M12"},
                    {"section": "requirements", "raw": "Проверить маркировку"},
                ],
            }
            client = Mock(model="fixture")
            answers = [
                {"get_drawing_region": [key, "unknown"]},
                {
                    "observations": [
                        {"text": "Резьба", "drawing_refs": [key]}
                    ],
                    "surfaces": [
                        {
                            "name": "Резьба",
                            "dimension_refs": [key, "missing"],
                            "requirement_refs": ["engineer2"],
                        },
                        {"name": "Отверстие", "dimension_refs": ["missing"]},
                    ],
                },
                {
                    "operations": [
                        {
                            "kind": "threading",
                            "action": "Резьба M12",
                            "drawing_refs": [key],
                            "surface_ids": ["S01", "S01", "S99"],
                        },
                        {"kind": "inspection", "action": "Проверить M8."},
                    ]
                },
                {"findings": []},
                {},
                {"estimates": {}},
                {"estimates": {}},
            ]
            client.complete.side_effect = [
                {"content": json.dumps(item)} for item in answers
            ]
            result = build_process_draft(
                path,
                native,
                1,
                None,
                Catalog(),
                client=client,
                changes=changes,
            )
            for call in client.complete.call_args_list:
                body = call.args[0][1]["content"]
                payload = json.loads(
                    body[0]["text"] if isinstance(body, list) else body
                )
                if payload["stage"] == "direct_work":
                    self.assertNotIn("M8", str(payload))
                    self.assertNotIn("M9", str(payload))
                    continue
                if payload["stage"] == "estimate":
                    self.assertIn(
                        "M12", str(payload["operations"][0]["steps"])
                    )
                    self.assertNotIn("M9", str(payload))
                    continue
                self.assertNotIn("M8", payload["sheet_text"])
                self.assertNotIn("M9", payload["sheet_text"])
                self.assertEqual(
                    payload["engineer_records"][key]["label"], "M12"
                )
            first, final = result["operations"]
            [surface] = result["surfaces"]
            self.assertEqual(surface["dimension_refs"], [key])
            self.assertEqual(surface["requirement_refs"], ["engineer2"])
            self.assertEqual(surface["operation_numbers"], ["005"])
            self.assertEqual(first["surface_ids"], ["S01"])
            self.assertEqual(final["surface_ids"], [])
            second = client.complete.call_args_list[1].args[0][1]["content"]
            self.assertEqual(json.loads(second[0]["text"])["inspected"], [key])
            self.assertIn("hold", final)
            self.assertEqual(first["queries"][-1]["thread"]["diameter_mm"], 12)
            self.assertEqual(result["corrections"], 3)
            self.assertEqual(len(native["card"]["dimensions"]), 2)

    def test_variant_mask_excludes_corrections_and_rejects_stale_pdf_ids(self):
        native = {
            "card": {"dimensions": [{"region": "pdf1", "raw": "M8"}]},
            "regions": {"pdf1": {"box": [1, 1, 5, 6]}},
        }
        edits = {
            "removed": [{"region": "pdf1", "raw": "M8"}],
            "records": [
                {"section": "dimensions", "region": "pdf1", "raw": "M9"}
            ],
        }
        self.assertEqual(
            scoped_changes(edits, native, (10, 10), [(0, 0, 6, 6)]), ({}, {})
        )
        edits["removed"][0]["raw"] = "M18"
        with self.assertRaises(ValueError):
            scoped_changes(edits, native, (10, 10), [])
