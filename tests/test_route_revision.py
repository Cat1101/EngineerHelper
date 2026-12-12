import unittest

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
