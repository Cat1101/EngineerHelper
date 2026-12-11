import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from engineer_helper.plant_catalog import Catalog
from engineer_helper.plant_documents import PlantDocuments, table_passages
from engineer_helper.thread_labels import thread_callout


class PlantDocumentsTest(unittest.TestCase):
    def test_exact_model_and_russian_prefix_search_keep_page_and_source(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            source = root / "Оборудование.pdf"
            source.write_bytes(b"mock PDF")
            with patch(
                "engineer_helper.plant_documents.pdf_passages",
                return_value=[
                    (2, "Токарный станок A80"),
                    (3, "Токарный станок A8"),
                    (5, "Сверлильный станок B9"),
                ],
            ):
                index = PlantDocuments(
                    root / "index.sqlite3", [source, source]
                )
            hits = index.search('токарн "A8"')
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["page"], 3)
            self.assertEqual(hits[0]["document"], source.name)
            self.assertEqual(index.page_count, 3)
            self.assertEqual(index.document(hits[0]["source_id"]), b"mock PDF")
            self.assertEqual(index.search('"*'), [])
            self.assertIsNone(index.document("../unlisted.pdf"))
            source.write_bytes(b"new revision")
            self.assertIsNone(index.document(hits[0]["source_id"]))

    def test_equipment_table_keeps_model_and_attributes_on_same_row(self):
        table = Mock()
        table.extract.return_value = [
            ["№", "Наименование", "Модель", "Количество"],
            ["Группа станков для габарита 400 мм", None, None, None],
            ["1", "Вертикальный фрезерный", "EX80", "1"],
            [None, None, "EX81", "2"],
            ["2", "Горизонтальный фрезерный", "EX90", "3"],
        ]
        _, first, continuation, last = table_passages(table)
        self.assertIn("Модель: EX80", first)
        self.assertIn("Раздел таблицы:", continuation)
        self.assertIn("Группа моделей: Вертикальный фрезерный", continuation)
        self.assertNotIn("EX80", continuation)
        self.assertNotIn("Вертикальный", last)

    def test_inventory_matches_numeric_tokens_and_verified_thread_fields(self):
        items = tuple(
            {"name": name, "quantity": quantity, "source": {"row": row}}
            for row, name, quantity in (
                (1, "СВЕРЛО 9,2, шт", 4),
                (2, "СВЕРЛО 92, шт", 4),
                (3, "СВЕРЛО 9, шт", 4),
                (4, "МЕТЧИК M8x1,25 6Н, шт", 0),
                (5, "МЕТЧИК M8x1,0 6Н, шт", 5),
                (6, "МЕТЧИК M8, шт", 5),
            )
        )
        catalog = Catalog(inventory=items)
        self.assertEqual(catalog.find_inventory("сверло 9.2"), [items[0]])
        self.assertEqual(catalog.find_inventory("сверло 9.20"), [items[0]])
        self.assertEqual(catalog.find_inventory("сверло 9"), [items[2]])
        thread = thread_callout("М8×1,25-6Н")
        exact = catalog.find_inventory("метчик", thread=thread)
        self.assertEqual([item["source"]["row"] for item in exact], [4])
