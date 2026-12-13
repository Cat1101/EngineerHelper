import unittest

from engineer_helper.machining_time import calculate_operation
from engineer_helper.parameters import permitted
from engineer_helper.route_estimates import proposed_inputs
from engineer_helper.time_assumptions import (
    apply_mode_estimate,
    resolve_modes,
    select_assumption,
    validate_assumption,
)
from engineer_helper.time_parameters import trace_operation


def offer(value, unit, **details):
    return {
        "value": value,
        "unit": unit,
        "reason": "Уступ ограничивает выход",
        "alternative": "Изменить схему установки",
        "verify": "Проверить карту наладки",
        **details,
    }


class AssumptionTests(unittest.TestCase):
    def test_bad_values_and_unknown_references(self):
        for raw in (
            offer(2, "см"),
            offer(-1, "мм"),
            offer(True, "мм"),
            offer(0, "мм"),
            offer(3, "мм", evidence_id="made-up"),
            offer(3, "мм", alternative=""),
            offer(3, "мм", alternative="null"),
            offer(3, "мм", verify=""),
            offer(3, "мм", reason=""),
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_assumption("approach", raw, "мм")

    def test_no_overwrite_or_aggregate(self):
        for row in ({"mode_table": {"feed": 1}}, {"feed": 0.1}):
            with self.assertRaises(ValueError):
                select_assumption(row, "feed", offer(0.2, "мм/об"), "мм/об")
        with self.assertRaises(ValueError):
            validate_assumption(
                "minutes", offer(3, "мин", action="Вся операция"), "мин"
            )

    def test_structured_inputs_and_calculated_dependencies(self):
        operation = {"kind": "drilling", "sources": []}
        request = {
            "steps": [
                {
                    "id": "1.1",
                    "surface_id": "s",
                    "drawing_ref": "x",
                    "labels": {"x": "Ø8"},
                    "count": 2,
                    "structured": True,
                }
            ]
        }
        assumptions = {
            "approach": offer(2, "мм"),
            "overrun": offer(0, "мм", zero_reason="Дно глухого отверстия"),
            "speed": offer(20, "м/мин"),
            "feed": offer(0.1, "мм/об"),
            "passes": offer(1, "проход"),
            "minutes": offer(2, "мин", action="Сверление"),
        }
        raw = {
            "conditions": "Сталь, сверло Ø8",
            "steps": {
                "1.1": {
                    "before": 0,
                    "zero_reason": "Сплошной металл",
                    "after": 8,
                    "length": 15,
                    "diameter": 8,
                    "mode_reference": "Глухое отверстие",
                    "tool_basis": "Закупить сверло Ø8",
                    "assumptions": assumptions,
                }
            },
        }
        fields = proposed_inputs(operation, request, raw, None, {})
        step = fields["setups"][0]["transitions"][0]
        self.assertIn("minutes", step["rejected_inputs"])
        self.assertNotIn("speed", step)
        with self.assertRaises(ValueError):
            apply_mode_estimate(step, fields, {}, step["pending_mode"])
        fields.update(
            machine_id="m",
            limits={"rpm_limit": 1200},
            auxiliary=1,
            piece_reference="Проверить",
            service_rest_percent=5,
        )
        step.update(rpm_limit=1200, rpm_steps=[250, 500, 1000])
        fields["setups"][0].update(setup_total=5, setup_reference="Проверить")
        operation.update(proposal=raw, calculation=calculate_operation(fields))
        resolve_modes([operation], {"material": "Сталь"})
        graph = trace_operation(operation, {"x": {}}, [])
        self.assertEqual(
            graph["step.1.1.speed"]["proposal"], assumptions["speed"]
        )
        self.assertAlmostEqual(graph["main"]["value"], 17 * 2 / 50)
        for key in ("step.1.1.overrun", "main", "piece", "batch", "unit"):
            self.assertTrue(permitted(graph[key], "assistant"), key)
            self.assertFalse(permitted(graph[key], "sources"), key)

    def test_furnace_separates_cycle_and_labor(self):
        request = {
            "steps": [
                {
                    "id": "1.1",
                    "surface_id": "",
                    "drawing_ref": None,
                    "labels": {},
                    "count": 1,
                    "structured": True,
                }
            ]
        }
        assumptions = {
            "minutes": offer(3, "мин", action="Загрузка корзины"),
            "cycle": offer(90, "мин"),
            "load": offer(6, "шт."),
        }
        raw = {"steps": {"1.1": {"assumptions": assumptions}}}
        fields = proposed_inputs(
            {"kind": "heat_treatment"}, request, raw, None, {}
        )
        result = calculate_operation(fields)
        self.assertAlmostEqual(result["summary"][0]["value"], 0.6)
        self.assertIsNone(result["summary"][1]["value"])
