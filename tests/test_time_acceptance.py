import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engineer_helper.acceptance_coverage import independent_coverage
from engineer_helper.calculation_versions import calculation_versions
from engineer_helper.time_acceptance import (
    compare,
    evaluate,
    label_matches,
    recheck_route,
    reference_coverage,
)
from engineer_helper.trial_integrity import audit_series


class AcceptanceTest(unittest.TestCase):
    def test_series_checks_source_hashes_index_and_response_reuse(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sources").mkdir()
            drawing = root / "sources" / "part.pdf"
            drawing.write_bytes(b"sample")
            manifest = {
                "version": "version",
                "model": "qwen",
                "temperature": 0,
                "sha256": {drawing.name: sha256(b"sample").hexdigest()},
            }
            runs = []
            for number in range(3):
                folder = root / str(number)
                folder.mkdir()
                response = folder / "call-01.response.json"
                response.write_text(
                    json.dumps({"id": str(number)}), encoding="utf-8"
                )
                runs.append(
                    {
                        "path": str(folder),
                        "manifest": manifest,
                        "draft": {"retrieval": {"index": "a"}},
                        "api_failures": [],
                        "meta": {"requests": 1, "drawing": drawing.name},
                    }
                )
            self.assertTrue(audit_series({0: runs}, 1)["complete"])
            self.assertFalse(audit_series({0: runs[:1]}, 1)["complete"])
            response.write_text(json.dumps({"id": "0"}), encoding="utf-8")
            drawing.write_bytes(b"modified")
            runs[0]["draft"]["retrieval"]["index"] = "b"
            audit = audit_series({0: runs}, 1)
            self.assertFalse(audit["complete"])
            self.assertEqual(audit["distinct_responses"], 2)
            self.assertIn("Изменён входной", str(audit["issues"]))
            self.assertIn("повторно использованы", str(audit["issues"]))
            self.assertIn("индексы", str(audit["issues"]))

    def test_group_needs_its_own_transition_and_correct_repeat_count(self):
        draft = {
            "surfaces": [{"id": "S01", "dimension_refs": ["a", "b"]}],
            "operations": [
                {
                    "number": "005",
                    "kind": "threading",
                    "action": "Нарезать резьбу",
                    "surface_ids": ["S01"],
                    "work": [[{"drawing_ref": "a", "count": 6}]],
                }
            ],
            "evidence": {
                "a": {"label": "2 отв. M8-6H"},
                "b": {"label": "6 отв. M8-6H"},
            },
        }
        result = evaluate(draft, {"labels": ["2 отв. M8", "6 отв. M8"]})
        self.assertIn("повторов 6, требуется 2", str(result["open"]))
        self.assertIn("нет отдельного перехода", str(result["open"]))
        self.assertEqual(result["bindings"]["b"], [])

    def test_instruction_and_formula_revisions_are_independent(self):
        first = calculation_versions("Этап 1", {})
        second = calculation_versions("Этап 2", {})
        self.assertNotEqual(first["instructions"], second["instructions"])
        self.assertEqual(first["formulas"], second["formulas"])
        draft = {"versions": first, "operations": []}
        record = {"draft": draft, "standard": {}}
        with patch(
            "engineer_helper.time_acceptance.formula_version",
            return_value="future",
        ):
            recheck_route(record)
        self.assertFalse(record["replay"]["same_formulas"])
        self.assertEqual(record["draft"]["versions"], first)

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
        self.assertEqual(check["refs"], ["a", None])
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

    def test_denominator_includes_missing_group_and_rejects_missing_transition(
        self,
    ):
        step = {"drawing_ref": "a"}
        graph = {
            "step.1.1.before": {"status": "estimate"},
            "step.1.1.after": {"status": "calculated"},
            "step.1.1.main": {"status": "estimate"},
        }
        operation = {
            "kind": "turning",
            "number": "005",
            "work": [[step]],
            "calculation": {
                "parameters": graph,
                "fields": {"setups": [{"transitions": [step]}]},
                "setups": [{"transitions": [{}]}],
            },
        }
        review = {"steps": [{**step, "key": "005/1/1"}], "issues": []}
        record = {
            "draft": {"parameter_version": 1, "operations": [operation]},
            "evaluation": {"refs": ["a", None]},
            "standard": {
                "coverage": {
                    "chains": {"S01": [review]},
                    "modes": {"gaps": {}},
                },
                "modes": {
                    "assistant": {"coverage": {"piece": 0, "setup": 1}},
                    "sources": {"coverage": {"piece": 0, "setup": 0}},
                },
            },
        }
        spec = {"labels": ["⌀35", "⌀35"]}
        result = independent_coverage(record, spec)
        self.assertEqual(len(result["callouts"]), 2)
        self.assertEqual(result["totals"]["sources"]["allowances"], 0)
        self.assertEqual(result["totals"]["assistant"]["allowances"], 1)
        self.assertEqual(result["totals"]["assistant"]["modes"], 1)
        operation["work"][0].append(step)
        result = independent_coverage(record, spec)
        self.assertEqual(result["totals"]["assistant"]["allowances"], 0)
        self.assertEqual(result["totals"]["assistant"]["modes"], 0)
