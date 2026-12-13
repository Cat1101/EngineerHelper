import unittest

from engineer_helper.machining_time import calculate_operation
from engineer_helper.route_estimates import estimate_request, proposed_inputs
from engineer_helper.route_plan import plan_work
from engineer_helper.time_coverage import route_coverage
from engineer_helper.time_supplements import chain_inputs


class CommonPassTests(unittest.TestCase):
    def setUp(self):
        self.plan = {
            "operations": [
                {
                    "turning_phase": "rough",
                    "common_pass": True,
                    "common_basis": "От торца до бурта",
                },
                {"turning_phase": "finish"},
            ]
        }
        self.operations = [
            {
                "number": number,
                "title": "Точение",
                "kind": "turning",
                "surface_ids": ["S1", "S2"],
                "setups": [{"name": "Патрон"}],
                "sources": [],
            }
            for number in ("005", "010")
        ]
        self.surfaces = [
            {
                "id": name,
                "name": name,
                "dimension_refs": [name],
                "requirement_refs": [],
            }
            for name in ("S1", "S2")
        ]
        self.evidence = {"S1": {"label": "Ø50"}, "S2": {"label": "Ø45"}}
        self.stock = {"form": "round", "diameter": 54}

    def plan_route(self):
        plan_work(
            self.plan, self.operations, self.surfaces, self.evidence, None
        )

    def test_one_cut_two_chains(self):
        self.plan_route()
        for index, op in enumerate(self.operations):
            request = estimate_request(op, {})
            steps = {}
            for item in request["steps"]:
                after = (
                    52
                    if not index
                    else 50
                    if item["surface_id"] == "S1"
                    else 45
                )
                steps[item["id"]] = {
                    "cut": "continuous",
                    "before": None if index else 54,
                    "after": after,
                    "passes": 1,
                    "diameter": 52 if index else 54,
                    "length": 45 if index else 90,
                    "approach": 1,
                    "overrun": 1,
                    "mode_reference": "Общий припуск на две зоны",
                }
            fields = proposed_inputs(
                op, request, {"steps": steps}, None, self.stock
            )
            for item in fields["setups"][0]["transitions"]:
                item.update(speed=120, feed=0.25)
            op["calculation"] = calculate_operation(fields)
        chain_inputs(self.operations, self.stock)
        draft = {
            "operations": self.operations,
            "surfaces": self.surfaces,
            "evidence": self.evidence,
            "stock": self.stock,
        }
        coverage = route_coverage(draft)
        self.assertEqual(coverage["allowances"]["complete"], 2)
        self.assertEqual(coverage["modes"]["total"], 3)
        for zones in coverage["chains"].values():
            self.assertEqual(zones[0]["steps"][1]["before"], 52)
            self.assertEqual(zones[0]["steps"][0]["key"], "005/1/1")
        rough = self.operations[0]["calculation"]
        self.assertAlmostEqual(rough["summary"][0]["value"], 92 / (707 * 0.25))
        rough["fields"]["setups"][0]["transitions"][0]["zones"].pop()
        self.assertLess(route_coverage(draft)["allowances"]["complete"], 2)

    def test_cannot_collapse_repeated_holes_or_unexplained_pass(self):
        self.plan["operations"][0]["common_basis"] = ""
        self.plan_route()
        self.assertIn("hold", self.operations[0])
        self.assertEqual(len(self.operations[0]["work"][0]), 2)
