import json
import unittest
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request

from engineer_helper.machining_time import calculate_operation
from engineer_helper.process_draft import estimate_fields, estimate_operations
from engineer_helper.server import AnalysisServer
from http_session import authenticate_test_server


def example():
    return {
        "batch_size": 20,
        "batch_reference": "Заказ",
        "auxiliary": "1,30",
        "service": 0.35,
        "rest": 0.25,
        "piece_reference": "Хронометраж",
        "setups": [
            {
                "prepare": 13,
                "finish": 5,
                "setup_reference": "Карта наладки",
                "transitions": [
                    {
                        "method": "turning",
                        "before": 54,
                        "after": 50,
                        "diameter": 54,
                        "speed": 180,
                        "rpm_limit": 1000,
                        "feed": 0.2,
                        "passes": 2,
                        "length": 105,
                        "count": 4,
                        "mode_reference": "Карта перехода",
                    }
                ],
            }
        ],
    }


class CalculationTest(unittest.TestCase):
    def setUp(self):
        self.data = example()
        self.setup = self.data["setups"][0]
        self.step = self.setup["transitions"][0]

    def test_turning_and_batch(self):
        result = calculate_operation(self.data)
        self.assertEqual(result["status"], "calculated")
        self.assertEqual(result["utilization"], 0.75)
        step = result["setups"][0]["transitions"][0]
        self.assertEqual(
            [m["value"] for m in step["metrics"][:3]], [2, 1, 1000]
        )
        for item, expected in zip(result["summary"], [4.2, 6.1, 18, 140, 7]):
            self.assertAlmostEqual(item["value"], expected)
            self.assertTrue(item["formula"])
            self.assertTrue(item["unit"])

    def test_thread_nominal_does_not_authorize_preparation_diameter(self):
        op = {"surface_ids": ["S01"], "kind": "turning"}
        proposal = {"transition": {"surface_id": "S01", "after": 39}}
        for label in ("М42×2-6g", "7 отв. M5-6Н"):
            with self.assertRaisesRegex(ValueError, "диаметра"):
                estimate_fields(proposal, op, {"S01": [label]})
        proposal["transition"]["count"] = 14
        with self.assertRaisesRegex(ValueError, "суммируйте"):
            estimate_fields(proposal, op, {"S01": ["7 отв. M5-6Н", "⌀4,2"]})

    def test_multiple_setups_and_transitions(self):
        timed = {
            "method": "timed",
            "minutes": 2,
            "count": 3,
            "mode_reference": "Карта",
        }
        self.setup["transitions"].append(timed)
        self.data["setups"].append(
            {
                "prepare": 3,
                "finish": 2,
                "setup_reference": "Карта",
                "transitions": [timed],
            }
        )
        result = calculate_operation(self.data)
        self.assertAlmostEqual(result["summary"][0]["value"], 16.2)
        self.assertEqual(result["summary"][2]["value"], 23)
        self.assertAlmostEqual(result["summary"][3]["value"], 385)

    def test_milling_drilling_and_boring(self):
        self.step.update(method="milling", teeth=4)
        metrics = calculate_operation(self.data)["setups"][0]["transitions"][
            0
        ]["metrics"]
        self.assertEqual(metrics[0]["value"], 4)
        self.assertEqual(metrics[-2]["value"], 800)
        for method, before in [("boring", 46), ("drilling", 0)]:
            self.step.update(method=method, before=before)
            result = calculate_operation(self.data)
            metrics = result["setups"][0]["transitions"][0]["metrics"]
            self.assertEqual(metrics[0]["value"], (50 - before) / 2)

    def test_missing_information_retains_independent_metrics(self):
        self.step.pop("feed")
        self.step.pop("mode_reference")
        result = calculate_operation(self.data)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(len(result["missing"]), 2)
        self.assertIsNone(result["summary"][1]["value"])
        self.assertEqual(result["summary"][2]["value"], 18)
        self.assertIsNone(result["summary"][3]["value"])

    def test_invalid_inputs(self):
        for key, value in [
            ("before", 45),
            ("feed", 0),
            ("count", 1.1),
            ("speed", "NaN"),
            ("length", -3),
        ]:
            with self.subTest(key=key):
                fields = example()
                fields["setups"][0]["transitions"][0][key] = value
                with self.assertRaises(ValueError):
                    calculate_operation(fields)

    def test_local_endpoint(self):
        with AnalysisServer(("127.0.0.1", 0), SimpleNamespace()) as server:
            open_api = authenticate_test_server(server)
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:

                def post():
                    request = Request(
                        f"http://127.0.0.1:{server.server_port}/api/process-time",
                        data=json.dumps(self.data).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    with open_api(request, timeout=5) as response:
                        return json.load(response)

                self.assertEqual(post()["status"], "calculated")
                self.data["batch_size"] = 0
                with self.assertRaises(HTTPError) as error:
                    post()
                self.assertEqual(error.exception.code, 400)
            finally:
                server.shutdown()
                worker.join(timeout=3)

    def test_scenario_rejects_foreign_surface_and_ignores_model_totals(self):
        client = Mock(model="qwen")
        op = {
            "number": "005",
            "kind": "turning",
            "setups": [],
            "surface_ids": ["S01"],
            "sources": [],
            "checks": [],
        }
        inputs = {
            **self.data,
            **self.setup,
            "transition": self.step,
            "piece": 999,
        }
        surfaces = [{"id": "S01", "dimension_refs": ["pdf8"]}]
        for key in ("S02", "S01"):
            self.step["surface_id"] = key
            client.complete.return_value = {
                "content": json.dumps({"estimates": {"005": inputs}})
            }
            estimate_operations(
                client, [op], surfaces, {"pdf8": {"label": "⌀50"}}, "", []
            )
            if key == "S02":
                self.assertNotIn("calculation", op)
        result = op["calculation"]
        self.assertTrue(result["fields"]["scenario"])
        self.assertNotIn("piece", result["fields"])
        self.assertNotEqual(result["summary"][1]["value"], 999)

    def test_scenario_requests_missing_fields_without_changing_model_values(
        self,
    ):
        client = Mock(model="qwen")
        op = {
            "number": "005",
            "kind": "turning",
            "setups": [],
            "surface_ids": ["S01"],
            "sources": [],
            "checks": [],
        }
        inputs = {
            **self.data,
            **self.setup,
            "transition": {**self.step, "surface_id": "S01"},
        }
        client.complete.side_effect = [
            {"content": json.dumps({"estimates": {"005": row}})}
            for row in ({**inputs, "auxiliary": None}, inputs)
        ]
        surfaces = [{"id": "S01", "dimension_refs": ["pdf8"]}]
        estimate_operations(
            client, [op], surfaces, {"pdf8": {"label": "⌀50"}}, "", []
        )
        self.assertIn(
            "corrections",
            client.complete.call_args_list[1].args[0][1]["content"],
        )
        self.assertEqual(op["calculation"]["status"], "calculated")
        self.assertEqual(op["calculation"]["fields"]["auxiliary"], "1,30")
