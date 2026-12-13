import unittest
from copy import deepcopy

from engineer_helper.diameter_review import check_turning_scope
from engineer_helper.route_estimates import review_route, route_requests
from engineer_helper.time_coverage import inspect_operation


class DiameterReviewTests(unittest.TestCase):
    def setUp(self):
        operations = []
        for number, before, after in (("005", 75, 58), ("010", 75, 55)):
            step = {
                "cut": "continuous",
                "before": before,
                "after": after,
                "mode_reference": "Предложение",
                "length_refs": ["length"],
                "length_basis": "От торца",
                "approach": 2,
                "overrun": 1,
                "passes": 1,
            }
            operations.append(
                {
                    "kind": "turning",
                    "number": number,
                    "surface_ids": ["S01"],
                    "setups": [{"name": "Установ", "transitions": ["Точить"]}],
                    "work": [[{"surface_id": "S01", "drawing_ref": "a"}]],
                    "proposal": {"steps": {"1.1": step}},
                    "calculation": {
                        "fields": {"setups": [{"transitions": [step]}]}
                    },
                    "sources": [],
                    "hold": "Уточнить базу",
                }
            )
        self.stock = {"form": "round", "diameter": 75, "length": 150}
        surfaces = [{"id": "S01", "dimension_refs": ["a"]}]
        evidence = {
            "a": {"label": "⌀55h8(-0,04)"},
            "length": {"label": "35", "box": [10, 10, 20, 20]},
        }
        self.operations, self.requests = route_requests(
            operations, surfaces, evidence, self.stock
        )
        self.answer = {
            "005/1/1": {
                "before": 75,
                "after": 58,
                "mode_reference": "От проката",
            },
            "010/1/1": {
                "before": 58,
                "after": 54.99,
                "mode_reference": "Отделка в поле допуска",
            },
        }

    def review(self, ask):
        review_route(ask, self.operations, self.requests, self.stock, None)

    def test_mixed_work_remains_open_after_a_valid_diameter_review(self):
        op = self.operations["010"]
        op["action"] = "Точить от торца до уступа"
        check_turning_scope(op)
        self.assertNotIn("unpriced_work", op)
        op["action"] = "Точить ступень. Торцевание. Фаски 1×45°."
        self.review(lambda task: {"chains": {"S01/a": self.answer}})
        self.assertEqual(op["unpriced_work"], ["торцевание", "фаски"])
        reasons = inspect_operation(op, {}, set(), {}, {})
        self.assertIn("торцевание, фаски", str(reasons))

    def test_rebuild_failure_does_not_apply_the_first_cut(self):
        from unittest.mock import patch

        original = deepcopy(self.operations)
        with patch(
            "engineer_helper.route_estimates.proposed_inputs",
            side_effect=ValueError,
        ):
            self.review(lambda task: {"chains": {"S01/a": self.answer}})
        for number, op in self.operations.items():
            self.assertEqual(op["proposal"], original[number]["proposal"])
            self.assertFalse(op["diameter_review"]["S01/a"]["accepted"])

    def test_only_a_complete_rechecked_chain_is_applied(self):
        def ask(task):
            self.assertEqual(task["stage"], "diameter_review")
            self.assertEqual(list(task["chains"]), ["S01/a"])
            return {"chains": {"S01/a": self.answer}}

        self.review(ask)
        operation = self.operations["010"]
        self.assertTrue(operation["diameter_review"]["S01/a"]["accepted"])
        self.assertEqual(
            operation["original_proposal"]["steps"]["1.1"]["before"], 75
        )
        step = operation["calculation"]["fields"]["setups"][0]["transitions"][
            0
        ]
        self.assertEqual(step["before"], 58)
        self.assertEqual(step["after"], 54.99)
        self.assertEqual(step["drawing_ref"], "a")
        self.assertEqual(operation["hold"], "Уточнить базу")
        self.review(lambda task: self.fail("Цепочка уже согласована"))

    def test_invalid_or_partial_answer_changes_no_steps(self):
        original = deepcopy(self.operations)
        cases = []
        for key, value in (
            ("after", 55.1),
            ("before", 50),
            ("before", 59),
            ("mode_reference", ""),
        ):
            answer = deepcopy(self.answer)
            answer["010/1/1"][key] = value
            cases.append(answer)
        cases.append({"005/1/1": self.answer["005/1/1"]})
        cases.append({**self.answer, "015/1/1": {}})
        for answer in cases:
            with self.subTest(answer=answer):
                self.review(
                    lambda task, result=answer: {"chains": {"S01/a": result}}
                )
                for number, op in self.operations.items():
                    self.assertFalse(
                        op["diameter_review"]["S01/a"]["accepted"]
                    )
                    self.assertEqual(
                        op["proposal"], original[number]["proposal"]
                    )
                    self.assertEqual(
                        op["calculation"], original[number]["calculation"]
                    )

    def test_unavailable_model_keeps_original_diameters(self):
        def unavailable(task):
            raise RuntimeError("API")

        self.review(unavailable)
        self.assertEqual(
            self.operations["010"]["proposal"]["steps"]["1.1"]["before"], 75
        )
        self.assertFalse(
            self.operations["010"]["diameter_review"]["S01/a"]["accepted"]
        )

    def test_no_review_for_different_callouts_or_common_pass(self):
        def unexpected(task):
            self.fail("Нельзя менять общий проход одной зоны")

        step = self.requests[0]["steps"][0]
        step["zones"] = [{"surface_id": "S01", "drawing_ref": "a"}]
        self.review(unexpected)
        step["zones"] = []
        step["drawing_ref"] = "b"
        step["labels"]["b"] = "⌀55"
        self.review(unexpected)
