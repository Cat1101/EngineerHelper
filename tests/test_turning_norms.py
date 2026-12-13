import json
import unittest
from copy import deepcopy

from engineer_helper.batch_setups import batch_checks
from engineer_helper.machining_time import calculate_operation
from engineer_helper.nii_links import components
from engineer_helper.parameter_details import annotate_parameters
from engineer_helper.route_estimates import proposed_inputs, request_actions
from engineer_helper.route_totals import check_table_edits
from engineer_helper.time_parameters import trace_operation
from engineer_helper.turning_modes import apply_catalog_modes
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

    def batch_operation(self):
        self.proposal["assume_p3"] = True
        self.proposal["steps"]["1.1"].update(
            cut="skin", before=109, after=70, passes=1, turning_class=""
        )
        self.proposal["steps"]["2.1"] = dict(
            self.proposal["steps"]["1.1"], after=65
        )
        first = self.request["steps"][0]
        first["turning_phase"] = "rough"
        self.request["steps"].append(
            dict(first, id="2.1", surface_id="S02", drawing_ref="y")
        )
        groups = [
            {"fixture": "chuck", "clamped_ids": [hold], "surface_ids": [cut]}
            for hold, cut in (("S02", "S01"), ("S01", "S02"))
        ]
        op = {
            **self.operation,
            "number": "005",
            "scope_review": {
                "setups": groups,
                "reason": "Обработать по установам",
            },
            "setups": groups,
            "calculation": calculate_operation(self.inputs()),
        }
        apply_catalog_modes(
            [op], {"material": "Сталь 38Х2МЮА", "round_mass": {"kg": 13}}
        )
        return op

    def batch_answer(self, task):
        request = task["operations"]["005"]
        if task["stage"] == "actions":
            self.assertEqual(
                set(request["actions"]),
                {"mount", "remove", "measure", "position"},
            )
            return {"005": self.manual_actions(request)}
        self.assertEqual(task["stage"], "batch_plan")
        self.assertNotIn("actions", request)
        rows = [
            {
                "insert": data["insert"],
                "complexity": "simple",
                "change_fixture": index == 1,
                "reason": "Универсальное приспособление",
            }
            for index, data in enumerate(request["batch_option"])
        ]
        decision = {
            "strategy": "per_setup",
            "shared": False,
            "one_tool_per_setup": True,
            "reason": "Обработка партии в два этапа",
            "positions": rows,
        }
        return {"005": decision}

    def manual_actions(self, request):
        return {
            key: {
                **spec,
                "seconds": 12,
                "reason": "Замер одного действия",
                "alternative": "Другая оснастка",
                "verify": "Хронометраж",
            }
            for key, spec in request["actions"].items()
        }

    def test_one_setup_charge_per_position_for_consecutive_batches(self):
        op = self.batch_operation()
        request_actions(self.batch_answer, [op], {})
        result = op["calculation"]
        fields = result["fields"]
        self.assertFalse(op["action_issues"])
        self.assertEqual(result["summary"][2]["value"], 9 + 12)
        self.assertNotIn(
            "change", [action["action"] for action in fields["actions"]]
        )
        selected = [
            (scope, value, context["tool_count"])
            for name, scope, value, context in components(fields, {})
            if name == "setup_total"
        ]
        self.assertEqual(selected, [("setup.1", 9, 1), ("setup.2", 12, 1)])
        edited = deepcopy(fields)
        edited["setups"][1]["setup_id"] = "batch-1"
        with self.assertRaises(ValueError):
            check_table_edits(fields, edited)
        with self.assertRaisesRegex(ValueError, "наладка"):
            calculate_operation(edited)
        for field, value in (
            ("insert", "unknown"),
            ("change_fixture", True),
            ("tool_count", 3),
        ):
            edited = deepcopy(fields)
            edited["time_basis"]["batch_setups"][0][field] = value
            with self.assertRaisesRegex(ValueError, "наладка"):
                calculate_operation(edited)

    def test_only_unsupported_setup_uses_three_manual_estimates(self):
        source = self.batch_operation()

        def consult(task):
            if task["stage"] == "batch_plan":
                reply = self.batch_answer(task)
                reply["005"]["positions"][1]["complexity"] = "medium"
                return reply
            request = task["operations"]["005"]
            estimates = self.manual_actions(request)
            self.assertNotIn("prepare_1", estimates)
            self.assertEqual(estimates["prepare_2"]["count"], 1)
            return {"005": estimates}

        request_actions(consult, [source], {})
        result = source["calculation"]
        fields = result["fields"]
        self.assertAlmostEqual(result["summary"][2]["value"], 9.6)
        warnings = " ".join(batch_checks(fields))
        self.assertIn("массу полуфабриката", warnings)
        self.assertIn("S01 Ø70", warnings)
        self.assertIn("S02 Ø65", warnings)
        self.assertIn("первой детали", warnings)
        self.assertNotIn("setup_total", fields["setups"][1])
        selected = [
            scope
            for name, scope, _, _ in components(fields, {})
            if name == "setup_total"
        ]
        self.assertEqual(selected, ["setup.1"])
        graph = trace_operation(source, {}, [])
        self.assertEqual(
            graph["setup.2.finish"]["depends"], ["action.finish_2"]
        )
        self.assertEqual(
            graph["setup.2.prepare"]["depends"],
            ["action.prepare_2", "action.adjust_2"],
        )
        edited = deepcopy(fields)
        edited["setups"][1]["finish"] = 9
        with self.assertRaisesRegex(ValueError, "наладка"):
            calculate_operation(edited)
        edited = deepcopy(fields)
        edited["actions"][-1]["seconds"] += 1
        with self.assertRaisesRegex(ValueError, "наладка"):
            calculate_operation(edited)
        edited = deepcopy(fields)
        edited["actions"][0]["count"] += 1
        with self.assertRaisesRegex(ValueError, "действия"):
            calculate_operation(edited)

    def test_incomplete_or_conflicting_batch_is_never_priced(self):
        source = self.batch_operation()
        for problem in ("insert", "complexity", "duplicate", "count"):
            op = deepcopy(source)

            def consult(task, problem=problem):
                if task.get("repair"):
                    return {}
                reply = self.batch_answer(task)
                plan = reply["005"]
                if problem == "insert":
                    plan["positions"][0]["insert"] = "other"
                if problem == "complexity":
                    plan["positions"][1]["complexity"] = "unknown"
                if problem == "duplicate" and task["stage"] == "actions":
                    reply["005"]["change"] = reply["005"]["mount"]
                if problem == "count":
                    plan["positions"].pop()
                return reply

            with self.subTest(problem=problem):
                request_actions(consult, [op], {})
                if problem == "duplicate":
                    self.assertIsNone(op["calculation"]["summary"][1]["value"])
                    self.assertEqual(
                        op["calculation"]["summary"][2]["value"], 21
                    )
                else:
                    self.assertIsNone(op["calculation"]["summary"][2]["value"])
                self.assertTrue(op["action_issues"])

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

    def test_tailstock_uses_separate_rows_and_length_limit(self):
        conditions = {**self.proposal, "fixture": "chuck_centre"}
        self.assertIsNone(handling_minutes(13, conditions))
        self.assertIsNone(handling_minutes(13, conditions, 501))
        self.assertEqual(handling_minutes(13, conditions, 185)[0], 1.03)
        conditions["clamping"] = "key_alignment_01"
        self.assertEqual(handling_minutes(13, conditions, 185)[0], 1.65)

    def test_model_cannot_supply_noncutting_times(self):
        self.operation["kind"] = "heat_treatment"
        self.proposal["steps"]["1.1"].update(minutes=50, cycle=150, load=10)
        fields = self.inputs()
        step = fields["setups"][0]["transitions"][0]
        self.assertNotIn("minutes", step)
        self.assertNotIn("cycle", step)
        self.assertNotIn("time_basis", fields)
        self.assertEqual(calculate_operation(fields)["status"], "incomplete")

    def test_scenario_metadata_cannot_be_relabelled_as_manual_data(self):
        manual = {"scenario": False, "setups": [{"transitions": [{}]}]}
        previous = {**manual, "scenario": True}
        check_table_edits(previous, manual)
        for key in (
            "time_basis",
            "source_inputs",
            "assume_p3",
            "norms",
            "actions",
        ):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "Очистите"):
                    check_table_edits(previous, {**manual, key: True})
                with self.assertRaisesRegex(ValueError, "табличные"):
                    check_table_edits(previous, {**previous, key: True})
        for key in ("mode_candidate", "mode_table"):
            fields = deepcopy(manual)
            fields["setups"][0]["transitions"][0][key] = {"feed": 0.11}
            with self.assertRaisesRegex(ValueError, "Очистите"):
                check_table_edits(previous, fields)

    def test_p3_selects_available_steps_for_entire_interval(self):
        self.proposal["assume_p3"] = True
        self.proposal["steps"]["1.1"]["cut"] = "continuous"
        stock = {"material": "Сталь 38Х2МЮА", "round_mass": {"kg": 13}}
        op = {
            **self.operation,
            "calculation": calculate_operation(self.inputs()),
        }
        apply_catalog_modes([{"kind": "heat_treatment"}, op], stock)
        self.assertIsNone(op["calculation"]["summary"][0]["value"])
        apply_catalog_modes([op], stock)
        fields = op["calculation"]["fields"]
        step = fields["setups"][0]["transitions"][0]
        self.assertEqual(step["mode_table"]["rpm"], 1000)
        self.assertEqual(step["feed"], 0.11)
        self.assertEqual(step["resource"]["status"], "purchase")
        self.assertAlmostEqual(
            op["calculation"]["summary"][0]["value"], 164 / 110
        )
        edited = deepcopy(fields)
        edited["batch_size"] = 20
        check_table_edits(fields, edited)
        edited["setups"][0]["transitions"][0]["after"] = 40
        with self.assertRaisesRegex(ValueError, "табличные"):
            check_table_edits(fields, edited)

    def test_rough_passes_use_individual_speeds_and_recheck_after_replay(self):
        self.proposal["assume_p3"] = True
        self.proposal["steps"]["1.1"].update(
            cut="skin", before=109, after=70, passes=1
        )
        stock = {"material": "Сталь 38Х2МЮА", "round_mass": {"kg": 13}}
        op = {
            **self.operation,
            "calculation": calculate_operation(self.inputs()),
        }
        apply_catalog_modes([op], stock)
        fields = json.loads(json.dumps(op["calculation"]["fields"]))
        step = fields["setups"][0]["transitions"][0]
        self.assertEqual(step["passes"], 4)
        op["proposal"] = self.proposal
        graph = trace_operation(op, {}, [])
        count = graph["step.1.1.passes"]
        self.assertEqual(count["origin"], "derived")
        self.assertEqual(count["proposal"], 1)
        self.assertEqual(count["value"], 4)
        self.assertEqual(count["status"], "estimate")
        self.assertEqual(len(count["evidence_ids"]), 2)
        self.assertIn("step.1.1.before", count["depends"])
        self.assertEqual(graph["step.1.1.rpm_limit"]["origin"], "document")
        self.assertEqual(graph["step.1.1.feed"]["origin"], "derived")
        self.assertEqual(graph["step.1.1.before"]["origin"], "model")
        annotate_parameters(op, graph, {})
        self.assertEqual(graph["step.1.1.allowance"]["value"], 19.5)
        self.assertEqual(graph["step.1.1.depth"]["value"], 4.875)
        third = "step.1.1.pass.3."
        self.assertEqual(graph[third + "rpm"]["value"], 800)
        self.assertEqual(graph[third + "rpm"]["scope"], "step.1.1.pass.3")
        self.assertIn(third + "minutes", graph["step.1.1.main"]["depends"])
        self.assertIn(third + "rpm", graph[third + "minute_feed"]["depends"])
        self.assertIn("step.1.1.depth", graph[third + "before"]["depends"])
        self.assertAlmostEqual(
            graph[third + "minutes"]["value"], 82 / (800 * 0.21)
        )
        self.assertEqual(
            graph["operation.service_rest_percent"]["origin"], "document"
        )
        self.assertIn("operation.service", graph["piece"]["depends"])
        self.assertEqual(graph["operation.service"]["status"], "estimate")
        passes = step["mode_table"]["passes"]
        self.assertEqual(
            [item["rpm"] for item in passes], [630, 630, 800, 800]
        )
        result = calculate_operation(fields)
        self.assertAlmostEqual(
            result["summary"][0]["value"],
            164 / (630 * 0.21) + 164 / (800 * 0.21),
        )
        self.assertAlmostEqual(fields["auxiliary"], 1.2 / 1.08 + 4 * 0.49)
        step["feed_limit"] = 150
        self.assertIsNone(calculate_operation(fields)["summary"][0]["value"])
        step.pop("feed_limit")
        passes[-1]["rpm"] = 630
        self.assertIsNone(calculate_operation(fields)["summary"][0]["value"])

    def test_unavailable_mode_stays_incomplete(self):
        self.proposal["steps"]["1.1"]["turning_class"] = "rz20_40_it11"
        self.proposal["assume_p3"] = True
        self.proposal["steps"]["1.1"].update(
            cut="skin", before=109, after=70, passes=1
        )
        stock = {"material": "Сталь 38Х2МЮА", "round_mass": {"kg": 13}}
        op = {
            **self.operation,
            "calculation": calculate_operation(self.inputs()),
        }
        apply_catalog_modes([op], stock)
        self.assertIsNone(op["calculation"]["summary"][0]["value"])
        step = op["calculation"]["fields"]["setups"][0]["transitions"][0]
        self.assertNotIn("speed", step)
        self.assertEqual(step["mode_candidate"]["minimum"], 4)
        self.assertIn("P3", step["issues"][0])
