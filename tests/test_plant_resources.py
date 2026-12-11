import json
import unittest
from unittest.mock import Mock

from engineer_helper.plant_catalog import Catalog
from engineer_helper.plant_resources import find_sources, lookup_resources
from engineer_helper.thread_labels import thread_callout


class PlantResourcesTest(unittest.TestCase):
    def test_unknown_tolerance_is_flagged_and_unknown_pitch_stays_excluded(
        self,
    ):
        catalog = Catalog(
            inventory=(
                {"name": "МЕТЧИК M8, шт", "quantity": 3, "source": {"row": 5}},
                {
                    "name": "МЕТЧИК M8 5Н, шт",
                    "quantity": 8,
                    "source": {"row": 6},
                },
            )
        )
        for raw, expected in (("M8-6Н", 1), ("M8×1,25-6Н", 0)):
            with self.subTest(raw=raw):
                result, _ = find_sources(
                    None,
                    catalog,
                    [("search_warehouse", "метчик", thread_callout(raw))],
                )
                self.assertEqual(len(result), expected)
                if result:
                    self.assertEqual(result[0]["source"]["row"], 5)
                    self.assertEqual(result[0]["match"], "unknown_tolerance")

        result, _ = find_sources(
            None,
            catalog,
            [
                ("search_warehouse", "метчик", thread_callout("M8")),
                ("search_warehouse", "метчик", thread_callout("M8-6Н")),
            ],
        )
        self.assertEqual([item["source"]["row"] for item in result], [5, 6])
        self.assertEqual(result[0]["match"], "unknown_tolerance")

    def test_model_queries_both_sources_and_citations_must_exist(self):
        documents = Mock()
        documents.search.return_value = [
            {"text": "Токарный станок A8", "document": "a.pdf", "page": 3}
        ]
        catalog = Catalog(
            inventory=(
                {
                    "name": "МЕТЧИК M8x1,25, шт",
                    "quantity": 0,
                    "source": {"row": 5},
                },
                {
                    "name": "МЕТЧИК M8x1,00, шт",
                    "quantity": 7,
                    "source": {"row": 6},
                },
            )
        )
        client = Mock(model="qwen")
        answers = [
            {
                "searches": [
                    {"tool": "search_equipment", "query": "токарн"},
                    {
                        "tool": "search_warehouse",
                        "query": "метчик",
                        "thread": "М8х1,25",
                    },
                    {"tool": "open_file", "query": "Техническое задание.docx"},
                ]
            },
            {
                "items": [
                    {"text": "Кандидат A8", "sources": ["S1"]},
                    {"text": "Ошибочно заявлено 999 шт.", "sources": ["S2"]},
                    {"text": "Неизвестный станок", "sources": ["S999"]},
                ],
                "stock_ids": ["S1", "S2", "S999"],
                "checks": ["Уточнить оснастку"],
            },
        ]
        client.complete.side_effect = [
            {"content": json.dumps(answer)} for answer in answers
        ]
        result = lookup_resources(
            documents,
            catalog,
            "Станок и инструмент?",
            "Вал",
            True,
            client=client,
        )
        documents.search.assert_called_once_with("токарн", limit=4)
        self.assertEqual(len(result["queries"]), 2)
        self.assertEqual(result["sources"][1]["source"]["row"], 5)
        self.assertEqual(result["sources"][1]["quantity"], 0)
        self.assertEqual(result["advice"]["items"], [{"sources": ["S1"]}])
        self.assertEqual(result["advice"]["stock_ids"], ["S2"])

    def test_local_search_remains_available_when_model_plan_fails(self):
        documents = Mock()
        documents.search.return_value = [
            {"text": "Токарный станок A8", "document": "a.pdf", "page": 3}
        ]
        client = Mock(model="qwen")
        client.complete.side_effect = RuntimeError("network")
        result = lookup_resources(
            documents, Catalog(), "токарн", "", True, client=client
        )
        self.assertIsNotNone(result["error"])
        self.assertIsNone(result["advice"])
        self.assertEqual(result["sources"][0]["page"], 3)
