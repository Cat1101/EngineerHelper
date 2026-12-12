import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from engineer_helper.knowledge_cli import benchmark
from engineer_helper.knowledge_import import import_document
from engineer_helper.knowledge_store import KnowledgeStore
from engineer_helper.knowledge_tables import (
    choose_cell,
    condition_matches,
    lookup_table,
)
from engineer_helper.source_regions import open_source_region

try:
    from openpyxl import Workbook
except ImportError:
    Workbook = None


class ConditionTests(unittest.TestCase):
    def test_strict_designations_and_boundaries(self):
        for left, right in [("⌀ 10,0", "Ø10"), ("М18х1,5", "M18×1.5")]:
            self.assertTrue(condition_matches(left, right))
        for left, right in [
            ("H7", "h7"),
            ("1К625", "1К625Д"),
            ("М18х1,5", "М18х2"),
        ]:
            self.assertFalse(condition_matches(left, right))
        self.assertFalse(condition_matches({"gt": 5}, 5))
        self.assertTrue(condition_matches({"lte": 5}, 5))


@unittest.skipUnless(Workbook, "Требуется openpyxl")
class CellTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = KnowledgeStore(Path(directory.name) / "sources.db")
        self.conditions = {
            "mass": {"value": 3, "unit": "кг"},
            "machine": "1К625",
            "fixture": "chuck",
        }

    def publish(self, value, name="example"):
        book = Workbook()
        sheet = book.active
        sheet.title = "Карта"
        sheet.append(["Масса", "Установка", "Снятие"])
        sheet.append(["свыше 1 до 3", value, None])
        sheet.append(["Не применять с центром"])
        data = BytesIO()
        book.save(data)
        meta = {
            "document_id": name,
            "title": "Учебная карта",
            "format": "xlsx",
            "kind": "standard",
            "rights": "Тест",
            "access": "general",
            "edition": "1",
        }
        spec = {
            "table": "3",
            "source": "Карта!2",
            "unit": "мин/шт.",
            "reason": "Установка",
            "notes": ["Карта!3"],
            "conditions": {
                "mass": {"gt": 1, "lte": 3, "unit": "кг"},
                "machine": "1К625",
            },
            "exceptions": [{"fixture": "centre"}],
        }
        options = {
            "headers": {"Карта": [1]},
            "tables": [
                {**spec, "column": 2, "parameter": "handling"},
                {**spec, "column": 3, "parameter": "removal"},
            ],
        }
        key = import_document(
            self.store, meta, data.getvalue(), options=options
        )
        self.store.activate(key, "Сверка")

    def lookup(self, conditions=None, parameter="handling"):
        return lookup_table(
            self.store,
            parameter,
            "мин/шт.",
            conditions if conditions is not None else self.conditions,
        )

    def choose(self, key, offered):
        return choose_cell(
            self.store,
            "handling",
            "setup.1",
            "мин/шт.",
            {"evidence_id": key, "value": 15},
            offered,
            self.conditions,
        )

    def test_reindex_and_reread(self):
        self.publish("0,58")
        old = self.lookup()["matches"][0]
        key = old["id"]
        self.assertEqual(self.choose(key, [key])["value"], 0.58)
        self.assertEqual(old["region"], "B2")
        view = open_source_region(self.store, key)
        self.assertEqual(view["rows"][0]["values"][1], "0,58")
        self.assertIn(1, [row["row"] for row in view["rows"]])
        self.assertIn(3, [row["row"] for row in view["rows"]])
        with self.assertRaises(ValueError):
            open_source_region(self.store, key, offered=[])
        self.assertEqual(old["notes"], ["Не применять с центром"])
        self.assertFalse(self.lookup(parameter="removal")["matches"])
        self.publish("0,72")
        new = self.lookup()["matches"][0]
        self.assertNotEqual(new["id"], key)
        self.assertEqual(self.choose(new["id"], [new["id"]])["value"], 0.72)
        self.assertEqual(self.store.fragment(key)["value"], 0.58)
        with self.assertRaises(ValueError):
            self.choose(key, [key])
        with self.assertRaises(ValueError):
            self.choose(new["id"], [key])

    def test_control_questions_include_empty_cell_and_unknown_mass(self):
        self.publish("0,58")
        base = {
            "question": "Установка В патроне",
            "unit": "мин/шт.",
            "conditions": self.conditions,
            "parameter": "handling",
        }
        cases = [
            {
                "request": base,
                "expected": {
                    "row": 2,
                    "column": 2,
                    "unit": "мин/шт.",
                    "value": 0.58,
                },
            },
            {"request": {**base, "parameter": "removal"}, "expected": None},
            {"request": {**base, "conditions": {}}, "expected": None},
        ]
        result = benchmark(self.store, cases, None)
        metrics = result["tables"]["metrics"]
        self.assertEqual(metrics["cell"], {"correct": 1, "total": 1})
        self.assertEqual(metrics["refusal"], {"correct": 2, "total": 2})
        with self.store.connect() as db:
            requests = db.execute("SELECT request FROM queries").fetchall()
            self.assertEqual(len(requests), 9)
            self.assertTrue(
                all("expected" not in row["request"] for row in requests)
            )

    def test_missing_and_conflicting_conditions(self):
        self.publish("0,58")
        self.assertEqual(
            self.lookup({})["unknown"][0]["missing"],
            ["fixture", "machine", "mass"],
        )
        for mass in [{"value": 1, "unit": "кг"}, {"value": 3, "unit": "г"}]:
            self.assertTrue(
                self.lookup({**self.conditions, "mass": mass})["rejected"]
            )
        self.assertTrue(
            self.lookup({**self.conditions, "fixture": "centre"})["rejected"]
        )
        self.publish("1,2", "second")
        self.assertTrue(self.lookup()["conflict"])
        self.assertFalse(self.lookup()["matches"])
