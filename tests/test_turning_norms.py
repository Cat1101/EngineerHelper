import unittest

from engineer_helper.machining_time import calculate_operation
from engineer_helper.route_estimates import proposed_inputs
from engineer_helper.turning_norms import (
    handling_minutes,
    model_profile,
    setup_minutes,
)


class TurningTests(unittest.TestCase):
    def setUp(self):
        self.operation = {
            "kind": "turning",
            "machines": ["m"],
            "sources": [{"id": "m", "text": "Токарный 1К625", "kind": "pdf"}],
        }
        self.request = {
            "first_cut": True,
            "steps": [
                {
                    "id": "1.1",
                    "surface_id": "S01",
                    "labels": {},
                    "drawing_ref": "x",
                    "count": 1,
                }
            ],
        }
        self.proposal = {
            "conditions": "Универсальный патрон, работа одним резцом",
            "fixture": "chuck",
            "single_tool_cut": True,
            "single_machine": True,
            "change_fixture": False,
            "tool_count": 2,
            "complexity": "simple",
            "clamping": "key_no_alignment",
            "auxiliary": 15,
            "service": 10,
            "rest": 5,
            "setups": [{"setup_total": 40}],
            "steps": {
                "1.1": {
                    "turning_class": "rz80_it12_14",
                    "after": 60,
                    "before": 64,
                    "diameter": 64,
                    "length": 80,
                    "approach": 1,
                    "overrun": 1,
                    "passes": 2,
                    "speed": 150,
                    "feed": 0.1,
                    "mode_reference": "Черновой переход",
                }
            },
        }

    def inputs(self):
        return proposed_inputs(
            self.operation,
            self.request,
            self.proposal,
            None,
            {"round_mass": {"kg": 13}},
        )

    def test_select_cells_and_exclude_double_count(self):
        fields = self.inputs()
        self.assertAlmostEqual(fields["auxiliary"], 1.2 / 1.08 + 2 * 0.49)
        self.assertEqual(fields["service_rest_percent"], 8)
        self.assertEqual(fields["setups"][0]["setup_total"], 9)
        result = calculate_operation(fields)
        self.assertEqual(result["summary"][2]["value"], 9)
        self.assertIsNone(result["summary"][1]["value"])
        self.assertIsNone(result["summary"][0]["value"])
        fields["setups"][0]["finish"] = 1
        with self.assertRaisesRegex(ValueError, "комплекс"):
            calculate_operation(fields)

    def test_manual_sensitivity_only(self):
        fields = self.inputs()
        fields["auxiliary"] = 15
        fields["setups"][0]["transitions"][0].update(
            speed=202, rpm_limit=1000, feed=0.1
        )
        result = calculate_operation(fields)
        values = {row["name"]: row["value"] for row in result["summary"]}
        self.assertAlmostEqual(values["Основное"], 1.64)
        self.assertAlmostEqual(values["Обслуживание"], 0.6656)
        self.assertAlmostEqual(values["Отдых"], 0.6656)
        self.assertAlmostEqual(values["Тшт"], 17.9712)

    def test_unknown_conditions_do_not_select_nearest_row(self):
        self.assertIsNone(model_profile("1К625Д"))
        self.assertIsNone(handling_minutes(20.1, self.proposal))
        self.assertIsNone(setup_minutes(300, self.proposal))
        self.request["first_cut"] = False
        self.assertNotIn("auxiliary", self.inputs())
        self.request["first_cut"] = True
        self.proposal["steps"]["1.1"]["turning_class"] = None
        self.assertNotIn("auxiliary", self.inputs())
        self.proposal["single_machine"] = None
        self.assertNotIn("service_rest_percent", self.inputs())

    def test_model_cannot_supply_noncutting_times(self):
        self.operation["kind"] = "heat_treatment"
        self.proposal["steps"]["1.1"].update(minutes=50, cycle=150, load=10)
        fields = self.inputs()
        step = fields["setups"][0]["transitions"][0]
        self.assertNotIn("minutes", step)
        self.assertNotIn("cycle", step)
        self.assertNotIn("time_basis", fields)
        self.assertEqual(calculate_operation(fields)["status"], "incomplete")
