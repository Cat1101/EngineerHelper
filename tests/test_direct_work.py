import unittest

from engineer_helper.direct_work import (
    action_task,
    check_inspection,
    estimate_direct,
)
from engineer_helper.machining_time import calculate_operation
from engineer_helper.route_estimates import request_actions
from engineer_helper.route_totals import summarize


def action(title, ref, count):
    return {
        "action": title,
        "refs": [ref],
        "zones": count,
        "repeats": 1,
        "count": count,
        "minutes": 0.25,
        "unit": "мин",
        "reason": "Контроль микрометром",
        "alternative": "Калибр",
        "verify": "Проверить хронометражем",
    }


class WorkTests(unittest.TestCase):
    def setUp(self):
        self.op = {
            "number": "300",
            "kind": "inspection",
            "action": "Контроль",
            "drawing_refs": ["a", "b"],
            "setups": [{"name": "Контроль", "transitions": ["Контроль"]}],
        }
        self.evidence = {"a": {"label": "4 отв. Ø8"}, "b": {"label": "Ø12"}}
        self.actions = [
            action("Проверить отверстия", "a", 4),
            action("Измерить ступень", "b", 1),
        ]

    def check_route(self):
        def ask(task):
            self.assertEqual(task["stage"], "direct_work")
            return {
                "300": {
                    "conditions": "Проверка детали",
                    "complete": True,
                    "actions": self.actions,
                }
            }

        estimate_direct(ask, {"300": self.op}, {}, self.evidence, [])
        summarize(
            {
                "operations": [self.op],
                "parameter_version": 2,
                "evidence": self.evidence,
            }
        )
        return self.op["calculation"]["parameters"]

    def test_one_repair_of_missing_conditions(self):
        def ask(task):
            proposal = {"actions": self.actions, "complete": True}
            if task.get("repair"):
                self.assertIn("issues", task["operations"]["300"])
                proposal["conditions"] = "Пооперационный контроль"
                return proposal
            return {"operations": {"300": proposal}}

        estimate_direct(ask, {"300": self.op}, {}, self.evidence, [])
        self.assertTrue(self.op["direct_review"]["accepted"])
        self.assertEqual(self.op["direct_issues"], [])
        self.assertEqual(len(self.op["setups"][0]["transitions"]), 2)

    def test_only_broken_actions_need_to_be_returned(self):
        def ask(task):
            if task.get("repair"):
                self.assertEqual(task["operations"]["300"]["locked"], [2])
                return {
                    "300": {"corrections": [self.actions[0]], "complete": True}
                }
            return {
                "300": {
                    "conditions": "Контроль",
                    "complete": True,
                    "actions": [
                        action("Проверить отверстия", "a", 1),
                        self.actions[1],
                    ],
                }
            }

        estimate_direct(ask, {"300": self.op}, {}, self.evidence, [])
        self.assertTrue(self.op["direct_review"]["accepted"])
        self.assertEqual(self.op["calculation"]["summary"][0]["value"], 1.25)

    def test_cutting_a_blank_cannot_bill_the_whole_batch_to_each_part(self):
        self.op["kind"] = "blank"
        self.actions[0].update(zones=1, repeats=10, count=10)
        self.check_route()
        self.assertIn(
            "количество деталей партии", str(self.op["direct_issues"])
        )

    def test_conditional_repair_stays_visible_without_charging_each_part(self):
        self.op["kind"] = "deburring"
        self.op["action"] = "Зачистить отливку"
        self.evidence["b"]["label"] = "7.Дефекты литья исправить заваркой."
        self.actions = [action("Снять заусенцы", "a", 4)]
        graph = self.check_route()
        self.assertEqual(graph["main"]["value"], 1)
        self.assertEqual(self.op["conditional_repairs"], ["b"])
        self.assertEqual(self.op["drawing_refs"], ["a", "b"])
        self.actions.append(action("Ремонт", "b", 1))
        self.check_route()
        self.assertTrue(self.op["direct_issues"])

    def test_explicit_repair_job_is_not_excluded(self):
        self.op.update(kind="deburring", action="Ремонт отливки")
        self.evidence["b"]["label"] = "Дефекты литья исправить заваркой."
        request = action_task(self.op, self.evidence, [])
        self.assertEqual(request["required"], ["a", "b"])
        self.assertFalse(request["conditional_repairs"])

    def test_defect_rule_cannot_hide_a_combined_requirement(self):
        self.op.update(kind="deburring", action="Зачистить")
        self.evidence["b"]["label"] = "Литейные дефекты устранить заваркой."
        self.assertEqual(
            action_task(self.op, self.evidence, [])["conditional_repairs"],
            ["b"],
        )
        self.evidence["b"]["label"] += " Удалить облой."
        self.assertIn("b", action_task(self.op, self.evidence, [])["required"])

    def test_check_gauge_kind_measuring_range_and_marking_scope(self):
        for title, refs in (
            ("Проверить калибром-пробкой", ["M48×1,5-6g"]),
            ("Проверить калибром-кольцом", ["М12-6Н"]),
            ("Маркировка отверстий", ["Маркировать отверстия"]),
            ("Контроль микрометром 75–100 мм", ["Ø109"]),
        ):
            with self.assertRaises(ValueError):
                check_inspection(title, "", refs)
        check_inspection("Калибр-кольцо", "", ["M48×1,5-6g"])
        check_inspection("Проверить калибром-пробкой", "", ["М12-6Н"])
        check_inspection("Контроль маркировки", "", ["Маркировать отверстия"])
        check_inspection("Контроль", "Микрометр 100–125 мм", ["Ø109"])

    def test_combined_surface_and_group_and_excluded_gauge(self):
        self.evidence["a"]["label"] = "Обработать поверхность Ø40 h8, 6 сфер"
        self.actions[0].update(zones=6, count=6)
        self.check_route()
        self.assertIn("пропущены зоны", str(self.op["direct_issues"]))
        check_inspection(
            "Калибр-кольцо", "Пробка неприменима.", ["М48×1,5-6g"]
        )
        with self.assertRaises(ValueError):
            check_inspection(
                "Калибр-пробка", "Пробка неприменима.", ["М48×1,5-6g"]
            )

    def test_rejected_gauge_in_explanation_is_not_the_selected_gauge(self):
        check_inspection(
            "Контроль резьбы",
            "Проверять кольцом, а не пробкой. Пробка — для внутренней резьбы.",
            ["М48×1,5-6g"],
        )
        with self.assertRaises(ValueError):
            check_inspection(
                "Контроль", "Проверять пробкой, а не кольцом.", ["М48×1,5-6g"]
            )

    def test_group_and_separate_measurement(self):
        graph = self.check_route()
        self.assertEqual(graph["main"]["value"], 1.25)
        self.assertEqual(graph["main"]["status"], "estimate")
        self.assertEqual(graph["step.1.1.minutes"]["drawing_refs"], ["a"])

    def test_omitted_group_or_aggregate_blocks_completion(self):
        self.actions[0].update(zones=1, count=1)
        graph = self.check_route()
        self.assertEqual(graph["main"]["status"], "incomplete")
        self.assertEqual(graph["step.1.1.main"]["value"], 0.25)
        self.assertIn("пропущены зоны", str(self.op["direct_issues"]))

    def test_duplicate(self):
        self.actions.append(self.actions[1])
        graph = self.check_route()
        self.assertEqual(graph["main"]["status"], "incomplete")
        self.assertEqual(graph["main"]["value"], 1.25)

    def test_percent_does_not_request_duplicate_minutes(self):
        self.check_route()
        fields = self.op["calculation"]["fields"]
        fields.update(service_rest_percent=8, piece_reference="Оценка")
        self.op["direct_issues"] = ["Не проверена работа"]
        self.op["calculation"] = calculate_operation(fields)
        standard = summarize(
            {
                "operations": [self.op],
                "parameter_version": 2,
                "evidence": self.evidence,
            }
        )
        row = standard["rows"][0]
        self.assertIsNone(row["piece"])
        self.assertFalse(
            any("operation.supplements" in issue for issue in row["missing"])
        )

    def test_total_cannot_cover_all_work(self):
        self.actions[0].update(action="Вся операция")
        graph = self.check_route()
        self.assertEqual(graph["main"]["status"], "incomplete")
        self.assertIn("Не учтены выноски", str(self.op["direct_issues"]))

    def test_count_manual_handling_and_batch_actions_once(self):
        self.check_route()
        fields = self.op["calculation"]["fields"]
        fields["service_rest_percent"] = 6

        def ask(task):
            requested = task["operations"]["300"]["actions"]
            self.assertEqual(
                set(requested),
                {"mount", "remove", "prepare", "adjust", "finish"},
            )
            return {
                "300": {
                    name: {
                        "scope": spec["scope"],
                        "count": spec["count"],
                        "seconds": 30,
                        "reason": spec["name"],
                        "alternative": "Тележка",
                        "verify": "Хронометраж",
                    }
                    for name, spec in requested.items()
                }
            }

        request_actions(ask, [self.op], {})
        standard = summarize(
            {
                "operations": [self.op],
                "parameter_version": 2,
                "evidence": self.evidence,
            }
        )
        row = standard["rows"][0]
        self.assertAlmostEqual(row["piece"], (1.25 + 1) * 1.06)
        self.assertEqual(row["setup"], 1.5)
        self.assertAlmostEqual(row["unit"], row["piece"] + 0.15)
        self.assertIsNone(standard["modes"]["sources"]["totals"]["piece"])
