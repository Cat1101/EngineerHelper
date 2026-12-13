from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from engineer_helper.time_partition import check_selection, review_partition


def mixed_operation():
    work = []
    setups = []
    field_setups = []
    results = []
    for group in [["base"], ["a", "b", "other"]]:
        work.append(
            [
                {"surface_id": key, "drawing_ref": key, "operation": "010"}
                for key in group
            ]
        )
        setups.append({"name": "Установ", "transitions": group})
        steps = []
        for item in work[-1]:
            key = item["surface_id"]
            start = {"base": 0, "a": 10, "b": 20, "other": 30}[key]
            steps.append(
                {
                    **item,
                    "before": 50,
                    "after": 40,
                    "mode_table": {"insert": "A"} if key != "other" else None,
                    "length_source": {
                        "mm": 10,
                        "ends": [start, start + 10],
                        "contour": [1, 2],
                    },
                }
            )
        field_setups.append({"transitions": steps})
        results.append({"transitions": [{"minutes": 1} for step in steps]})
    return {
        "number": "010",
        "action": "Точение",
        "turning_phase": "rough",
        "kind": "turning",
        "surface_ids": ["base", "a", "b", "other"],
        "drawing_refs": ["base", "a", "b", "other", "extra"],
        "work": work,
        "setups": setups,
        "proposal": {"steps": {"2.1": {"after": 40}}},
        "calculation": {
            "fields": {
                "scenario": True,
                "time_basis": {"conditions": {"fixture": "chuck"}},
                "conditions": "Сталь",
                "setups": field_setups,
            },
            "setups": results,
        },
    }


class PartitionTests(TestCase):
    def setUp(self):
        self.choice = {
            "independent": True,
            "grip": "base",
            "cuts": ["a", "b"],
            "setup": "Патрон",
            "reason": "Зажим на ранее обработанной ступени",
        }
        operation = mixed_operation()
        self.draft = {
            "operations": [operation, {"number": "015", "kind": "control"}],
            "stock": {"within_limits": True},
            "evidence": {
                key: {"label": key} for key in operation["drawing_refs"]
            },
            "surfaces": [
                {"id": key, "operation_numbers": ["010", "015"]}
                for key in operation["surface_ids"]
            ],
        }
        self.ask = Mock(return_value={"operations": {"010": self.choice}})
        self.coverage = {
            "modes": {"total": 4, "complete": 3, "gaps": {}},
            "allowances": {"gaps": {}},
        }

    def test_requires_disjoint_cuts_and_earlier_contact(self):
        request = {
            "candidates": {
                "base": {"setup": 1, "ends": [10, 0]},
                "a": {"setup": 2, "ends": [10, 20]},
                "b": {"setup": 2, "ends": [20, 30]},
            }
        }
        self.assertEqual(check_selection(request, self.choice), {"a", "b"})
        for cuts in (
            ["a"],
            ["b", "b"],
            ["a", "base"],
            ["a", "unknown"],
            [None, "b"],
        ):
            self.assertIsNone(
                check_selection(request, dict(self.choice, cuts=cuts))
            )
        for key, field, value in (
            ("base", "ends", [0, 11]),
            ("a", "ends", [10, 21]),
            ("a", "setup", 3),
            ("base", "setup", 2),
        ):
            changed = deepcopy(request)
            changed["candidates"][key][field] = value
            self.assertIsNone(check_selection(changed, self.choice))

    def test_no_changes_after_engineer_review_or_at_limit(self):
        self.assertFalse(review_partition(self.ask, self.draft, 2))
        for key in (
            "edited",
            "approval",
            "route_review",
            "corrections",
            "decisions",
        ):
            self.assertFalse(
                review_partition(self.ask, dict(self.draft, **{key: True}), 3)
            )
        self.ask.assert_not_called()

    @patch("engineer_helper.time_partition.route_coverage")
    def test_misaligned_work_is_never_moved(self, coverage):
        coverage.return_value = self.coverage
        self.draft["operations"][0]["work"][1].reverse()
        self.assertFalse(review_partition(self.ask, self.draft, 3))
        self.ask.assert_not_called()

    @patch("engineer_helper.time_partition.apply_turning_tables")
    @patch("engineer_helper.time_partition.calculate_operation")
    @patch("engineer_helper.time_partition.route_coverage")
    def test_moves_each_cut_once_and_recomputes(
        self, coverage, calculate, tables
    ):
        calculate.side_effect = lambda fields: {"fields": fields}
        coverage.return_value = self.coverage
        original = deepcopy(self.draft["operations"][0])
        added = review_partition(self.ask, self.draft, 3)
        remainder, separated, _following = self.draft["operations"]
        self.assertEqual(added, [separated])
        self.assertEqual(separated["number"], "011")
        self.assertEqual(separated["drawing_refs"], ["a", "b"])
        self.assertEqual(remainder["drawing_refs"], ["base", "other", "extra"])
        self.assertEqual(separated["work"][0][0]["operation"], "011")
        self.assertEqual(separated["proposal"]["steps"]["1.1"], {"after": 40})
        self.assertEqual(
            self.draft["surfaces"][1]["operation_numbers"], ["011", "015"]
        )
        self.assertIn("Ø40 мм", separated["setups"][0]["name"])
        self.assertTrue(remainder["hold"])
        self.assertEqual(self.draft["route_review"]["before"], original)
        self.assertEqual(calculate.call_count, 2)
        tables.assert_called_once()
        self.assertFalse(review_partition(self.ask, self.draft, 4))
        self.ask.assert_called_once()

    @patch("engineer_helper.time_partition.apply_turning_tables")
    @patch("engineer_helper.time_partition.calculate_operation")
    @patch("engineer_helper.time_partition.route_coverage")
    def test_rejects_lost_coverage(self, coverage, calculate, tables):
        worse = deepcopy(self.coverage)
        worse["modes"]["complete"] -= 1
        coverage.side_effect = [self.coverage, worse]
        original = deepcopy(self.draft["operations"])
        self.assertFalse(review_partition(self.ask, self.draft, 3))
        self.assertEqual(self.draft["operations"], original)
