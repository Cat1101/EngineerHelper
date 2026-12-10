import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from engineer_helper.grouped_callouts import GROUPED_CALLOUT, propose_lines
from engineer_helper.qwen_scan_skill import (
    read_scan_dimensions,
    skill_instructions,
)
from engineer_helper.scan_card_skill import feature_for


class ThreadReadingTest(unittest.TestCase):
    def test_grouped_crop_attempt_is_used_only_for_complete_callout(self):
        boxes = ([10, 10, 20, 28], [23, 10, 60, 28], [67, 10, 120, 29])
        parts = [
            {
                "id": f"r{index}",
                "class": "scan_text",
                "confidence": 0.8,
                "box": box,
            }
            for index, box in enumerate(boxes, 1)
        ]
        [combined] = propose_lines(parts)
        self.assertEqual(combined["box"], [10, 10, 120, 29])
        self.assertEqual(combined["class"], GROUPED_CALLOUT)
        regions = {
            item["id"]: item for item in [*parts, {**combined, "id": "r4"}]
        }
        drawing = SimpleNamespace(
            image=Image.new("L", (150, 80), "white"),
            image_parts=lambda _: [],
            regions=regions,
        )
        for value, expected in (
            ("3 отв. M6-6H", {"r4": "3 отв. M6-6H"}),
            ("(2:1)", {"r1": "3", "r3": "M6-6H"}),
        ):
            answers = {"r1": "3", "r3": "M6-6H", "r4": value}
            with (
                self.subTest(value=value),
                patch(
                    "engineer_helper.qwen_scan_skill.ask", return_value=answers
                ),
            ):
                self.assertEqual(
                    read_scan_dimensions(None, drawing, list(regions)),
                    expected,
                )

    def test_batch_keeps_cyrillic_thread_and_discards_scale(self):
        readings = {"r1": "М6-6Н, 3 отв.", "r2": "(1:1,67)"}
        regions = {
            "r1": {"id": "r1", "class": "dimension", "box": [10, 10, 135, 32]},
            "r2": {"id": "r2", "class": "dimension", "box": [10, 40, 100, 62]},
        }
        drawing = SimpleNamespace(
            image=Image.new("L", (150, 80), "white"),
            image_parts=lambda _: [],
            regions=regions,
        )
        with patch(
            "engineer_helper.qwen_scan_skill.ask", return_value=readings
        ):
            result = read_scan_dimensions(None, drawing, list(regions))

        self.assertIn("Метрическая резьба на выноске", skill_instructions())
        self.assertEqual(result, {"r1": "М6-6Н, 3 отв."})
        self.assertEqual(
            feature_for(result["r1"]),
            ("Метрическая резьба в группе отверстий (3 шт.)", "hole_diameter"),
        )

    def test_bare_thread_leaves_geometry_open(self):
        self.assertEqual(feature_for("М6"), ("Метрическая резьба", "other"))
        self.assertEqual(
            feature_for("М6", "hole"),
            ("Внутренняя метрическая резьба", "hole_diameter"),
        )
