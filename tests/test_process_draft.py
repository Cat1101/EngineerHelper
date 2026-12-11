import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from engineer_helper.plant_catalog import Catalog
from engineer_helper.process_draft import (
    build_process_draft,
    normalize_plan,
    source_selections,
)


class ProcessDraftTest(unittest.TestCase):
    def setUp(self):
        self.evidence = {
            "pdf8": {"label": "M18×1,5-6Н", "status": "extracted"},
            "pdf9": {"label": "M18×2-6Н", "status": "needs_review"},
            "sheet1": {"label": "Верхняя часть", "status": "zone"},
        }
        self.plan = {
            "operations": [
                {
                    "kind": "threading",
                    "action": "Обработать внутреннюю резьбу.",
                    "drawing_refs": ["pdf8", "unknown"],
                    "searches": [
                        {
                            "tool": "search_warehouse",
                            "query": "метчик",
                            "thread_ref": "pdf8",
                        },
                        {
                            "tool": "search_warehouse",
                            "query": "метчик",
                            "thread_ref": "pdf9",
                        },
                        {"tool": "open_file", "query": "ТЗ"},
                    ],
                },
                {"kind": "inspection", "action": "Проконтролировать деталь."},
            ]
        }

    def test_keeps_order_and_only_readable_thread_evidence(self):
        operations, _ = normalize_plan(self.plan, self.evidence)
        first, final = operations
        self.assertEqual([first["number"], final["number"]], ["005", "010"])
        self.assertEqual(first["drawing_refs"], ["pdf8"])
        searches = [
            query
            for query in first["searches"]
            if query[0] == "search_warehouse"
        ]
        self.assertEqual(len(searches), 1)
        self.assertEqual(searches[0][2]["pitch_mm"], 1.5)
        self.assertEqual(searches[0][2]["tolerance"], "6H")
        self.assertTrue(final["checks"])

    def test_cannot_return_a_route_without_final_inspection(self):
        self.plan["operations"][-1]["kind"] = "turning"
        with self.assertRaisesRegex(ValueError, "окончательный контроль"):
            normalize_plan(self.plan, self.evidence)

    def test_rejects_source_from_a_different_operation_or_type(self):
        operations = [
            {
                "number": "005",
                "sources": [
                    {"id": "005/S1", "kind": "pdf"},
                    {"id": "005/S2", "kind": "xlsx"},
                ],
            }
        ]
        source_selections(
            {
                "selections": {
                    "005": {
                        "machines": ["010/S1", "005/S2", "005/S1"],
                        "tools": ["005/S1", "005/S2"],
                    }
                }
            },
            operations,
        )
        self.assertEqual(operations[0]["machines"], ["005/S1"])
        self.assertEqual(operations[0]["tools"], ["005/S2"])

    def test_keeps_generated_operations_and_local_sources_if_selection_fails(
        self,
    ):
        documents = Mock()
        documents.search.return_value = [
            {"text": "Сверлильный станок A8", "document": "a.pdf", "page": 3}
        ]
        client = Mock(model="qwen")
        visual = {
            "observations": [
                {"text": "Внутренняя резьба", "drawing_refs": ["sheet1"]}
            ]
        }
        client.complete.side_effect = [
            {"content": json.dumps(visual)},
            {"content": json.dumps(self.plan)},
            RuntimeError("network"),
        ]
        with patch(
            "engineer_helper.process_draft.sheet_inputs",
            return_value=(
                self.evidence,
                {"stage": "plan", "sheet_text": ""},
                [{"type": "image_url"}],
            ),
        ):
            result = build_process_draft(
                Path("drawing.png"), {}, 1, documents, Catalog(), client=client
            )
        self.assertEqual(result["status"], "draft")
        self.assertTrue(result["warning"])
        self.assertEqual(result["operations"][0]["sources"][0]["id"], "005/S1")
        self.assertEqual(result["operations"][0]["machines"], [])
