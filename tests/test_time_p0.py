import unittest

from engineer_helper.time_diagnostics import audit, dependencies


class DiagnosticTests(unittest.TestCase):
    def test_dependent_missing_value_is_not_root(self):
        graph = {
            "piece": {"depends": ["main"], "issues": ["Нет значения"]},
            "main": {"depends": ["length"]},
        }
        self.assertEqual(dependencies(graph, "piece"), {"length"})

    def test_missing_calculation_stays_in_denominator(self):
        operation = {
            "number": "005",
            "kind": "turning",
            "hold": "Уточнить установ",
            "setups": [{"transitions": ["Точить"]}],
        }
        report = audit({"operations": [operation]})
        self.assertEqual(report["counts"]["assistant"]["steps"], [0, 1])
        self.assertEqual(report["counts"]["sources"]["both"], 0)
        self.assertIn("setup.1.finish", report["details"]["005"]["causes"])


class ReplayTests(unittest.TestCase):
    def test_recording_is_immutable_and_scoped(self):
        from engineer_helper.time_replay import recorded_actions

        raw = {"finish": {"seconds": 40}, "mount": {}}
        ask = recorded_actions({"number": "005", "action_proposal": raw})
        task = {
            "stage": "actions",
            "operations": {"005": {"actions": {"finish": {}}}},
        }
        reply = ask(task)["005"]
        self.assertNotIn("mount", reply)
        reply["finish"]["seconds"] = 1
        self.assertEqual(raw["finish"]["seconds"], 40)
        with self.assertRaises(ValueError):
            ask({**task, "stage": "other"})


class IndependentTests(unittest.TestCase):
    def test_setup_repair_without_cutting_time(self):
        from engineer_helper.time_actions import review_actions

        spec = {"name": "Сдать", "scope": "batch", "count": 1}
        valid = {
            **spec,
            "seconds": 60,
            "verify": "Замер",
            "reason": "Сдача",
            "alternative": "Склад",
        }
        op = {"number": "010", "hold": "Уточнить размер"}
        request = {"actions": {"finish": spec}, "setups": [{}]}
        result = review_actions(
            lambda task: {"010": {"finish": valid}},
            [op],
            {"010": request},
            {"010": {"finish": {}}},
        )
        self.assertEqual(result["010"]["finish"], valid)

    def test_unknown_tool_count_does_not_remove_batch(self):
        from engineer_helper.time_actions import action_request

        fields = {
            "time_basis": {"conditions": {}},
            "setups": [{"transitions": [{"cut": "unknown", "passes": 1}]}],
        }
        self.assertEqual(
            set(action_request(fields)), {"prepare", "adjust", "finish"}
        )


class MethodTests(unittest.TestCase):
    def test_hole_and_face_are_not_longitudinal(self):
        from engineer_helper.machining_time import transition
        from engineer_helper.thread_preparation import method_for, surface_mode

        hole = {"label": "Центральное отверстие"}
        face = {"label": "Торцевая поверхность у фланца"}
        self.assertEqual(method_for("turning", hole), "drilling")
        self.assertEqual(surface_mode("turning", face), "facing")
        row = transition({"method": "turning", "surface_mode": "facing"})
        self.assertIsNone(row["minutes"])
        self.assertIn("радиального", str(row["missing"]))
        self.assertEqual(
            surface_mode("turning", {"label": "Цилиндр у торца"}),
            "longitudinal",
        )
