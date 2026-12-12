import unittest

from engineer_helper.route_estimates import estimate_route, read_step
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
    def test_recover_only_missing_time_and_chain_same_callout(self):
        operations = [
            {
                "number": number,
                "kind": "turning",
                "surface_ids": ["S01"],
                "sources": [],
                "setups": [{"name": "А", "transitions": ["Точить"]}],
                "work": [[{"surface_id": "S01", "drawing_ref": ref}]],
            }
            for number, ref in [("005", "a"), ("010", "a"), ("015", "b")]
        ]

        def ask(task):
            if task["stage"] == "supplement":
                self.assertEqual(task["operations"][0]["fields"], ["rest"])
                return {
                    "005": {"rest": 0.3, "service": 10, "reason": "Допущение"},
                    "010": {"rest": 0.2},
                }
            answers = {}
            for row, size in zip(task["operations"], [54, 50, 48]):
                answer = proposal(row)
                answer["rest"] = None
                answer["steps"]["1.1"].update(before=None, after=size)
                answers[row["number"]] = answer
            return {"estimates": answers}

        estimate_route(
            ask,
            operations,
            [{"id": "S01", "dimension_refs": ["a", "b"]}],
            {"a": {"label": "⌀50"}, "b": {"label": "⌀48"}},
            "",
            {"form": "round", "diameter": 56},
            None,
            None,
        )
        inputs = [op["calculation"]["fields"] for op in operations]
        self.assertEqual(inputs[0]["rest"], 0.3)
        self.assertEqual(inputs[0]["service"], 0.2)
        self.assertEqual(inputs[0]["supplement"]["fields"], ["rest"])
        self.assertIsNone(inputs[1]["rest"])
        sizes = [
            data["setups"][0]["transitions"][0].get("before")
            for data in inputs
        ]
        self.assertEqual(sizes, [56, 54, None])

    def test_unknown_pilot_diameter_cannot_drive_rpm(self):
        request = {
            "drawing_ref": "a",
            "labels": {"a": "М18×1,5"},
            "surface_id": "S01",
            "count": 1,
        }
        step = read_step(
            {"kind": "drilling", "sources": []},
            request,
            {"diameter": 16.5, "after": 16.5},
        )
        self.assertIsNone(step["diameter"])
        self.assertIsNone(step["after"])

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
