import unittest

from engineer_helper.route_plan import plan_work, stock_review
from engineer_helper.surfaces import surface_map


class PlanTests(unittest.TestCase):
    def test_mass_of_finished_part_is_not_a_casting_limit(self):
        raw = {"form": "casting", "finished_kg": 4.1, "material": "ВЧ45"}
        limits = {
            "casting": {"min_kg": 5, "max_kg": 2500, "materials": ["ВЧ45"]}
        }
        plan = {"stock": raw}
        self.assertIsNone(stock_review(plan, {}, limits)["within_limits"])
        raw.update(mass_kg=4.8, mass_basis="Карта литья")
        self.assertFalse(stock_review(plan, {}, limits)["within_limits"])
        raw["mass_kg"] = 5
        self.assertTrue(stock_review(plan, {}, limits)["within_limits"])

    def test_groups_and_duplicate_views(self):
        evidence = {
            key: {"label": "7 отв. M5-6Н", "status": "extracted"}
            for key in ["a", "b"]
        }
        surface = {"name": "Отверстия", "dimension_refs": ["a", "b"]}
        surfaces = surface_map(
            {"surfaces": [surface, surface]}, evidence, None
        )
        self.assertEqual(len(surfaces), 1)
        op = {
            "surface_ids": ["S01"],
            "number": "005",
            "kind": "drilling",
            "title": "Сверление",
            "setups": [{"name": "А"}],
        }
        preliminary = plan_work(
            {"operations": [{}]}, [op], surfaces, evidence, None
        )
        self.assertEqual([x["count"] for x in op["work"][0]], [7, 7])
        self.assertEqual([x["drawing_ref"] for x in op["work"][0]], ["a", "b"])
        op["setups"].clear()
        self.assertTrue(preliminary[0]["setups"])
