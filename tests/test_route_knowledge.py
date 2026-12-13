import base64
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engineer_helper.handbook_reader import handbook_results
from engineer_helper.knowledge_import import import_document
from engineer_helper.knowledge_store import KnowledgeStore
from engineer_helper.machining_time import calculate_operation
from engineer_helper.missing_parameters import fill_task
from engineer_helper.route_estimates import action_inputs
from engineer_helper.route_knowledge import RouteSearch, SearchLimits
from engineer_helper.route_totals import summarize
from engineer_helper.time_decisions import decide_time, revise_inputs
from PIL import Image, ImageDraw

USAGE = {"cost_rub": 0.1, "total_tokens": 200}
LOOKUP = {
    "tool": "lookup_table",
    "parameter": "auxiliary",
    "query": "Вспомогательное время",
}


class RouteSearchTests(unittest.TestCase):
    def test_limit_counts_all_groups_and_only_actual_outgoing_references(self):
        self.stage()
        search = RouteSearch(self.store, limits=SearchLimits(prefetch=False))
        hits = [{"id": str(number)} for number in range(10)]
        result = {
            "matches": hits[:2],
            "unknown": hits[2:4],
            "rejected": hits[4:],
        }
        with patch(
            "engineer_helper.route_knowledge.search_knowledge",
            return_value=result,
        ):
            search.run(
                lambda *args: ({"calls": [LOOKUP]}, USAGE), self.operation, {}
            )
        log = self.operation["retrieval"]
        self.assertEqual(log["sent"], ["0", "1", "2", "3", "4"])
        self.assertEqual(log["requests"], 2)
        self.assertAlmostEqual(log["cost_rub"], 0.2)

    def test_budget_cutoff_does_not_log_untransmitted_results(self):
        self.stage()
        search = RouteSearch(
            self.store, limits=SearchLimits(rounds=1, prefetch=False)
        )
        search.run(self.consult, self.operation, {})
        log = self.operation["retrieval"]
        self.assertFalse(log["sent"])
        self.assertTrue(log["events"][0][0]["result"]["matches"])
        for limits in (
            {"rounds": 4},
            {"visuals": 3},
            {"rubles": float("nan")},
        ):
            with self.assertRaises(ValueError):
                SearchLimits(**limits)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = KnowledgeStore(Path(directory.name) / "sources.db")
        self.operation = {
            "number": "005",
            "kind": "inspection",
            "setups": [{"transitions": ["Измерить"]}],
            "calculation": calculate_operation(
                {
                    "batch_size": 5,
                    "batch_reference": "Заказ",
                    "scenario": True,
                    "setups": [
                        {
                            "transitions": [
                                {
                                    "method": "inspection",
                                    "minutes": 1,
                                    "count": 1,
                                    "mode_reference": "Замер",
                                }
                            ],
                            "setup_total": 5,
                            "setup_reference": "Журнал",
                        }
                    ],
                    "service": 0.1,
                    "rest": 0.1,
                    "piece_reference": "Замеры",
                }
            ),
        }

    def stage(self, external=True, gross=False, raw="0,25"):
        meta = {
            "document_id": "norm",
            "kind": "plant_card",
            "format": "xlsx",
            "access": "general",
            "external": external,
            "extractor": "1",
            "rights": "Тест",
            "edition": "1",
            "title": "Проверка",
        }
        cell = {
            "key": "row",
            "type": "cell",
            "text": "Вспомогательное время",
            "sheet": "A",
            "row": 1,
            "column": 2,
            "table": "1",
            "region": "B1",
            "parameter": "auxiliary",
            "unit": "мин/шт.",
            "raw": raw,
            "value": float(raw.replace(",", ".")),
            "reason": "Проверено",
            "notes": [],
            "conditions": {"process": "inspection"},
            "includes_additions": gross,
        }
        edition = self.store.stage(meta, raw.encode(), lambda data: [cell])
        self.store.activate(edition, "Автор")
        return self.store.preview(edition)[0]["id"]

    def consult(self, task, images, limit):
        if not task["results"]:
            return {"calls": [LOOKUP]}, USAGE
        matches = task["results"][0]["result"].get("matches", [])
        if not matches:
            return {"calls": []}, USAGE
        return {
            "calls": [
                {
                    "tool": "check_candidate",
                    "parameter": "auxiliary",
                    "evidence_id": matches[0]["id"],
                    "value": 15,
                }
            ]
        }, USAGE

    def handbook(self, external=True):
        stream = BytesIO()
        Image.new("RGB", (240, 100), "white").save(stream, format="PNG")
        meta = {
            "document_id": "book",
            "kind": "handbook",
            "format": "djvu",
            "access": "general",
            "external": external,
            "rights": "Тест",
            "edition": "1",
            "title": "Справочник",
        }
        source = {
            "key": "page",
            "page": 7,
            "text": "Расчёт подачи и скорости при обработке отверстий",
            "region": [0, 0, 240, 100],
            "page_png": base64.b64encode(stream.getvalue()).decode(),
        }
        revision = import_document(
            self.store, meta, b"book", options={"ocr": [source]}
        )
        self.store.activate(revision, "Автор")
        return self.store.preview(revision)[0]["id"]

    def test_free_query_topics_and_scoped_parameters(self):
        key = self.handbook()
        search = RouteSearch(self.store)
        for request in [
            {"query": "обработка отверстий"},
            {"query": "подача", "topics": ["speed", "feed"]},
            {"query": "скорости", "parameter": "step.2.1.speed"},
        ]:
            result = handbook_results(search.store, "drilling", request)
            self.assertEqual(result["matches"][0]["id"], key)
        self.handbook(external=False)
        found = handbook_results(search.store, "drilling", {"query": "подача"})
        self.assertFalse(found["matches"])

    def test_scan_reading_flows_to_estimation_without_assigning_numbers(self):
        key = self.handbook()
        self.operation["action"] = "Контроль"
        self.operation["direct_proposal"] = {"complete": True}
        self.operation["calculation"]["fields"]["conditions"] = "Измерение"

        def consult(task, images, limit):
            if task["rounds_left"]:
                return {
                    "calls": [{"tool": "read_handbook", "query": "подача"}]
                }, USAGE
            self.assertTrue(task["reading_pages"])
            self.assertEqual(len(images), 1)
            self.assertEqual(task["results"][0]["result"]["id"], key)
            valid = {
                "id": key,
                "method": "Проверка подачи",
                "verify": "По паспорту",
                "applicable": True,
            }
            return {
                "calls": [{"tool": "open_source_region", "id": key}],
                "readings": [valid, dict(valid, id="unknown")],
                "visual_checks": [
                    {
                        "id": key,
                        "reading": "Расчёт подачи",
                        "headers_match": True,
                    }
                ],
            }, USAGE

        search = RouteSearch(
            self.store, limits=SearchLimits(rounds=2, prefetch=False)
        )
        search.run(consult, self.operation, {})
        log = self.operation["retrieval"]
        self.assertEqual(list(log["readings"]), [key])
        self.assertEqual(log["visuals"], 1)
        self.assertEqual(log["deferred_views"][0]["id"], key)
        self.assertIn("Строка найдена", log["visual_checks"][0]["message"])
        self.assertNotIn("auxiliary", self.operation["calculation"]["fields"])
        self.assertEqual(
            fill_task(self.operation, {}, {})["readings"][0]["page"], 7
        )
        self.assertEqual(
            action_inputs(self.operation)["readings"][0]["id"], key
        )

    def test_penultimate_search_can_send_scan_without_extra_round(self):
        key = self.handbook()

        def consult(task, images, limit):
            if task["rounds_left"]:
                return {
                    "calls": [
                        {
                            "tool": "search_handbook",
                            "topics": ["feed"],
                            "query": "подача",
                        }
                    ]
                }, USAGE
            self.assertEqual(len(images), 1)
            self.assertEqual(task["results"][-1]["result"]["id"], key)
            return {
                "readings": [
                    {
                        "id": key,
                        "method": "Подача",
                        "applicable": False,
                        "verify": "Не тот метод",
                    }
                ]
            }, USAGE

        search = RouteSearch(self.store, limits=SearchLimits(rounds=2))
        search.run(consult, self.operation, {})
        log = self.operation["retrieval"]
        self.assertIn(key, log["not_applicable"])
        self.assertNotIn("readings", log)
        self.assertEqual(search.requests, 2)

    def test_ocr_disagreement_never_supplies_a_norm(self):
        image = Image.new("RGB", (240, 100), "white")
        pen = ImageDraw.Draw(image)
        pen.text((10, 10), "Time, min", fill="black")
        pen.text((10, 50), "0,75", fill="black")
        stream = BytesIO()
        image.save(stream, format="PNG")
        meta = {
            "document_id": "scan",
            "kind": "plant_card",
            "format": "djvu",
            "access": "general",
            "external": True,
            "rights": "Тест",
            "edition": "1",
            "title": "Скан",
        }
        source = {
            "key": "row",
            "row": 1,
            "page": 1,
            "text": "Вспомогательное время 0,25",
            "region": [0, 40, 120, 80],
            "page_png": base64.b64encode(stream.getvalue()).decode(),
            "cells": [
                {
                    "type": "number",
                    "raw": "0,25",
                    "value": 0.25,
                    "region": [5, 45, 50, 70],
                }
            ],
        }
        header = {
            "key": "head",
            "page": 1,
            "text": "Time, min",
            "region": [0, 0, 120, 40],
        }
        table = {
            "source": "ocr.row",
            "column": 1,
            "table": "1",
            "headers": ["ocr.head"],
            "unit": "мин/шт.",
            "parameter": "auxiliary",
            "reason": "Проверка",
            "conditions": {"process": "inspection"},
        }
        edition = import_document(
            self.store,
            meta,
            b"scan",
            options={"ocr": [source, header], "tables": [table]},
        )
        self.store.activate(edition, "Автор")

        def consult(task, images, limit):
            if not task["results"]:
                return {"calls": [LOOKUP]}, USAGE
            result = task["results"][0]["result"]
            if "rejected" in result:
                key = result["rejected"][0]["id"]
                return {
                    "calls": [{"tool": "open_source_region", "id": key}]
                }, USAGE
            self.assertEqual(result["image_numbers"], [1, 2, 3])
            self.assertEqual(len(images), 3)
            for view in images:
                raw = base64.b64decode(view["image_url"]["url"].split(",")[1])
                with Image.open(BytesIO(raw)) as crop:
                    self.assertLess(crop.width, image.width)
            key = result["id"]
            return {
                "visual_checks": [
                    {"id": key, "reading": "0,75", "headers_match": True}
                ],
                "calls": [
                    {
                        "tool": "check_candidate",
                        "parameter": "auxiliary",
                        "evidence_id": key,
                    }
                ],
            }, USAGE

        RouteSearch(self.store, limits=SearchLimits(prefetch=False)).run(
            consult, self.operation, {}
        )
        log = self.operation["retrieval"]
        self.assertEqual(log["requests"], 3)
        self.assertEqual(log["visuals"], 1)
        self.assertIn("Расхождение", log["visual_checks"][0]["message"])
        self.assertTrue(log["remaining"])
        self.assertIsNone(
            self.operation["calculation"]["fields"].get("auxiliary")
        )

    def test_retrieve_select_and_propagate(self):
        key = self.stage()
        search = RouteSearch(self.store, limits=SearchLimits(prefetch=False))
        search.run(self.consult, self.operation, {})
        self.assertEqual(search.report()["requests"], 2)
        self.assertEqual(search.report()["tokens"], 400)
        self.assertEqual(self.operation["retrieval"]["sent"], [key])
        summary = summarize(
            {"parameter_version": 1, "operations": [self.operation]}
        )
        self.assertAlmostEqual(summary["rows"][0]["piece"], 1.45)
        parameter = self.operation["calculation"]["parameters"][
            "operation.auxiliary"
        ]
        self.assertEqual(parameter["origin"], "document")
        self.assertEqual(parameter["value"], 0.25)
        self.assertEqual(parameter["status"], "estimate")

    def test_one_round_uses_same_checked_cell_with_prefetch(self):
        key = self.stage()
        search = RouteSearch(self.store, limits=SearchLimits(rounds=1))
        search.run(self.consult, self.operation, {})
        log = self.operation["retrieval"]
        self.assertEqual(log["sent"], [key])
        self.assertEqual(log["requests"], 1)
        self.assertEqual(log["cost_rub"], 0.1)
        self.assertEqual(log["remaining"], {})
        self.assertEqual(
            log["initial_tables"][0]["call"]["tool"], "lookup_table"
        )
        selected = log["events"][0][0]["result"]["selected"]
        self.assertEqual(selected, [key])
        fields = self.operation["calculation"]["fields"]
        self.assertEqual(fields["auxiliary"], 0.25)
        self.assertEqual(
            fields["source_inputs"]["auxiliary"]["evidence_ids"], [key]
        )

    def test_prefetch_does_not_assign_a_value_without_model_selection(self):
        self.stage()
        search = RouteSearch(self.store)
        search.run(lambda *args: ({"calls": []}, USAGE), self.operation, {})
        self.assertTrue(self.operation["retrieval"]["sent"])
        self.assertNotIn("auxiliary", self.operation["calculation"]["fields"])

    def test_prefetch_budget_and_edition_checks(self):
        self.stage()
        for limits in (SearchLimits(rounds=0), SearchLimits(rubles=0)):
            search = RouteSearch(self.store, limits=limits)
            search.run(lambda *args: self.fail(), self.operation, {})
            self.assertFalse(self.operation["retrieval"]["sent"])
            self.assertFalse(self.operation["retrieval"].get("initial_tables"))

        def consult(task, images, limit):
            self.stage(raw="0,75")
            return self.consult(task, images, limit)

        search = RouteSearch(self.store)
        search.run(consult, self.operation, {})
        log = self.operation["retrieval"]
        self.assertIn("Изменилась редакция", log["stop"])
        self.assertEqual(log["requests"], 1)
        self.assertNotIn("auxiliary", self.operation["calculation"]["fields"])

    def test_decisions_preserve_assumptions_and_compare_actual_editions(self):
        key = self.stage(external=False)
        draft = {
            "operations": [self.operation],
            "parameter_version": 1,
            "approval": {"author": "A"},
        }
        payload = {
            "draft": draft,
            "number": "005",
            "parameter": "auxiliary",
            "author": "А",
            "reason": "Уточнение карты",
            "action": "candidates",
        }
        found = decide_time(payload, self.store)
        self.assertEqual(found["matches"][0]["id"], key)
        payload.update(action="source", id=key)
        first = decide_time(payload, self.store)
        self.assertIn("approval", draft)
        self.assertNotIn("approval", first)
        payload.update(draft=first)
        updated = self.stage(external=False, raw="0,75")
        changes = decide_time(
            {"action": "changes", "draft": first}, self.store
        )["changes"]
        self.assertEqual(changes[0]["old"]["value"], 0.25)
        self.assertEqual(changes[0]["matches"][0]["value"], 0.75)
        with self.assertRaises(ValueError):
            decide_time(payload, self.store)
        payload.update(id=updated)
        second = decide_time(payload, self.store)
        self.assertFalse(
            decide_time({"action": "changes", "draft": second}, self.store)[
                "changes"
            ]
        )
        event = second["time_history"][-1]
        self.assertEqual(event["version"], 2)
        self.assertAlmostEqual(event["totals"]["piece"]["before"], 1.45)
        self.assertAlmostEqual(
            event["operations"]["005"]["piece"]["after"], 1.95
        )
        self.assertEqual(event["previous"]["005"]["auxiliary"], 0.25)
        payload.update(draft=second, action="accept")
        accepted = decide_time(payload)
        self.assertEqual(accepted["standard"]["rows"][0]["status"], "estimate")
        payload.update(draft=accepted, action="reject")
        rejected = decide_time(payload)
        self.assertIsNone(rejected["standard"]["totals"]["piece"])
        self.assertNotIn("calculation", rejected["operations"][0])
        fields = {
            **accepted["operations"][0]["calculation"]["fields"],
            "batch_size": 9,
        }
        revised = revise_inputs({**payload, "fields": fields})
        self.assertNotIn("time_decision", revised["operations"][0])
        self.assertIn("batch", revised["time_history"][-1]["totals"])
        self.assertNotIn("piece", revised["time_history"][-1]["totals"])

    def test_unavailable_private_source(self):
        self.stage(external=False)
        search = RouteSearch(self.store)
        search.run(self.consult, self.operation, {})
        self.assertEqual(search.requests, 0)
        self.assertFalse(self.operation["retrieval"]["sent"])
        self.assertNotIn("auxiliary", self.operation["calculation"]["fields"])

    def test_local_only_does_not_consult_model_even_if_sharing_allowed(self):
        self.stage()
        search = RouteSearch(self.store, use_model=False)
        search.run(None, self.operation, {})
        self.assertEqual(search.report()["requests"], 0)
        self.assertIn("Локальный", self.operation["retrieval"]["stop"])

    def test_gross_card_rejected(self):
        self.stage(gross=True)
        RouteSearch(self.store).run(self.consult, self.operation, {})
        self.assertNotIn("auxiliary", self.operation["calculation"]["fields"])
        self.assertIn(
            "обслуживания", str(self.operation["retrieval"]["events"])
        )

    def test_limits_and_api_error(self):
        self.stage()
        search = RouteSearch(
            self.store, limits=SearchLimits(rubles=0.1, prefetch=False)
        )
        search.run(self.consult, self.operation, {})
        self.assertEqual(search.requests, 1)
        self.assertIn("Бюджет", self.operation["retrieval"]["stop"])

        def error(task, images, limit):
            if task["results"]:
                raise RuntimeError("API")
            return {"calls": [LOOKUP]}, USAGE

        RouteSearch(self.store).run(error, self.operation, {})
        self.assertTrue(self.operation["retrieval"]["sent"])
        self.assertIn("Ошибка API", self.operation["retrieval"]["stop"])

    def test_duplicate_search_stops(self):
        self.stage()
        search = RouteSearch(self.store, limits=SearchLimits(prefetch=False))
        search.run(
            lambda *args: ({"calls": [LOOKUP]}, USAGE), self.operation, {}
        )
        self.assertEqual(search.requests, 2)
        self.assertEqual(
            self.operation["retrieval"]["stop"], "Нет новых данных"
        )

    def test_prefetched_table_is_not_requested_again_for_the_same_conditions(
        self,
    ):
        self.stage()
        search = RouteSearch(self.store)
        search.run(
            lambda *args: ({"calls": [LOOKUP]}, USAGE), self.operation, {}
        )
        self.assertEqual(search.requests, 1)
        self.assertEqual(self.operation["retrieval"]["events"], [[]])
        self.assertEqual(
            self.operation["retrieval"]["stop"], "Нет новых данных"
        )
