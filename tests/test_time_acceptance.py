import unittest
from unittest.mock import patch

from engineer_helper.time_acceptance import (
    compare,
    evaluate,
    label_matches,
    recheck_route,
    reference_coverage,
)


class AcceptanceTest(unittest.TestCase):
    def test_partial_sources_do_not_imply_complete_setup_or_mode(self):
        fields = {
            "norms": [{"unit": "%"}, {"unit": "мин"}],
            "setups": [{"prepare": 5, "transitions": [{"speed": 120}]}],
        }
        coverage = reference_coverage(
            {"operations": [{"calculation": {"fields": fields}}, {}]}
        )
        self.assertEqual(coverage["operations"], 2)
        self.assertEqual(coverage["setup_only"], 1)
        self.assertEqual(coverage["allowance_rate"], 1)
        self.assertEqual(coverage["setup_package"], 0)
        self.assertEqual(coverage["mode_table"], 0)

    def test_recheck_keeps_unchanged_archive_and_failed_attempts(self):
        previous = {"partial": False}
        draft = {"standard": previous}
        record = {"draft": draft, "standard": previous}
        with patch(
            "engineer_helper.time_acceptance.summarize",
            return_value={"partial": True},
        ):
            recheck_route(record)
            failed = {"meta": {"error": "API"}}
            recheck_route(failed)
        self.assertTrue(record["standard"]["partial"])
        self.assertIs(record["recorded_standard"], previous)
        self.assertIs(draft["standard"], previous)
        self.assertNotIn("standard", failed)

    def test_exact_diameter_and_distinct_callouts(self):
        self.assertFalse(label_matches("⌀10", "⌀100"))
        self.assertFalse(label_matches("⌀10", "⌀10,2"))
        self.assertFalse(label_matches("⌀35h8", "⌀35H8"))
        self.assertFalse(label_matches("7 отв. M5", "17 отв. M5"))
        self.assertTrue(label_matches("⌀35H8", "⌀35Н8"))
        self.assertTrue(label_matches("М18×1,5", "2 отв. M18х1,5-6Н"))
        draft = {
            "surfaces": [{"id": "S01", "dimension_refs": ["a", "a"]}],
            "operations": [
                {
                    "action": "Контроль шлицев",
                    "kind": "inspection",
                    "surface_ids": ["S01"],
                }
            ],
            "evidence": {"a": {"label": "7 отв. M5-6Н"}},
        }
        check = evaluate(draft, {"labels": ["7 отв. М5"] * 2})
        self.assertIn("Нет отдельной привязки", str(check["open"]))
        self.assertIn("перехода", str(check["open"]))

    def test_missing_and_repeated_elements_differ(self):
        runs = [
            {"draft": {"status": "draft"}, "signatures": {"Выноски": labels}}
            for labels in [["a", "b"], ["b", "b"], ["a", "b"]]
        ]
        self.assertEqual(
            compare(runs)["Выноски"], {"a": [1, 0, 1], "b": [1, 2, 1]}
        )
