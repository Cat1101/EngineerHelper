import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from engineer_helper.plant_catalog import Catalog
from engineer_helper.process_draft import (
    build_process_draft,
    model_json,
    normalize_plan,
    require_nitrided_layer_review,
    source_selections,
    validate_variant_plan,
)
from engineer_helper.qwen import TruncatedResponse


class ProcessDraftTest(unittest.TestCase):
    def test_only_truncation_retries_with_same_sheet_and_more_room(self):
        client = Mock()
        client.complete.side_effect = [
            TruncatedResponse(),
            {"content": '{"surfaces":[]}'},
        ]
        result = model_json(
            client,
            {"stage": "observe"},
            images=[{"type": "image"}],
            max_tokens=11000,
        )
        self.assertEqual(result, {"surfaces": []})
        first, retry = client.complete.call_args_list
        self.assertEqual(first.args[0][1], retry.args[0][1])
        self.assertGreater(
            retry.kwargs["max_tokens"], first.kwargs["max_tokens"]
        )
        self.assertNotIn("## Этап plan", retry.args[0][0]["content"])
        client.reset_mock()
        client.complete.side_effect = RuntimeError("API")
        with self.assertRaises(RuntimeError):
            model_json(client, {"stage": "observe"}, max_tokens=11000)
        self.assertEqual(client.complete.call_count, 1)

    def test_rejects_transferred_deviations_and_unsupported_hole_purpose(self):
        actions = [
            "Проверить ⌀23,5H6 (+0,013).",
            "Проверить ⌀6,3 (+0,013).",
            "Довести ⌀23,5H6(+0,013/-0,002).",
            "Сверлить центральное отверстие ⌀38,6.",
            "Сверлить ⌀6,3 под резьбу M5.",
            "Нарезать наружную резьбу M48×1,5-6g на ступени ⌀45h8.",
        ]
        operations = [
            {"number": str(i), "action": text, "checks": [], "searches": []}
            for i, text in enumerate(actions)
        ]
        validate_variant_plan(
            operations,
            [],
            None,
            {},
            "⌀23,5Н6(+0,013)\n⌀6,3\n⌀38,6\nM5-6Н\nM48х1,5-6g\n⌀45h8",
        )
        self.assertNotIn("hold", operations[0])
        for item in operations[1:]:
            self.assertIn("hold", item)

    def test_confirmed_hole_role_controls_drill_selection(self):
        evidence = {"pdf1": {"status": "extracted", "label": "⌀12"}}
        for confirmed in (False, True):
            operation = {
                "kind": "drilling",
                "number": "005",
                "action": "Сверлить отверстие ⌀12.",
                "checks": [],
                "searches": [("search_warehouse", "сверло 12", None)],
            }
            if confirmed:
                evidence["pdf1"].update(
                    source="engineer", kind="hole_diameter"
                )
            validate_variant_plan([operation], [], None, evidence)
            self.assertEqual("hold" not in operation, confirmed)
            self.assertEqual(bool(operation["searches"]), confirmed)

    def test_grouped_hole_must_match_action_count_reference_and_status(self):
        for count, ref, status, ok in [
            (4, "a", "extracted", True),
            (3, "a", "extracted", False),
            (4, "b", "extracted", False),
            (4, "a", "needs_review", False),
        ]:
            evidence = {"a": {"status": status, "label": "4 отв. ⌀14"}}
            operation = {
                "number": "005",
                "kind": "drilling",
                "action": f"Сверление {count} отверстий ⌀14 с фаской.",
                "drawing_refs": [ref],
                "checks": [],
                "searches": [],
            }
            validate_variant_plan([operation], [], None, evidence)
            self.assertEqual("hold" not in operation, ok)

    def test_numeric_claims_on_an_unprofiled_page(self):
        actions = [
            "Шлицы 40×h8×2×9g.",
            "Шлицы 4,0×h8×2×9g.",
            "Нарезать М18×2,5.",
            "Расточить до Ø92.",
            "Длина 92 мм.",
        ]
        operations = [
            {"number": str(i), "action": text, "checks": [], "searches": []}
            for i, text in enumerate(actions)
        ]
        validate_variant_plan(
            operations, [], None, {}, "40xh8x2x9g\nM18х1,5-6Н\n⌀9,2"
        )
        self.assertNotIn("hold", operations[0])
        for item in operations[1:]:
            self.assertIn("hold", item)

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

    def test_adds_final_inspection_when_proposed_route_omits_it(self):
        self.plan["operations"][-1]["kind"] = "turning"
        operations, _ = normalize_plan(self.plan, self.evidence)
        self.assertEqual(len(operations), 3)
        self.assertEqual(operations[-1]["kind"], "inspection")
        self.assertEqual(operations[-1]["number"], "015")

    def test_derives_tap_search_even_when_model_omits_the_tool_call(self):
        self.plan["operations"][0]["searches"] = []
        self.plan["operations"][0]["drawing_refs"] = ["sheet1"]
        self.plan["operations"][0]["action"] = "Обработать резьбу М18."
        operations, _ = normalize_plan(self.plan, self.evidence)
        [request] = [
            query
            for query in operations[0]["searches"]
            if query[0] == "search_warehouse"
        ]
        self.assertEqual(request[2]["pitch_mm"], 1.5)
        self.assertIn("pdf8", operations[0]["drawing_refs"])

    def test_flags_cutting_after_nitriding_and_searches_for_its_equipment(
        self,
    ):
        operations = [
            {"kind": "grinding", "action": "Предварительно шлифовать."},
            {
                "kind": "heat_treatment",
                "action": "Азотировать поверхность h≥0,35 мм; HV≥850.",
                "searches": [],
            },
            {"kind": "fitting", "action": "Довести поверхность."},
        ]
        self.assertEqual(
            require_nitrided_layer_review(
                operations, "Азотировать h\uf03e0,35 мм; HV\uf03e850"
            ),
            [],
        )
        self.assertNotIn("hold", operations[0])
        self.assertIn("остаточной глубины", operations[2]["hold"])
        self.assertEqual(operations[1]["searches"][0][1], "ионн азотир")
        self.assertIn("h>0,35 мм; HV>850", operations[1]["action"])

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

    def test_single_run_links_decisions_audit_and_catalog_sources(self):
        documents = Mock()
        documents.search.return_value = [
            {"text": "Участок А · станок", "document": "a.pdf", "page": 3},
            {"text": "Участок Б · станок", "document": "a.pdf", "page": 4},
        ]
        decision = {"issue": "Группа", "note": "Сверять отдельно"}
        self.plan["operations"][0]["surface_ids"] = ["S01"]
        replies = [
            {
                "observations": [{"text": "Размер", "drawing_refs": ["pdf8"]}],
                "surfaces": [
                    {
                        "name": "Резьба",
                        "dimension_refs": ["pdf8"],
                        "requirement_refs": ["sheet1"],
                        "nitriding_refs": ["sheet1", "unknown"],
                    }
                ],
            },
            self.plan,
            {
                "findings": [
                    {
                        "kind": "conflict",
                        "title": "Сверить шаг",
                        "impact": "Уточнить выбор метчика",
                        "surface_ids": ["S01"],
                        "operation_numbers": ["005"],
                        "drawing_refs": ["pdf8", "pdf9"],
                    }
                ]
            },
            {
                "selections": {
                    "005": {
                        "machines": ["005/S1"],
                        "alternatives": ["005/S2"],
                        "shop": "Участок А",
                    }
                }
            },
        ]
        client = Mock(model="qwen")
        replies.extend([{}, {"estimates": {}}, {"estimates": {}}])
        client.complete.side_effect = [
            {"content": json.dumps(answer)} for answer in replies
        ]
        with patch(
            "engineer_helper.process_draft.sheet_inputs",
            return_value=(
                self.evidence,
                {"stage": "plan", "sheet_text": ""},
                [],
            ),
        ):
            result = build_process_draft(
                Path("drawing.png"),
                {},
                1,
                documents,
                Catalog(),
                client=client,
                changes={"decisions": [decision], "variant": ""},
            )
        tasks = [
            json.loads(call.args[0][1]["content"])
            for call in client.complete.call_args_list
        ]
        self.assertEqual(
            [task["stage"] for task in tasks],
            [
                "observe",
                "plan",
                "audit",
                "select",
                "direct_work",
                "estimate",
                "estimate",
            ],
        )
        for task in tasks[:3]:
            self.assertEqual(task["engineer_decisions"], [decision])
        self.assertEqual(result["audit_status"], "reviewed")
        self.assertEqual(result["surfaces"][0]["nitriding_refs"], ["sheet1"])
        self.assertIn("азотирование", result["findings"][0]["title"])
        self.assertIn("pdf9", result["evidence"])
        assessment = result["operations"][0]["feasibility"]
        self.assertEqual(assessment["shop"], "Участок А")
        self.assertEqual(assessment["alternatives"], ["005/S2"])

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
            RuntimeError("audit unavailable"),
            RuntimeError("direct work unavailable"),
            RuntimeError("network"),
            RuntimeError("network"),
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
        self.assertEqual(result["audit_status"], "unavailable")
        self.assertEqual(result["operations"][0]["sources"][0]["id"], "005/S1")
        self.assertEqual(result["operations"][0]["machines"], [])
