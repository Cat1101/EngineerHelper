import unittest

from engineer_helper.machining_time import calculate_operation
from engineer_helper.parameters import (
    compare_scenarios,
    document_input,
    parameter,
)
from engineer_helper.route_totals import summarize, update_time
from engineer_helper.time_acceptance import recheck_route
from engineer_helper.time_report import summary_rows


def inspection(
    number, scenario=False, batch_scenario=False, kind="inspection"
):
    step = {
        "method": kind,
        "count": 1,
        "minutes": 2,
        "mode_reference": "Хронометраж",
    }
    if kind == "heat_treatment":
        step.update(load=4, cycle=30)
    fields = {
        "scenario": scenario,
        "batch_assumption": batch_scenario or scenario,
        "batch_size": 5,
        "batch_reference": "Производственный заказ",
        "auxiliary": 1,
        "service": 0.1,
        "rest": 0.2,
        "piece_reference": "Протокол измерений",
        "setups": [
            {
                "setup_total": 10,
                "setup_reference": "Журнал",
                "transitions": [step],
            }
        ],
    }
    return {
        "number": number,
        "kind": kind,
        "setups": [{"transitions": ["Измерить"]}],
        "calculation": calculate_operation(fields),
    }


class ParameterTests(unittest.TestCase):
    def test_revision_attributes_changed_assumptions_to_the_engineer(self):
        first = inspection("005", scenario=True)
        second = inspection("010", scenario=True)
        draft = {"operations": [first, second], "parameter_version": 2}
        fields = {
            **first["calculation"]["fields"],
            "batch_size": 8,
            "auxiliary": 2,
        }
        revised = update_time(
            {"draft": draft, "number": "005", "fields": fields}
        )
        for op in revised["operations"]:
            graph = op["calculation"]["parameters"]
            self.assertEqual(graph["order.batch_size"]["origin"], "engineer")
            self.assertEqual(graph["order.batch_size"]["status"], "estimate")
            self.assertTrue(graph["order.batch_size"]["alternative"])
            self.assertEqual(graph["operation.service"]["origin"], "model")
        graph = revised["operations"][0]["calculation"]["parameters"]
        self.assertEqual(graph["operation.auxiliary"]["origin"], "engineer")

    def test_replay_recomputes_metrics_and_graph_without_mutating_archive(
        self,
    ):
        operation = inspection("005")
        draft = {"operations": [operation], "parameter_version": 1}
        record = {"draft": draft, "standard": summarize(draft)}
        recheck_route(record)
        self.assertEqual(record["replay"]["changed"], {})
        record["draft"] = draft
        operation["explanation"] = "Старый итог"
        operation["calculation"]["fields"]["auxiliary"] = 4
        recheck_route(record)
        self.assertIn("parameters", record["replay"]["changed"]["005"])
        self.assertAlmostEqual(record["standard"]["rows"][0]["piece"], 6.3)
        self.assertAlmostEqual(
            record["recorded_standard"]["rows"][0]["piece"], 3.3
        )
        self.assertIn("explanation", operation)
        self.assertNotIn("explanation", record["draft"]["operations"][0])
        operation["calculation"]["fields"]["auxiliary"] = -1
        record["draft"] = draft
        recheck_route(record)
        self.assertIn("005", record["replay"]["failed"])
        self.assertIsNone(record["standard"]["totals"]["piece"])

    def test_strict_scope_and_server_value(self):
        cell = {
            "id": "q",
            "document_id": "d",
            "sha256": "a" * 64,
            "page": 5,
            "row": "3",
            "column": "1",
            "region": [1, 2, 3, 4],
            "raw": "1,2",
            "value": 1.2,
            "reason": "Проверено",
            "notes": [],
            "table": "4",
            "parameter": "auxiliary",
            "unit": "мин",
            "scope": "op",
            "applicable": True,
        }

        def read(keys):
            return document_input(
                "auxiliary",
                "op",
                "мин",
                {"evidence_id": "q", "value": 15},
                keys,
                lambda _: cell,
            )

        self.assertEqual(read(["q"])["value"], 1.2)
        self.assertEqual(read(["q"])["proposal"]["value"], 15)
        with self.assertRaisesRegex(ValueError, "вне выдачи"):
            read(["r"])
        cell["applicable"] = False
        with self.assertRaises(ValueError):
            read(["q"])

    def test_zero_and_assumptions_need_grounds(self):
        item = parameter("minutes", "setup", 0, "мин", "engineer", "Замер")
        self.assertEqual(item["status"], "incomplete")
        item = parameter("minutes", "setup", 2, "мин", "model", "Оценка")
        self.assertEqual(item["status"], "incomplete")

    def test_disjoint_and_cumulative_totals(self):
        first = inspection("005")
        second = inspection("010", scenario=True)
        draft = {"operations": [first, second], "parameter_version": 1}
        result = summarize(draft)
        source = result["modes"]["sources"]
        assistant = result["modes"]["assistant"]
        self.assertAlmostEqual(source["totals"]["piece"], 3.3)
        self.assertAlmostEqual(assistant["totals"]["piece"], 6.6)
        self.assertEqual(source["excluded"]["setup"], ["010"])
        self.assertEqual(assistant["coverage"]["setup"], 2)
        rows = list(summary_rows(result))
        self.assertEqual(rows[-2][4], "3,3 · 1 из 2")
        self.assertEqual(rows[-1][4], "6,6 · 2 из 2")
        self.assertEqual(
            second["calculation"]["parameters"]["unit"]["status"], "estimate"
        )
        self.assertEqual(summarize(draft), result)

    def test_only_dependent_measures_inherit_batch(self):
        ops = [
            inspection("005", batch_scenario=True),
            inspection("010", batch_scenario=True, kind="heat_treatment"),
        ]
        result = summarize({"operations": ops, "parameter_version": 1})
        values = result["modes"]["sources"]["totals"]
        self.assertAlmostEqual(values["piece"], 3.3)
        self.assertEqual(values["setup"], 20)
        self.assertIsNone(values["unit"])
        self.assertEqual(result["rows"][1]["states"]["piece"], "estimate")

    def test_legacy_and_missing_sources(self):
        draft = {"operations": [inspection("005", True)]}
        self.assertNotIn("modes", summarize(draft))
        draft["parameter_version"] = 1
        self.assertIsNone(
            summarize(draft)["modes"]["sources"]["totals"]["piece"]
        )

    def test_extrema_keep_entire_comparable_options(self):
        main = {
            "basis": "Протокол",
            "work_id": "a",
            "value": 2,
            "status": "estimate",
            "method": "test",
            "unit": "мин",
            "batch_size": 3,
        }
        minimum = {**main, "value": 1, "preset": "low"}
        maximum = {**main, "value": 3, "batch_size": 4}
        result = compare_scenarios(
            {"main": main, "minimum": minimum, "maximum": maximum}
        )
        self.assertEqual(result, {"main": main, "minimum": minimum})
