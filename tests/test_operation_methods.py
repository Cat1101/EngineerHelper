import unittest

from engineer_helper.machining_time import calculate_operation, transition


class MethodTests(unittest.TestCase):
    def setUp(self):
        self.step = {
            "method": "inspection",
            "minutes": 4,
            "count": 1,
            "mode_reference": "Карта контроля",
        }
        self.setup = {
            "setup_id": "A",
            "prepare": 18,
            "finish": 2,
            "setup_reference": "Карта наладки",
            "transitions": [self.step],
        }
        self.data = {
            "batch_size": 10,
            "batch_reference": "Заказ",
            "auxiliary": 1,
            "service": 0.6,
            "rest": 0.4,
            "piece_reference": "Хронометраж",
            "setups": [self.setup],
        }

    def test_batch_and_setup(self):
        for size, minutes, unit in [(10, 80, 8), (20, 140, 7)]:
            self.data["batch_size"] = size
            result = calculate_operation(self.data)
            self.assertEqual(
                [item["value"] for item in result["summary"]],
                [4, 6, 20, minutes, unit],
            )
        self.data["setups"].append(self.setup.copy())
        result = calculate_operation(self.data)
        self.assertEqual(result["summary"][2]["value"], 20)
        self.assertEqual(result["summary"][0]["value"], 8)
        self.data["setups"][1]["finish"] = 1
        self.assertIsNone(
            calculate_operation(self.data)["summary"][2]["value"]
        )

    def test_heat_cycle_and_concurrent_work(self):
        self.step.update(method="heat_treatment", minutes=12, load=4, cycle=90)
        self.assertEqual(transition(self.step)["minutes"], 3)
        self.step["parallel"] = "A"
        self.setup["transitions"].append({**self.step, "minutes": 20})
        result = calculate_operation(self.data)
        self.assertEqual(result["summary"][0]["value"], 6)
        step = result["setups"][0]["transitions"][0]
        self.assertEqual(step["minutes"], 3.6)
        self.assertEqual(step["metrics"][2]["value"], 270)
        self.data["batch_size"] = 12
        self.assertEqual(
            calculate_operation(self.data)["summary"][0]["value"], 5
        )

    def test_combined_percentage_and_zero(self):
        self.data.update(service=None, rest=None, service_rest_percent=6)
        self.assertEqual(
            calculate_operation(self.data)["summary"][1]["value"], 5.3
        )
        self.data["auxiliary"] = 0
        self.assertEqual(
            calculate_operation(self.data)["status"], "incomplete"
        )

    def test_machine_settings_and_travel(self):
        self.step.update(
            method="threading",
            internal=True,
            before=16.5,
            after=18,
            speed=40,
            diameter=18,
            feed=1.5,
            length=25,
            approach=3,
            overrun=2,
            count=6,
            passes=1,
            rpm_steps=[400, 600, 800],
        )
        self.assertAlmostEqual(transition(self.step)["minutes"], 0.2)
        for method in ["grinding", "splines"]:
            self.step.update(method=method, before=20, internal=False, feed=30)
            self.assertEqual(transition(self.step)["minutes"], 6)
        self.step["feed_limit"] = 20
        self.assertIsNone(transition(self.step)["minutes"])
