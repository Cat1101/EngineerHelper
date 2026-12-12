import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engineer_helper.knowledge_store import KnowledgeStore
from engineer_helper.machining_time import calculate_operation
from engineer_helper.route_knowledge import RouteSearch, SearchLimits
from engineer_helper.route_totals import summarize
from engineer_helper.time_decisions import decide_time, revise_inputs

USAGE = {"cost_rub": 0.1, "total_tokens": 200}
LOOKUP = {
    "tool": "lookup_table",
    "parameter": "auxiliary",
    "query": "Вспомогательное время",
}


class RouteSearchTests(unittest.TestCase):
    def test_limit_counts_all_groups_and_only_actual_outgoing_references(self):
        self.stage()
        search = RouteSearch(self.store)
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
        search = RouteSearch(self.store, limits=SearchLimits(rounds=1))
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

    def test_retrieve_select_and_propagate(self):
        key = self.stage()
        search = RouteSearch(self.store)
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
        search = RouteSearch(self.store, limits=SearchLimits(rubles=0.1))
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
        search = RouteSearch(self.store)
        search.run(
            lambda *args: ({"calls": [LOOKUP]}, USAGE), self.operation, {}
        )
        self.assertEqual(search.requests, 2)
        self.assertEqual(
            self.operation["retrieval"]["stop"], "Нет новых данных"
        )
