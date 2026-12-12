import unittest

from engineer_helper.route_estimates import estimate_route
from engineer_helper.transition_resources import incompatibility


def proposal(request):
    return {
        "auxiliary": 1,
        "service": 0.2,
        "rest": 0.1,
        "piece_reference": "Карта",
        "setups": [{"prepare": 3, "finish": 2, "setup_reference": "Карта"}],
        "steps": {
            item["id"]: {
                "count": 1,
                "length": 30,
                "approach": 2,
                "overrun": 1,
                "mode_reference": "Карта",
                "before": 0,
                "after": 10,
                "diameter": 10,
                "feed": 0.1,
                "speed": 45,
                "passes": 1,
            }
            for item in request["steps"]
        },
    }


class EstimateTests(unittest.TestCase):
    def test_only_failed_operations_repeat_and_final_step_survives(self):
        operations = [
            {
                "number": f"{number:03}",
                "surface_ids": ["S01"],
                "kind": "drilling",
                "sources": [],
                "checks": [],
                "setups": [{"name": "А", "transitions": ["Сверлить"] * 2}],
                "work": [
                    [
                        {
                            "surface_id": "S01",
                            "drawing_ref": key,
                            "count": count,
                        }
                        for key, count in [("a", 4), ("b", 6)]
                    ]
                ],
            }
            for number in range(5, 36, 5)
        ]
        calls = []

        def ask(task):
            group = task["operations"]
            calls.append([row["number"] for row in group])
            if len(calls) == 1:
                group = group[:-1]
            elif len(calls) == 2:
                raise RuntimeError("API")
            return {
                "estimates": {row["number"]: proposal(row) for row in group}
            }

        estimate_route(
            ask,
            operations,
            [{"id": "S01", "dimension_refs": ["a", "b"]}],
            {"a": {"label": "4 отв. ⌀10"}, "b": {"label": "6 отв. ⌀10"}},
            "",
            {},
            None,
            None,
        )
        self.assertEqual(calls[1], ["025"])
        self.assertNotIn("calculation", operations[4])
        self.assertIn("calculation", operations[0])
        last = operations[-1]["calculation"]
        self.assertEqual(last["status"], "calculated")
        steps = last["fields"]["setups"][0]["transitions"]
        self.assertEqual([step["count"] for step in steps], [4, 6])
        self.assertEqual(steps[0]["resource"]["status"], "purchase")

    def test_pitch_conflict(self):
        item = {
            "name": "M18",
            "quantity": 1,
            "thread": {"diameter_mm": 18, "pitch_mm": 2.5},
        }
        callout = {"diameter_mm": 18, "pitch_mm": 1.5, "tolerance": "6H"}
        self.assertIn("шаг", incompatibility(item, callout, "threading", {}))
