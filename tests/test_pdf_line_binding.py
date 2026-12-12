import unittest

from engineer_helper.pdf_line_binding import VectorLines, bind_region
from engineer_helper.process_draft import (
    thread_references,
    validate_variant_plan,
)


class LineBindingTest(unittest.TestCase):
    def test_two_equal_thread_callouts_are_kept_as_two_arrow_paths(self):
        segments = []
        for offset in (0, 180):
            tip = (130 + offset, 65)
            segments.extend(
                (
                    ((155 + offset, 96), tip),
                    (tip, (135 + offset, 73)),
                    (tip, (137 + offset, 72)),
                )
            )
        lines = VectorLines(segments, (2400, 1698))
        evidence = {}
        for name, offset in (("first", 0), ("other", 180)):
            region = {"box": [158 + offset, 83, 225 + offset, 95], "angle": 0}
            label = "7 отв. M5-6Н"
            binding = bind_region(
                lines, label, "hole_diameter", "extracted", region
            )
            self.assertEqual(binding["path"][-1], [130 + offset, 65])
            self.assertEqual(binding["count"], 7)
            evidence[name] = {
                "label": label,
                "status": "extracted",
                "binding": binding,
            }
        self.assertEqual(
            thread_references("Резьба M5", evidence), ["first", "other"]
        )

    def test_rejects_plain_contour_line_without_arrows(self):
        lines = VectorLines([((100, 125), (200, 125))], (2400, 1698))
        region = {"box": [144, 111, 158, 123], "angle": 0}
        self.assertIsNone(
            bind_region(lines, "56", "size", "extracted", region)
        )

    def test_blocks_diameter_and_summed_count_on_an_unprofiled_lettering_set(
        self,
    ):
        evidence = {
            "slot": {
                "label": "56",
                "status": "extracted",
                "binding": {"kind": "linear"},
            },
            "diameter": {
                "label": "⌀35k6",
                "status": "extracted",
                "binding": {"kind": "diameter"},
            },
            "leader": {"label": "7 отв. M5-6Н", "status": "extracted"},
        }
        operations = [
            {
                "number": "001",
                "action": "Обточить ⌀56. Проверить ⌀35k6.",
                "checks": [],
                "searches": [],
            },
            {
                "number": "002",
                "action": "Нарезать 14 резьбовых отверстий M5.",
                "checks": [],
                "searches": [],
            },
        ]
        validate_variant_plan(operations, [], None, evidence)
        self.assertEqual(operations[0]["action"], "Проверить ⌀35k6.")
        self.assertTrue(all(operation.get("hold") for operation in operations))
