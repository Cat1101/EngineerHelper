import unittest

from engineer_helper.process_audit import (
    drawing_findings,
    group_conflicts,
    resource_assessment,
    review_decisions,
    route_gaps,
)
from engineer_helper.surfaces import link_operations, surface_map


class ProcessAuditTest(unittest.TestCase):
    def setUp(self):
        self.evidence = {
            "a": {"status": "extracted", "label": "7 сфер ⌀23,5H6"},
            "b": {"status": "extracted", "label": "Проверить 8 сфер"},
            "c": {"status": "extracted", "label": "M18х1,5-6Н"},
            "d": {"status": "extracted", "label": "⌀99"},
        }
        self.surfaces = surface_map(
            {
                "surfaces": [
                    {
                        "name": "Сферы",
                        "dimension_refs": ["a"],
                        "requirement_refs": ["b"],
                    }
                ]
            },
            self.evidence,
            None,
        )
        self.operations = [
            {"number": "005", "kind": "milling"},
            {"number": "010", "kind": "inspection"},
        ]

    def test_supplements_missed_thread_without_guessing_plain_diameter(self):
        spheres, thread = self.surfaces
        self.assertEqual(thread["dimension_refs"], ["c"])
        self.assertEqual(thread["source"], "callout")
        self.assertEqual(thread["tolerance_refs"], ["c"])
        self.assertEqual(spheres["requirement_refs"], ["b"])

    def test_generic_inspection_and_held_transition_do_not_close_gaps(self):
        plan = {"operations": [{"surface_ids": ["S01"]}, {}]}
        link_operations(self.surfaces, self.operations, plan)
        issues = route_gaps(self.surfaces, self.operations)
        self.assertEqual(len(issues), 2)
        self.assertIn("контроль", issues[0]["title"])
        self.assertNotIn("обработка", issues[0]["title"])
        self.assertIn("обработка", issues[1]["title"])
        plan["operations"][1]["surface_ids"] = ["S01"]
        link_operations(self.surfaces, self.operations, plan)
        self.assertEqual(len(route_gaps(self.surfaces, self.operations)), 1)
        self.operations[0]["hold"] = "Сверить"
        self.assertEqual(len(route_gaps(self.surfaces, self.operations)), 2)

    def test_nitriding_of_another_surface_cannot_cover_this_one(self):
        surface = self.surfaces[0]
        surface["nitriding_refs"] = ["b"]
        surface["operation_numbers"] = ["005", "010"]
        operations = [
            *self.operations,
            {"number": "015", "kind": "heat_treatment"},
        ]
        [issue] = route_gaps([surface], operations, nitriding_numbers={"015"})
        self.assertIn("азотирование", issue["title"])
        self.assertIn("b", issue["drawing_refs"])
        surface["operation_numbers"].append("015")
        self.assertTrue(route_gaps([surface], operations))
        self.assertFalse(
            route_gaps([surface], operations, nitriding_numbers={"015"})
        )

    def test_conflict_retains_both_sources_and_only_current_operations(self):
        conflict = {
            "kind": "conflict",
            "title": "7 или 8 сфер",
            "impact": "Сверить обработку",
            "surface_ids": ["S01", "S98"],
            "drawing_refs": ["a", "missing", "b"],
            "operation_numbers": ["005", "070"],
        }

        def audit():
            return drawing_findings(
                {"findings": [conflict]},
                self.evidence,
                self.surfaces,
                self.operations,
                None,
            )

        rows, partial = audit()
        self.assertFalse(partial)
        self.assertEqual(rows[0]["drawing_refs"], ["a", "b"])
        self.assertEqual(rows[0]["operation_numbers"], ["005"])
        self.assertEqual(rows[0]["surface_ids"], ["S01"])
        conflict["drawing_refs"] = ["a", "missing"]
        self.assertTrue(audit()[1])

    def test_group_discrepancy_keeps_single_callout_and_wrapped_note(self):
        labels = [
            "4 сферы Ø17,2H7",
            "Сфера Ø17,2H7",
            "Азотировать 5 сфер",
            "⌀17.2Н7 до обработки.",
            "Проверить 6 сфер ⌀17,2h7",
        ]
        evidence = {
            f"text{i}": {
                "label": label,
                "section": "annotation",
                "status": "extracted",
                "box": [0, i * 10, 100, i * 10 + 10],
            }
            for i, label in enumerate(labels)
        }
        surface = {
            "id": "S02",
            "dimension_refs": ["text0"],
            "operation_numbers": ["015"],
        }
        [issue] = group_conflicts(evidence, [surface])
        self.assertIn("отдельная", issue["title"])
        self.assertEqual(
            issue["drawing_refs"], ["text0", "text1", "text2", "text3"]
        )
        self.assertEqual(issue["operation_numbers"], ["015"])
        evidence["text2"]["label"] = "Азотировать 4 сферы"
        self.assertFalse(list(group_conflicts(evidence, [surface])))

    def test_distinct_hole_groups_are_not_a_total(self):
        evidence = {
            "a": {"status": "extracted", "label": "3 отв. ⌀12"},
            "b": {"status": "extracted", "label": "2 отв. ⌀12"},
        }
        self.assertFalse(list(group_conflicts(evidence, [])))

    def test_decisions_are_scoped_to_variant(self):
        decision = {"issue": "Количество", "note": "Считать отдельной группой"}
        changes = {"variant": "foreign", "decisions": [decision]}
        with self.assertRaises(ValueError):
            review_decisions(changes, None)
        changes["variant"] = ""
        self.assertEqual(review_decisions(changes, None), [decision])

    def test_equipment_alternatives_and_missing_sources(self):
        operation = {
            "kind": "milling",
            "machines": ["005/S1"],
            "tools": [],
            "sources": [{"id": "005/S1"}, {"id": "005/S2"}],
        }
        proposal = {
            "shop": "Фрезерный участок",
            "tooling": "Сверить оправку",
            "limits": "Проверить ход стола",
            "alternatives": ["005/S1", "005/S2", "010/S3"],
            "purchase": True,
            "cooperation": True,
        }
        result = resource_assessment(
            operation, proposal, equipment=True, inventory=True
        )
        self.assertEqual(result["alternatives"], ["005/S2"])
        self.assertEqual(result["limits"], proposal["limits"])
        self.assertIn("закупку", " ".join(result["actions"]))
        self.assertIn("кооперации", " ".join(result["actions"]))
        operation.update(machines=[], sources=[])
        result = resource_assessment(
            operation, proposal, equipment=False, inventory=False
        )
        self.assertEqual(result["status"], "needs_review")
        self.assertNotIn("закупку", " ".join(result["actions"]))
        self.assertNotIn("кооперации", " ".join(result["actions"]))
        self.assertNotEqual(result["shop"], proposal["shop"])
