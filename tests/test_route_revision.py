import unittest
from copy import deepcopy

from engineer_helper.route_revision import editable_operation, revise_route


def operation(number, kind):
    return {
        "number": number,
        "title": kind,
        "kind": kind,
        "action": "Проверить",
        "surface_ids": ["S01"],
        "sources": [{"kind": "pdf", "id": number + "/S1"}],
        "machines": [number + "/S1"],
        "tools": [],
        "calculation": {"piece": 1},
    }


class RevisionTest(unittest.TestCase):
    def test_machine_change_preserves_geometry_and_rechecks_limits(self):
        from engineer_helper.machining_time import calculate_operation
        from engineer_helper.norm_sources import EDITION

        op = self.draft["operations"][0]
        op["setups"] = deepcopy(self.edits[0]["setups"])
        op["sources"].append({"kind": "pdf", "id": "005/S2", "text": "16К20"})
        step = {
            "method": "turning",
            "before": 54,
            "after": 50,
            "speed": 100,
            "surface_id": "S01",
            "count": 1,
            "length": 45,
            "feed": 0.2,
            "passes": 1,
            "diameter": 54,
            "mode_reference": "Карта",
        }
        fields = {"batch_size": 5, "setups": [{"transitions": [step]}]}
        op["calculation"] = calculate_operation(fields)
        self.edits[0]["machines"] = ["005/S2"]
        draft = revise_route(
            self.request, book={"sha256": EDITION, "document": "Справочник"}
        )
        changed = draft["operations"][0]["calculation"]
        updated = changed["fields"]["setups"][0]["transitions"][0]
        self.assertEqual(updated["rpm_limit"], 1600)
        self.assertEqual(updated["before"], 54)
        self.assertNotIn("speed", updated)
        self.assertIsNone(changed["summary"][1]["value"])
        self.assertIn("withdrawn_approval", draft["history"][0])

    def setUp(self):
        operations = [
            operation("005", "turning"),
            operation("010", "milling"),
            operation("015", "inspection"),
        ]
        self.draft = {
            "operations": operations,
            "surfaces": [
                {
                    "id": "S01",
                    "dimension_refs": ["pdf1"],
                    "requirement_refs": [],
                }
            ],
            "blank": "Прокат",
            "approval": {"author": "Технолог"},
        }
        self.edits = [editable_operation(op) for op in operations]
        self.request = {
            "draft": self.draft,
            "author": "Мастер",
            "note": "Смена станка",
            "blank": "Прокат",
            "operations": self.edits,
        }

    def test_inventory_assignment_checks_source_and_balance(self):
        source = {"file_id": "current", "sheet": "Склад", "row": 9}
        item = {"source": source, "name": "Резец", "quantity": 2, "unit": "шт"}
        self.edits[0].update(inventory_source=source, tools=["inventory"])
        for inventory in ([], [{**item, "quantity": 0}]):
            with self.assertRaises(ValueError):
                revise_route(self.request, inventory=inventory)
        draft = revise_route(self.request, inventory=[item])
        first = draft["operations"][0]
        self.assertEqual(first["tools"], [first["sources"][-1]["id"]])
        self.assertEqual(first["sources"][-1]["source"], source)
        self.assertEqual(item["quantity"], 2)

    def test_order_links_and_history(self):
        self.edits.reverse()
        draft = revise_route(self.request)
        self.assertEqual(draft["operations"][0]["kind"], "inspection")
        self.assertEqual(draft["operations"][0]["machines"], ["005/S1"])
        self.assertTrue(draft["sequence_check"])
        self.assertEqual(draft["history"][0]["author"], "Мастер")
        self.assertNotIn("approval", draft)
        self.assertTrue(
            all("calculation" not in op for op in draft["operations"])
        )
        self.assertIn("calculation", self.draft["operations"][0])

    def test_selective_reset_and_surface_links(self):
        self.edits[1]["setups"].append(
            {"name": "Второй", "transitions": ["Снять фаску"]}
        )
        self.edits[1]["surface_ids"] = []
        revised = revise_route(self.request)
        first, second, last = revised["operations"]
        self.assertIn("calculation", first)
        self.assertNotIn("calculation", second)
        self.assertNotIn("calculation", last)
        self.assertIn("Снять фаску", second["action"])
        self.assertEqual(
            revised["surfaces"][0]["operation_numbers"], ["005", "015"]
        )

    def test_blank_change_and_manual_resources(self):
        self.request["blank"] = "Поковка"
        self.edits[2]["machine_note"] = "Участок контроля"
        draft = revise_route(self.request)
        self.assertTrue(draft["operations"][0]["needs_review"])
        self.assertEqual(
            draft["operations"][2]["machine_note"], "Участок контроля"
        )

    def test_rejects_mixed_sources_and_empty_setups(self):
        for field, value in (
            ("tools", ["005/S1"]),
            ("machines", ["010/S1"]),
            ("setups", []),
        ):
            with self.subTest(field=field):
                self.edits[0] = editable_operation(self.draft["operations"][0])
                self.edits[0][field] = value
                with self.assertRaises(ValueError):
                    revise_route(self.request)

    def test_delete_control_and_insert_new_operation(self):
        self.edits.pop()
        self.edits.append(
            {
                "original": None,
                "title": "Сборка",
                "kind": "other",
                "surface_ids": [],
                "setups": [{"name": "Проверка", "transitions": ["Собрать"]}],
            }
        )
        result = revise_route(self.request)
        self.assertIn("контроль", result["findings"][0]["title"])
        self.assertEqual(result["operations"][-1]["number"], "015")
