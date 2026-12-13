import unittest
from copy import deepcopy

from engineer_helper.process_draft import normalize_plan, stage_instructions
from engineer_helper.surfaces import link_operations
from engineer_helper.turning_scope import (
    contact_sizes,
    moved_callouts_match,
    review_turning_plan,
)


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {
            "a": {"label": "⌀70"},
            "b": {"label": "⌀50"},
            "c": {"label": "120"},
            "d": {"label": "2•45°"},
            "e": {"label": "3•45°"},
        }
        self.surfaces = [
            {"id": "S01", "dimension_refs": ["a"]},
            {"id": "S02", "dimension_refs": ["b"]},
        ]
        self.plan = {
            "operations": [
                {
                    "kind": "turning",
                    "action": "Черновое точение ступеней. Торцевание. Фаски 2×45° и 3×45°.",
                    "surface_ids": ["S01", "S02"],
                    "drawing_refs": list(self.evidence),
                },
                {"kind": "inspection", "action": "Контроль"},
            ]
        }
        self.answer = {
            "independent": True,
            "reason": "Смена баз между установами",
            "setups": [
                {
                    "name": "База справа",
                    "surface_ids": ["S01"],
                    "clamped_ids": ["S02"],
                },
                {
                    "name": "База слева",
                    "surface_ids": ["S02"],
                    "clamped_ids": ["S01"],
                },
            ],
            "work": {
                "2": {
                    "position": "before",
                    "setup": "За пруток",
                    "drawing_refs": ["c"],
                },
                "3": {
                    "position": "after",
                    "setup": "В центрах",
                    "drawing_refs": ["d", "e"],
                },
            },
        }

    def run_review(self, proposal, maximum=18):
        def ask(task):
            if task["stage"] == "grip_review":
                return {"operations": {"1": None}}
            self.assertEqual(task["stage"], "turning_scope")
            self.assertEqual(
                set(task["operations"]["1"]["drawing"]), {"c", "d", "e"}
            )
            return {"operations": {"1": proposal}}

        return review_turning_plan(
            ask, self.plan, self.surfaces, self.evidence, None, maximum
        )

    def test_one_review_of_stock_and_work(self):
        self.plan["stock"] = {
            "form": "round",
            "material": "Сталь 45",
            "diameter": 72,
            "length": 130,
            "drawing_refs": ["a", "c"],
        }
        operation = self.plan["operations"][0]
        operation["turning_phase"] = "rough"
        operation["action"] = (
            "Точение наружных ступеней с припуском 1 мм на сторону. "
            "Торцевание. Фаски 2×45° и 3×45°."
        )
        sources = {"round": {"min_mm": 20, "limits_mm": [[90, 150]]}}
        for diameter, accepted in [(72, False), (95, False), (76, True)]:
            calls = []
            revision = {}

            def ask(task, calls=calls, diameter=diameter):
                calls.append(task)
                return {
                    "stock": {
                        "diameter": diameter,
                        "tolerance": "Проверить при приёмке",
                        "reason": "Дополнительный съём при черновом точении",
                    },
                    "operations": {"1": self.answer},
                }

            result = review_turning_plan(
                ask,
                self.plan,
                deepcopy(self.surfaces),
                self.evidence,
                None,
                18,
                sources=sources,
                revision=revision,
            )
            self.assertEqual(len(calls), 1)
            self.assertEqual(revision["stock"]["accepted"], accepted)
            self.assertEqual(
                result["stock"]["diameter"], diameter if accepted else 72
            )
            self.assertEqual(revision["before"], self.plan["operations"])
            self.assertEqual(len(revision["after"]), 4)
            self.assertEqual(self.plan["stock"]["diameter"], 72)

    def test_grip_mismatch_does_not_trigger_second_revision(self):
        self.answer["setups"][0]["name"] = "Зажим за Ø70"
        calls = []

        def ask(task):
            calls.append(task)
            return {"operations": {"1": self.answer}}

        result = review_turning_plan(
            ask,
            self.plan,
            self.surfaces,
            self.evidence,
            None,
            18,
            revision={},
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["operations"], self.plan["operations"])

    def test_preserve_work_and_bind_each_callout_before_numbering(self):
        result = self.run_review(self.answer)
        rows = result["operations"]
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1]["action"], "Черновое точение ступеней.")
        self.assertEqual(rows[0]["action"], "Торцевание.")
        self.assertEqual(rows[2]["action"], "Фаски 2×45° и 3×45°.")
        self.assertEqual(
            rows[1]["scope_review"]["original"],
            self.plan["operations"][0]["action"],
        )
        self.assertEqual(rows[1]["drawing_refs"], ["a", "b"])
        self.assertTrue(rows[0]["scope_hold"])
        self.assertTrue(rows[2]["scope_hold"])
        operations, _ = normalize_plan(result, self.evidence)
        link_operations(self.surfaces, operations, result)
        self.assertEqual(operations[2]["surface_ids"], ["S04", "S05"])
        self.assertEqual(self.surfaces[2]["operation_numbers"], ["005"])
        self.assertEqual(self.surfaces[4]["operation_numbers"], ["015"])
        self.assertEqual(operations[3]["kind"], "inspection")
        self.assertEqual(len(self.plan["operations"]), 2)

    def test_never_drop_clauses_or_create_incomplete_assignments(self):
        for problem in (
            "unassigned",
            "duplicate",
            "missing",
            "unknown",
            "omitted_angle",
            "wrong_angle",
        ):
            proposal = deepcopy(self.answer)
            groups = proposal["setups"]
            work = proposal["work"]
            if problem == "unassigned":
                groups.pop()
            elif problem == "duplicate":
                groups[1]["surface_ids"].append("S01")
            elif problem == "missing":
                del work["3"]
            elif problem == "unknown":
                work["2"]["drawing_refs"] = ["not-offered"]
            elif problem == "omitted_angle":
                work["3"]["drawing_refs"] = ["d"]
            elif problem == "wrong_angle":
                work["2"]["drawing_refs"] = ["d"]
            with self.subTest(problem=problem):
                self.assertEqual(self.run_review(proposal), self.plan)
                self.assertEqual(len(self.surfaces), 2)
        self.assertEqual(self.run_review(self.answer, maximum=3), self.plan)
        self.assertEqual(len(self.surfaces), 2)

    def test_partial_original_setup_and_rejected_assignment_are_reported(self):
        original = self.plan["operations"][0]
        original["setups"] = [{"name": "Патрон", "surface_ids": ["S01"]}]
        proposal = deepcopy(self.answer)
        proposal["setups"] = [
            {"name": "Патрон", "surface_ids": ["S01"], "clamped_ids": ["S01"]}
        ]

        def ask(task):
            request = task["operations"]["1"]
            self.assertNotIn("setups", request)
            self.assertIn(
                "Не назначена обработка S02", request["initial_issues"]
            )
            return {"operations": {"1": proposal}}

        audit = {}
        result = review_turning_plan(
            ask, self.plan, self.surfaces, self.evidence, None, 18, audit=audit
        )
        self.assertEqual(self.plan, result)
        self.assertIn(
            "одновременно зажим и обработка S01", str(audit[0]["rejected"])
        )
        self.assertIn("Не назначена обработка S02", audit[0]["rejected"])

    def test_only_the_conflicting_grips_are_retried(self):
        extra = {"id": "S03", "dimension_refs": ["other"]}
        self.surfaces.append(extra)
        self.evidence["other"] = {"label": "⌀42"}
        self.plan["operations"][0]["surface_ids"].append("S03")
        original = deepcopy(self.answer)
        original["setups"][0]["name"] = "Закрепление за ступень ⌀42"
        original["setups"][1]["surface_ids"].append("S03")
        calls = []

        def ask(task):
            calls.append(task["stage"])
            if task["stage"] == "turning_scope":
                return {"operations": {"1": original}}
            self.assertIn("Ø42", str(task["operations"]["1"]["issues"]))
            return {"operations": {"1": [["S03"], ["S01"]]}}

        outcome = review_turning_plan(
            ask, self.plan, self.surfaces, self.evidence, None, 18
        )
        self.assertEqual(calls, ["turning_scope", "grip_review"])
        op = outcome["operations"][1]
        self.assertEqual(op["setups"][0]["clamped_ids"], ["S03"])
        self.assertEqual(op["setups"][0]["surface_ids"], ["S01"])
        history = op["scope_review"]["grip_review"]
        self.assertEqual(history["previous"][0]["clamped_ids"], ["S02"])

    def test_contact_zone_is_bound_once_without_supplying_a_grip_size(self):
        response = deepcopy(self.answer)
        for group in response["setups"]:
            group.pop("name")
            group["fixture"] = "soft_jaws"
        result = self.run_review(response)
        first = result["operations"][1]["setups"][0]
        self.assertIn("S02 (⌀50 по чертежу)", first["name"])
        self.assertEqual(first["fixture"], "soft_jaws")
        for change in (
            {"fixture": "unknown"},
            {"fixture": []},
            {"clamped_ids": ["S01"]},
            {"clamped_ids": ["S02", "S01"]},
            {"name": "Патрон за Ø70"},
        ):
            invalid = deepcopy(response)
            invalid["setups"][0].update(change)
            self.assertEqual(self.run_review(invalid), self.plan)

    def test_flip_strategy_requires_two_distinct_grips_and_no_other_cuts(self):
        response = deepcopy(self.answer)
        response["strategy"] = "defer_grip"
        response["setups"] = [
            {"fixture": "chuck", "grip": "S02"},
            {"fixture": "soft_jaws", "grip": "S01"},
        ]
        op = self.run_review(response)["operations"][1]
        self.assertEqual(op["scope_review"]["strategy"], "defer_grip")
        self.assertEqual(op["setups"][0]["surface_ids"], ["S01"])
        self.assertEqual(op["setups"][1]["surface_ids"], ["S02"])
        op["calculation"] = {
            "fields": {
                "setups": [
                    {
                        "transitions": [
                            {"surface_id": "S01", "before": 80, "after": 71}
                        ]
                    },
                    {
                        "transitions": [
                            {"surface_id": "S02", "before": 80, "after": 51}
                        ]
                    },
                ]
            }
        }
        contacts = contact_sizes(op)
        self.assertEqual(contacts[0]["diameters_mm"], {"S02": 80})
        self.assertEqual(contacts[1]["diameters_mm"], {"S01": 71})
        op["calculation"]["fields"]["setups"].reverse()
        self.assertEqual(contact_sizes(op), [])
        for key in ("S02", "S03", None, {}, 1):
            invalid = deepcopy(response)
            invalid["setups"][1]["grip"] = key
            self.assertEqual(self.run_review(invalid), self.plan)
        response["setups"][0]["surface_ids"] = ["S02"]
        self.assertEqual(self.run_review(response), self.plan)

    def test_jaws_must_leave_the_cutting_surface_free(self):
        for grip in (["S01"], ["S01", "S02"], ["unknown"], []):
            proposal = deepcopy(self.answer)
            proposal["setups"][0]["clamped_ids"] = grip
            self.assertEqual(self.run_review(proposal), self.plan)
        proposal = deepcopy(self.answer)
        proposal["setups"][0]["name"] = "Закрепление за фланец ⌀70"
        self.assertEqual(self.run_review(proposal), self.plan)
        proposal["setups"][0]["name"] = "Закрепление за фланец ⌀50"
        proposal["reason"] = "Фланец не обрабатывается"
        self.assertEqual(self.run_review(proposal), self.plan)

    def test_mixed_common_pass_needs_explicit_replacement(self):
        raw = self.plan["operations"][0]
        raw.update(common_pass=True, common_basis="От торца до бурта")
        self.assertEqual(self.run_review(self.answer), self.plan)
        proposal = dict(self.answer, replace_common_pass=True)
        result = self.run_review(proposal)
        main = result["operations"][1]
        self.assertFalse(main["common_pass"])
        self.assertNotIn("common_basis", main)
        history = main["scope_review"]["replaced_common_pass"]
        self.assertEqual(history["minimum_after_mm"], 70)
        self.assertEqual(history["basis"], raw["common_basis"])
        self.assertTrue(raw["common_pass"])

    def test_separate_replacement_reason_requires_consistent_flags(self):
        self.plan["operations"][0]["common_pass"] = True
        proposal = dict(self.answer, common_pass_replaced=True)
        self.assertEqual(self.run_review(proposal), self.plan)
        proposal["common_pass_reason"] = "Нужны разные диаметры после съёма"
        for flag in (False, 1, None, "true"):
            conflicting = dict(proposal, replace_common_pass=flag)
            self.assertEqual(self.run_review(conflicting), self.plan)
        result = self.run_review(proposal)
        review = result["operations"][1]["scope_review"]
        self.assertEqual(
            review["replaced_common_pass"]["reason"],
            proposal["common_pass_reason"],
        )

    def test_review_warnings_survive_rejected_proposal(self):
        def consult(task):
            return {
                "operations": {"1": None},
                "checks": [
                    {"issue": "Канавка", "detail": "Проверить глубину"},
                    {"issue": 5},
                    "Проверить закрепление",
                ],
            }

        result = review_turning_plan(
            consult, self.plan, self.surfaces, self.evidence, None, 18
        )
        self.assertEqual(
            result["scope_warnings"],
            ["Канавка · Проверить глубину", "Проверить закрепление"],
        )
        self.assertEqual(result["operations"], self.plan["operations"])

    def test_radius_and_groove_keep_their_own_drawing_refs(self):
        raw = self.plan["operations"][0]
        raw["action"] = "Точение ступеней. Радиусы R1 и R2. Канавка Ø45,8."
        self.evidence["c"]["label"] = "R1"
        self.evidence["d"]["label"] = "R2"
        self.evidence["e"]["label"] = "Ø45,8"
        self.assertEqual(self.run_review(self.answer), self.plan)
        self.answer["work"]["2"]["drawing_refs"] = ["c", "d"]
        self.answer["work"]["3"]["drawing_refs"] = ["e"]
        result = self.run_review(self.answer)
        self.assertEqual(
            result["operations"][1]["action"], "Точение ступеней."
        )

    def test_identical_dimensions_cannot_replace_an_explicit_reference(self):
        labels = {"pdf1": "R1,5", "pdf2": "R1,5"}
        action = "Радиусы R1.5 (pdf1, pdf2)."
        self.assertFalse(moved_callouts_match(action, ["pdf1"], labels))
        self.assertTrue(moved_callouts_match(action, list(labels), labels))

    def test_tool_radius_is_not_a_separate_cut(self):
        self.plan["operations"][0]["action"] = (
            "Точение ступеней. Радиус пластины R0,8."
        )
        self.assertEqual(self.run_review(self.answer), self.plan)

    def test_unmixed_common_pass_is_not_split_and_stages_are_isolated(self):
        self.plan["operations"][0]["common_pass"] = True
        self.plan["operations"][0]["action"] = (
            "Общий черновой проход по ступеням."
        )
        result = review_turning_plan(
            lambda task: self.fail(),
            self.plan,
            self.surfaces,
            self.evidence,
            None,
            18,
        )
        self.assertEqual(result, self.plan)
        self.assertNotIn("## Этап turning_scope", stage_instructions("plan"))
        self.assertNotIn(
            "## Этап estimate", stage_instructions("turning_scope")
        )
        self.assertNotIn(
            "## Этап diameter_review", stage_instructions("estimate")
        )
