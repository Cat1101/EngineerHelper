import unittest

from engineer_helper.diameter_review import validated_chain
from engineer_helper.finishing_allowance import (
    allowance_issue,
    declared_allowance,
)
from engineer_helper.route_estimates import read_step, route_requests
from engineer_helper.route_plan import plan_work
from engineer_helper.time_coverage import chain_review, route_coverage


class FinishingAllowanceTests(unittest.TestCase):
    def setUp(self):
        self.action = (
            "Черновое точение наружных цилиндрических ступеней "
            "⌀109, ⌀85 с припуском 1,5–2 мм на диаметр под отделку."
        )
        self.allowance = declared_allowance(self.action)

    def test_only_explicit_uniform_external_allowances_are_binding(self):
        for action in (
            self.action.replace("на диаметр ", ""),
            self.action.replace("наружных", "внутренних"),
            self.action.replace("1,5–2", "2–1"),
            self.action.replace("1,5–2", "~1,5"),
            self.action.replace("под отделку", "только для ⌀85"),
            self.action + " Припуск на фланец 0,1 мм на сторону.",
        ):
            with self.subTest(action=action):
                self.assertIsNone(declared_allowance(action))
        self.assertEqual(self.allowance["min_diameter_mm"], 1.5)
        self.assertEqual(self.allowance["max_diameter_mm"], 2)

    def test_radial_stock_is_converted_once_and_requires_positive_removal(
        self,
    ):
        allowance = declared_allowance(
            "Черновое точение наружных ступеней. "
            "Припуск на чистовую обработку 0,5 мм на сторону."
        )
        self.assertEqual(allowance["min_diameter_mm"], 1)
        self.assertIn(
            "не оставляет", allowance_issue(allowance, [109, 109], 110, 110)
        )
        self.assertFalse(allowance_issue(allowance, [109, 109], 111, 110))
        self.assertTrue(allowance_issue(allowance, [109, 109], 111, 109.9))
        self.assertTrue(allowance_issue(allowance, [109, 109], 111, 110.1))

    def test_preflight_covers_all_zones_even_when_no_calculation_arrives(self):
        for common in (False, True):
            with self.subTest(common=common):
                self.check_preflight(common)

    def check_preflight(self, common):
        stock = {"form": "round", "diameter": 110}
        raw = {
            "turning_phase": "rough",
            "common_pass": common,
            "common_basis": "От торца до уступа",
        }
        operation = {
            "kind": "turning",
            "number": "010",
            "surface_ids": ["S02", "S01"],
            "title": "Токарная",
            "action": self.action,
            "setups": [{"name": "Установ"}],
            "sources": [],
        }
        surfaces = [
            {
                "id": key,
                "name": key,
                "dimension_refs": [ref],
                "requirement_refs": [],
            }
            for key, ref in [("S01", "a"), ("S02", "b")]
        ]
        evidence = {"a": {"label": "⌀109"}, "b": {"label": "⌀85"}}
        plan = {"operations": [raw], "stock": stock}
        plan_work(plan, [operation], surfaces, evidence, None)
        _, requests = route_requests([operation], surfaces, evidence, stock)
        request = requests[0]
        self.assertEqual(len(request["allowance_issues"]), 1)
        self.assertIn("S01 / a", request["allowance_issues"][0])
        self.assertIn("остаётся 1 мм", operation["checks"][0])
        draft = {
            "operations": [operation],
            "surfaces": surfaces,
            "evidence": evidence,
        }
        gaps = route_coverage(draft)["times"]["gaps"]
        self.assertIn(operation["checks"][0], gaps["010"])
        step = read_step(
            operation,
            request["steps"][-1],
            {"cut": "skin", "before": 110, "after": 109.5},
        )
        self.assertIn("a · До точения", str(step["issues"]))
        self.assertNotIn("b ·", str(step["issues"]))
        self.assertEqual(stock["diameter"], 110)

    def test_correction_and_replay_use_actual_final_size_in_tolerance(self):
        chain = {
            "target_mm": [54.96, 55],
            "stock_mm": 75,
            "steps": [
                {"key": "005/1/1", "finishing_allowance": self.allowance},
                {"key": "010/1/1"},
            ],
        }
        proposal = {
            "005/1/1": {
                "before": 75,
                "after": 56.46,
                "mode_reference": "Черновая",
            },
            "010/1/1": {
                "before": 56.46,
                "after": 55,
                "mode_reference": "Отделка",
            },
        }
        draft = {"evidence": {"a": {"label": "⌀55h8(-0,04)"}}}
        surface = {"dimension_refs": ["a"]}

        def replay():
            entries = []
            for item in chain["steps"]:
                key = item["key"]
                step = {
                    **proposal[key],
                    **item,
                    "drawing_ref": "a",
                    "method": "turning",
                }
                side = (step["before"] - step["after"]) / 2
                result = {
                    "metrics": [{"name": "Припуск на сторону", "value": side}],
                    "reference": step["mode_reference"],
                }
                entries.append((key, step, result))
            return chain_review(entries, draft, surface)["issues"]

        self.assertFalse(validated_chain(chain, proposal))
        self.assertIn("минимум Ø56.5", str(replay()))
        proposal["010/1/1"]["after"] = 54.96
        self.assertTrue(validated_chain(chain, proposal))
        self.assertFalse(replay())
