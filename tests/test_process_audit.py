import unittest

from engineer_helper.process_audit import (
    drawing_findings,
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

    def test_decisions_are_scoped_to_variant(self):
        decision = {"issue": "Количество", "note": "Считать отдельной группой"}
        changes = {"variant": "foreign", "decisions": [decision]}
        with self.assertRaises(ValueError):
            review_decisions(changes, None)
        changes["variant"] = ""
        self.assertEqual(review_decisions(changes, None), [decision])
