import unittest

from engineer_helper.machining_time import calculate_operation
from engineer_helper.missing_parameters import (
    FillBudget,
    apply_values,
    fill_missing_parameters,
)
from engineer_helper.process_draft import stage_instructions


def input_value(value):
    return {
        "value": value,
        "unit": "мм",
        "reason": "Выход за край",
        "alternative": "Остановиться у уступа",
        "verify": "Проверить упоры",
    }


def response(scopes):
    return {
        "tool": "check_parameters",
        "values": {
            name: {"approach": input_value(1), "overrun": input_value(2)}
            for name in scopes
        },
    }


class ParameterReviewTests(unittest.TestCase):
    def setUp(self):
        steps = [
            {
                "method": "turning",
                "cut": "continuous",
                "before": 42,
                "after": 40,
                "diameter": 42,
                "count": 1,
                "mode_reference": "Карта",
                "speed": 75,
                "feed": 0.1,
                "length": 15,
                "approach": None,
                "overrun": None,
                "passes": 1,
                "drawing_ref": str(index),
            }
            for index in range(5)
        ]
        self.fields = {
            "scenario": True,
            "setups": [{"transitions": steps}],
            "service_rest_percent": 8,
            "auxiliary": 2,
        }
        self.op = {
            "kind": "turning",
            "number": "100",
            "setups": [{"name": "Центры", "transitions": ["Точить"] * 5}],
            "calculation": calculate_operation(self.fields),
        }

    def run_fill(self, ask, **options):
        return fill_missing_parameters(ask, [self.op], {}, {}, **options)

    def test_partial_preserves_four_steps_and_refuses_unrequested_changes(
        self,
    ):
        calls = []

        def ask(task):
            names = list(task["targets"])
            calls.append(names)
            if len(calls) == 1:
                result = response(names[:-1])
                result["values"]["step.1.1"]["speed"] = input_value(12)
                result["values"]["step.4.1"] = {}
                return result
            return response([])

        self.run_fill(ask)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[-1], ["step.1.5"])
        result = self.op["calculation"]
        steps = result["fields"]["setups"][0]["transitions"]
        self.assertEqual(steps[0]["speed"], 75)
        self.assertIsNone(
            self.fields["setups"][0]["transitions"][0]["approach"]
        )
        self.assertIsNone(result["summary"][0]["value"])
        self.assertIn("Установ 1, переход 5 · Перебег, мм", result["missing"])
        self.assertEqual(len(self.op["parameter_review"][0]["accepted"]), 8)

    def test_echoed_missing_group_preserves_address_and_checks(self):
        def ask(task):
            result = response(task["targets"])
            for name, changes in result["values"].items():
                changes["speed"] = input_value(400)
                result["values"][name] = {"missing": changes}
            return result

        self.run_fill(ask)
        event = self.op["parameter_review"][0]
        self.assertEqual(len(event["accepted"]), 10)
        self.assertIn("speed", event["rejected"]["step.1.1"])

    def test_flat_parameter_addresses_still_validate_units(self):
        def ask(task):
            return {
                "tool": "check_parameters",
                "values": {
                    "step.1.1.approach": input_value(2),
                    "step.1.1.overrun": {**input_value(3), "unit": "мин"},
                },
            }

        self.run_fill(ask)
        event = self.op["parameter_review"][0]
        self.assertEqual(event["accepted"], ["step.1.1.approach"])
        self.assertIn("overrun", event["rejected"]["step.1.1"])

    def test_percent_explanation_preserves_base_and_source_rules(self):
        name = "service_rest_percent"
        target = {"missing": {name: "%"}}
        proposal = dict(
            input_value(4),
            unit="%",
            base="operating_net",
            action="Смена мерительного инструмента",
        )
        fields = {}
        self.assertFalse(
            apply_values(fields, "operation", {name: proposal}, target, {})
        )
        self.assertEqual(fields[name], 4)
        self.assertEqual(
            fields["assumptions"][name]["action"], proposal["action"]
        )
        for change in (
            {"action": 5},
            {"base": "batch"},
            {"source": "invented"},
            {"unit": "мин"},
        ):
            errors = apply_values(
                {}, "operation", {name: {**proposal, **change}}, target, {}
            )
            self.assertIn(name, errors)

    def test_inspect_then_compute(self):
        def ask(task):
            names = list(task["targets"])
            if "settings" not in task:
                return {**response([]), "inspect": [names[0], "step.9.9"]}
            self.assertEqual(list(task["settings"]), [names[0]])
            return response(names)

        self.run_fill(ask)
        self.assertIsNotNone(self.op["calculation"]["summary"][1]["value"])
        self.assertIsNone(self.op["calculation"]["summary"][2]["value"])

    def test_adjacent_higher_shoulder_blocks_exit_without_losing_other_steps(
        self,
    ):
        steps = self.fields["setups"][0]["transitions"]
        steps[0]["after"] = 41
        for index, step in enumerate(steps[:2]):
            step["length_source"] = {
                "ends": [100 + 50 * index, 150 + 50 * index],
                "axis": "horizontal",
                "mm": 15,
                "refs": ["r"],
            }

        def ask(task):
            targets = task["targets"]
            result = response(targets)
            for scope in targets:
                result["values"][scope]["overrun"]["edge"] = "start"
            if "rejected" in task:
                self.assertIn("уступ", str(task["rejected"]))
                self.assertEqual(list(targets), ["step.1.2"])
            return result

        self.run_fill(ask)
        checked = self.op["calculation"]["fields"]["setups"][0]["transitions"]
        self.assertIsNone(checked[1]["overrun"])
        self.assertEqual(checked[0]["overrun"], 2)

    def test_budget_and_stagnation(self):
        self.assertEqual(
            self.run_fill(None, budget=FillBudget(max_calls=0)).calls, 0
        )
        self.assertEqual(self.run_fill(lambda task: response([])).calls, 1)
        self.op["engineer_inputs"] = ["step.1.1.approach"]

        def answer(task):
            self.assertNotIn(
                "approach", task["targets"]["step.1.1"]["missing"]
            )
            return response(["step.1.1"])

        budget = self.run_fill(
            answer, usage=lambda: {"total_tokens": 1, "cost_rub": 4}
        )
        self.assertEqual(budget.calls, 1)
        step = self.op["calculation"]["fields"]["setups"][0]["transitions"][0]
        self.assertIsNone(step["approach"])
        self.assertEqual(step["overrun"], 2)

    def test_instructions_are_scoped(self):
        self.assertIn(
            "check_parameters", stage_instructions("fill_missing_parameters")
        )
        self.assertNotIn("check_parameters", stage_instructions("explain"))
