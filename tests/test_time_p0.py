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
