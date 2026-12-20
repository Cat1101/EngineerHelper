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


class ThreadTests(unittest.TestCase):
    def test_two_groups_keep_distinct_refs_and_counts(self):
        from engineer_helper.thread_preparation import plan_tapping

        refs = ["a", "b", "c"]
        work = [
            {"drawing_ref": ref, "count": 7 if ref != "c" else 1}
            for ref in refs
        ]
        op = {
            "kind": "drilling",
            "action": "Сверление и нарезание резьбы",
            "work": [work],
            "setups": [{"transitions": refs}],
        }
        evidence = {
            ref: {"label": "7 отв. M5-6Н" if ref != "c" else "M12-6H"}
            for ref in refs
        }
        plan_tapping([op], evidence)
        self.assertEqual(op["tapping_pairs"], refs)
        self.assertEqual(
            [(s["drawing_ref"], s["count"]) for s in op["work"][0]],
            [("a", 7)] * 2 + [("b", 7)] * 2 + [("c", 1)] * 2,
        )

    def test_nearby_thread_does_not_change_plain_turning(self):
        from engineer_helper.route_estimates import read_step

        request = {
            "labels": {"a": "⌀48", "b": "M48×1,5-6g"},
            "count": 1,
            "surface_id": "s",
            "drawing_ref": "a",
        }
        operation = {"kind": "turning", "sources": []}
        raw = {"before": 60, "after": 50}
        step = read_step(operation, request, raw)
        self.assertEqual(step["after"], 50)
        request["drawing_ref"] = "b"
        self.assertEqual(
            read_step(operation, request, raw)["thread_stage"],
            "external_blank",
        )
        operation["kind"] = "threading"
        self.assertEqual(
            read_step(operation, request, raw)["thread_stage"], "external_cut"
        )


class HoldTests(unittest.TestCase):
    def test_scoped_and_dependent_holds(self):
        from engineer_helper.time_holds import dependency_holds, held

        a = {"surface_id": "A", "drawing_ref": "a"}
        b = {"surface_id": "B", "drawing_ref": "b"}
        first = {
            "number": "010",
            "work": [[a, b]],
            "hold": "Зажим",
            "hold_scope": {"reason": "Зажим", "surfaces": ["A"]},
        }
        second = {"number": "020", "work": [[a, b]]}
        dependency_holds([first, second])
        for operation in [first, second]:
            self.assertTrue(held(operation, a))
            self.assertFalse(held(operation, b))
            self.assertTrue(held(operation, {"zones": [a, b]}))
        first["hold"] = "Неизвестная проблема"
        self.assertTrue(held(first, b))


class GeometryTests(unittest.TestCase):
    def operation(self):
        from engineer_helper.machining_time import calculate_operation

        work = {"surface_id": "A", "drawing_ref": "a", "label": "Отверстие"}
        step = {
            **work,
            "method": "drilling",
            "before": 3,
            "after": 5,
            "diameter": 5,
            "mode_reference": "Режим",
            "passes": 1,
            "count": 1,
            "speed": 30,
            "feed": 0.1,
            "approach": 1,
            "overrun": 1,
            "issues": ["Не задана осевая длина ступени"],
        }
        fields = {
            "scenario": True,
            "setups": [{"transitions": [step]}],
            "service_rest_percent": 8,
        }
        return {
            "number": "010",
            "kind": "drilling",
            "work": [[work]],
            "surface_ids": ["A"],
            "setups": [{"name": "А", "transitions": ["Сверлить"]}],
            "calculation": calculate_operation(fields),
        }

    def test_scoped_length_and_no_manual_overwrite(self):
        from engineer_helper.missing_parameters import fill_missing_parameters

        evidence = {
            "a": {"label": "⌀5"},
            "b": {"label": "10", "box": [0, 0, 10, 5]},
        }

        def answer(task):
            self.assertIn(
                "b", task["targets"]["step.1.1"]["geometry"]["dimensions"]
            )
            return {
                "tool": "check_parameters",
                "values": {
                    "step.1.1": {
                        "length": {
                            "length_refs": ["b"],
                            "length_basis": "Глубина на разрезе",
                        },
                        "speed": 900,
                    }
                },
            }

        op = self.operation()
        fill_missing_parameters(answer, [op], {}, evidence)
        step = op["calculation"]["fields"]["setups"][0]["transitions"][0]
        self.assertEqual(step["length"], 10)
        self.assertEqual(step["speed"], 30)
        self.assertEqual(step["issues"], [])
        self.assertIsNotNone(op["calculation"]["summary"][0]["value"])
        self.assertIsNone(op["calculation"]["summary"][1]["value"])
        op = self.operation()
        op["engineer_inputs"] = ["step.1.1.length"]
        self.assertEqual(
            fill_missing_parameters(answer, [op], {}, evidence).calls, 0
        )

    def test_invalid_ref_stops_without_improvement(self):
        from engineer_helper.missing_parameters import fill_missing_parameters

        evidence = {
            "a": {"label": "⌀5"},
            "b": {"label": "10", "box": [0, 0, 10, 5]},
        }
        op = self.operation()
        reply = {
            "tool": "check_parameters",
            "values": {
                "step.1.1": {
                    "length": {
                        "length_refs": ["foreign"],
                        "length_basis": "Чужой вид",
                    }
                }
            },
        }
        budget = fill_missing_parameters(
            lambda task: reply, [op], {}, evidence
        )
        self.assertEqual(budget.calls, 1)
        self.assertEqual(op["parameter_review"][0]["stop"], "Нет улучшения")
        self.assertIsNone(op["calculation"]["summary"][0]["value"])


class ArchiveTests(unittest.TestCase):
    def test_recorded_stages_are_separate(self):
        from engineer_helper.time_replay import ArchiveModel

        op = {
            "number": "010",
            "estimate_history": [{"proposal": {"steps": {}}}],
            "direct_review": {
                "previous": {"complete": False},
                "answer": {"complete": True},
            },
            "parameter_review": [
                {"targets": {"step.1.1": {}}, "reply": {"values": {}}}
            ],
        }
        model = ArchiveModel({"operations": [op]})
        task = {"operations": {"010": {}}, "stage": "direct_work"}
        self.assertFalse(model(task)["010"]["complete"])
        self.assertTrue(model({**task, "repair": True})["010"]["complete"])
        request = {
            "stage": "fill_missing_parameters",
            "number": "010",
            "targets": {"step.1.1": {}},
        }
        self.assertEqual(model(request), {"values": {}})
        self.assertEqual(model(request), {})
        self.assertEqual(model.missing, ["fill_missing_parameters/010"])
        self.assertEqual(op["parameter_review"][0]["reply"], {"values": {}})


class ChainTests(unittest.TestCase):
    def test_partial_hold_blocks_total_but_keeps_independent_step(self):
        from engineer_helper.route_totals import summarize
        from test_time_coverage import sample_route

        draft = sample_route()
        draft["parameter_version"] = 2
        op = draft["operations"][0]
        steps = op["calculation"]["fields"]["setups"][0]["transitions"]
        work = []
        for step, ref in zip(steps, ["a", "b"], strict=True):
            step["drawing_ref"] = ref
            work.append({"drawing_ref": ref, "surface_id": step["surface_id"]})
        op.update(
            work=[work],
            hold="Спорный зажим",
            hold_scope={"reason": "Спорный зажим", "surfaces": ["S01"]},
        )
        standard = summarize(draft)
        graph = op["calculation"]["parameters"]
        self.assertEqual(graph["step.1.1.main"]["status"], "incomplete")
        self.assertNotEqual(graph["step.1.2.main"]["status"], "incomplete")
        self.assertIsNone(standard["rows"][0]["piece"])
        self.assertEqual(standard["rows"][0]["setup"], 15)


class BudgetTests(unittest.TestCase):
    def test_confirmed_geometry_first(self):
        from engineer_helper.missing_parameters import (
            FillBudget,
            fill_missing_parameters,
        )

        early = GeometryTests().operation()
        ready = GeometryTests().operation()
        ready["number"] = "020"
        step = ready["calculation"]["fields"]["setups"][0]["transitions"][0]
        step.update(length=5, issues=[], approach=None)
        evidence = {
            "a": {"label": "⌀5"},
            "b": {"label": "10", "box": [0, 0, 10, 5]},
        }
        calls = []

        def ask(task):
            calls.append(task["number"])
            return {}

        fill_missing_parameters(
            ask, [early, ready], {}, evidence, budget=FillBudget(max_calls=1)
        )
        self.assertEqual(calls, ["020"])
        self.assertIn("бюджет", early["parameter_stop"])


class StockEntryTests(unittest.TestCase):
    def test_center_hole_does_not_inherit_bar(self):
        from engineer_helper.route_estimates import (
            mark_stock_entries,
            requests_for,
        )

        item = {
            "label": "Центральное отверстие",
            "surface_id": "A",
            "drawing_ref": "a",
        }
        operation = {"kind": "turning", "work": [[item]]}
        steps = list(requests_for(operation, {"A": {"a": "⌀6,3"}}))
        request = {"kind": "turning", "steps": steps}
        mark_stock_entries([request], {"form": "round", "diameter": 109})
        self.assertNotIn("stock_entries", request)
        self.assertEqual(steps[0]["method"], "drilling")


class ScopeTests(unittest.TestCase):
    def test_setup_navigates_to_step_and_root(self):
        from engineer_helper.time_diagnostics import diagnose

        op = GeometryTests().operation()
        report = diagnose(
            op,
            {
                "evidence": {
                    "a": {"label": "⌀5"},
                    "b": {"label": "10", "box": [0, 0, 10, 5]},
                }
            },
        )
        step = report["setups"][0]["steps"][0]
        self.assertEqual(step["drawing_ref"], "a")
        self.assertIn("step.1.1.length", step["parameters"])
        self.assertEqual(report["causes"]["step.1.1.length"]["review"], "Qwen")


class FailureTests(unittest.TestCase):
    def test_missing_response_is_not_a_rejected_setup(self):
        from engineer_helper.route_estimates import collect_actions

        def fail(task):
            raise RuntimeError("unavailable")

        ops = [{"number": "010"}, {"number": "020"}]
        collect_actions(fail, ops, {}, {"010": {}})
        self.assertIn("Не получен ответ", ops[0]["action_issues"][0])
        self.assertNotIn("action_issues", ops[1])

    def test_unknown_cost_is_not_zero(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from engineer_helper.time_diagnostics import transport_report

        with TemporaryDirectory() as folder:
            root = Path(folder)
            calls = [
                {"http": 200, "usage": {"cost_rub": 0.1}},
                {"seconds": 151},
            ]
            task = {"stage": "actions", "operations": {"010": {}, "020": {}}}
            payload = {"messages": [{"content": json.dumps(task)}]}
            (root / "calls.json").write_text(
                json.dumps(calls), encoding="utf8"
            )
            (root / "call-02.request.json").write_text(
                json.dumps(payload), encoding="utf8"
            )
            report = transport_report(root)
            self.assertEqual(report["unpriced"], 1)
            self.assertEqual(report["known_rub"], 0.1)
            self.assertEqual(report["failures"][0]["numbers"], ["010", "020"])


class InvalidJsonTests(unittest.TestCase):
    def test_bad_json_only_stops_its_own_group_with_fresh_usage(self):
        import json

        from engineer_helper.missing_parameters import fill_missing_parameters

        evidence = {
            "a": {"label": "⌀5"},
            "b": {"label": "10", "box": [0, 0, 10, 5]},
        }
        first = GeometryTests().operation()
        second = GeometryTests().operation()
        second["number"] = "020"
        costs = []

        def ask(task):
            costs.append({"cost_rub": 0.1, "total_tokens": 500})
            return json.loads("{")

        budget = fill_missing_parameters(
            ask,
            [first, second],
            {},
            evidence,
            usage=lambda: costs[-1] if costs else None,
        )
        self.assertEqual(budget.calls, 2)
        self.assertAlmostEqual(budget.rubles, 0.2)
        self.assertIn("JSON", first["parameter_review"][0]["stop"])
        old = costs[-1]
        budget = fill_missing_parameters(
            ask, [first, second], {}, evidence, usage=lambda: old
        )
        self.assertTrue(budget.unknown)
        self.assertEqual(budget.calls, 1)


class PayloadTests(unittest.TestCase):
    def test_only_unique_final_object_for_current_task(self):
        import json

        from engineer_helper.process_draft import time_payload

        task = {"stage": "actions", "operations": {"070": {}}}
        payload = '{"070":{"finish":{"seconds":20}}}'
        self.assertEqual(
            time_payload(task, "Пояснение. " + payload), json.loads(payload)
        )
        for text in (
            "Два " + payload + payload,
            "Пример " + payload + " текст",
            "Ошибка " + payload[:-1],
            'Ответ {"030":{}}',
            '{"070":' + payload,
        ):
            with self.assertRaises(json.JSONDecodeError):
                time_payload(task, text)
        with self.assertRaises(json.JSONDecodeError):
            time_payload({"stage": "plan"}, "Пояснение. " + payload)


class TimeoutTests(unittest.TestCase):
    def test_isolate_timeout_and_retry_only_one_ready_operation(self):
        from unittest.mock import patch

        from engineer_helper.route_estimates import request_actions
        from requests.exceptions import ReadTimeout

        ops = [
            {"number": number, "calculation": {"summary": [{"value": value}]}}
            for number, value in (
                ("005", None),
                ("010", 1),
                ("015", 2),
                ("020", None),
            )
        ]
        calls = []

        def ask(task):
            calls.append(list(task["operations"]))
            raise ReadTimeout()

        with patch(
            "engineer_helper.route_estimates.action_inputs",
            return_value={"actions": {"finish": {}}},
        ):
            request_actions(ask, ops, {})
        self.assertEqual(calls, [["010", "015"], ["005", "020"], ["010"]])
        self.assertEqual(ops[1]["action_failures"], ["ReadTimeout"] * 2)

    def test_configured_read_deadline(self):
        from unittest.mock import Mock, patch

        from engineer_helper.qwen import QwenClient

        with patch.dict(
            "os.environ", {"QWEN_API_KEY": "test", "QWEN_READ_TIMEOUT": "215"}
        ):
            client = QwenClient()
            client.session = Mock()
            client.post({})
            self.assertEqual(
                client.session.post.call_args.kwargs["timeout"], (15, 215)
            )


class RecoveryTests(unittest.TestCase):
    def test_require_same_plan_and_missing_time(self):
        from engineer_helper.time_recovery import eligible

        op = {"number": "010", "setups": [{"name": "A"}]}
        piece = {"name": "Тшт", "value": 4, "status": "estimate"}
        prior = {**op, "calculation": {"summary": [piece]}}
        self.assertTrue(eligible(op, prior))
        self.assertFalse(eligible(prior, prior))
        for key in ("approval", "hold", "engineer_inputs", "stale"):
            protected = {**op, key: True}
            self.assertFalse(eligible(protected, prior))
            self.assertFalse(eligible(op, {**prior, key: True}))
        self.assertFalse(eligible({**op, "setups": []}, prior))
        self.assertFalse(eligible({**op, "work": ["other"]}, prior))

    def test_keep_source_and_partial_values(self):
        from engineer_helper.time_recovery import eligible

        main = {"name": "То", "value": 1, "status": "calculated"}
        op = {"setups": [], "calculation": {"summary": [main]}}
        summary = [{"name": "Тшт", "value": 3}]
        old = {"setups": [], "calculation": {"summary": summary}}
        self.assertFalse(eligible(op, old))
        summary.append({**main, "value": 2})
        self.assertFalse(eligible(op, old))

    def test_refuse_different_or_stale_route(self):
        from engineer_helper.time_recovery import recover

        draft = {
            "status": "draft",
            "source": {"sha256": "a"},
            "operations": [],
        }
        for change in (
            {"source": {"sha256": "b"}},
            {"stock": {"size": 1}},
            {"variant": "other"},
            {"decisions_pending": True},
        ):
            with self.assertRaises(ValueError):
                recover(draft, {**draft, **change})
