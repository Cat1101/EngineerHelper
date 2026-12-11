import json
import unittest
from unittest.mock import Mock

from engineer_helper.plant_catalog import Catalog
from engineer_helper.plant_resources import lookup_resources


class PlantResourcesTest(unittest.TestCase):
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
                    {"text": "Неизвестный станок", "sources": ["S999"]},
                ],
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
        self.assertEqual(result["advice"]["items"], answers[1]["items"][:1])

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
