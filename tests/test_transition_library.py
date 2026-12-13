import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from engineer_helper.knowledge_store import KnowledgeStore
from engineer_helper.machining_time import calculate_operation
from engineer_helper.route_knowledge import RouteSearch
from engineer_helper.time_parameters import trace_operation


class TransitionLibraryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = KnowledgeStore(Path(directory.name) / "library.db")
        self.raw = {
            "method": "drilling",
            "before": 0,
            "after": 10,
            "diameter": 10,
            "count": 1,
            "length": 30,
            "approach": None,
            "overrun": None,
            "drawing_ref": "x",
            "passes": 1,
            "zero_reason": "Сплошной металл",
            "mode_reference": "Отверстие",
        }
        self.fields = {
            "setups": [{"transitions": [self.raw]}],
            "scenario": True,
        }
        self.operation = {
            "number": "100",
            "kind": "drilling",
            "setups": [{"transitions": ["Сверлить"]}],
            "calculation": calculate_operation(self.fields),
        }

    def stage(self, external=True, material="Сталь", unit="мм"):
        meta = {
            "document_id": "note",
            "title": "Справочник",
            "access": "general",
            "kind": "handbook",
            "format": "xlsx",
            "external": external,
            "rights": "Тест",
            "edition": "1",
            "extractor": "Тест",
        }
        source = {
            "type": "cell",
            "key": "a",
            "text": "Подвод сверла",
            "sheet": "Таблица",
            "table": "1",
            "row": 1,
            "column": 1,
            "raw": "2,5",
            "value": 2.5,
            "unit": unit,
            "parameter": "approach",
            "region": "A1",
            "notes": [],
            "reason": "Испытание",
            "conditions": {
                "process": "drilling",
                "material": material,
                "diameter": {"unit": "мм", "gte": 10},
            },
        }
        note = {
            "type": "section",
            "key": "b",
            "text": "Расчёт припусков по размерам",
            "page": 1,
            "region": "B1",
        }
        edition = self.store.stage(meta, b"test", lambda data: [source, note])
        self.store.activate(edition, "Автор")
        return self.store.preview(edition)[0]["id"]

    def consult(self, task, images, limit):
        if self.raw["approach"] is not None:
            return {"calls": []}, {"total_tokens": 10, "cost_rub": 0.1}
        self.assertIn("step.1.1.approach", task["parameters"])
        self.assertIn("allowance", task["topics"])
        return {
            "calls": [
                {
                    "tool": "check_candidate",
                    "parameter": "step.1.1.approach",
                    "evidence_id": self.key,
                    "value": 99,
                },
                {
                    "tool": "check_candidate",
                    "parameter": "step.1.1.overrun",
                    "evidence_id": self.key,
                },
            ]
        }, {"total_tokens": 10, "cost_rub": 0.1}

    def test_scoped_cell_cannot_be_used_for_other_parameter(self):
        self.key = self.stage()
        search = RouteSearch(self.store)
        search.prepare_references([self.operation])
        self.assertIn("allowance", self.operation["reference_context"])
        search.run(self.consult, self.operation, {"material": "Сталь"})
        graph = trace_operation(self.operation, {}, [])
        self.assertEqual(graph["step.1.1.approach"]["value"], 2.5)
        self.assertEqual(graph["step.1.1.approach"]["origin"], "document")
        self.assertIsNone(self.raw["overrun"])

    def test_wrong_material(self):
        self.key = self.stage(material="Чугун")
        RouteSearch(self.store).run(
            self.consult, self.operation, {"material": "Сталь"}
        )
        self.assertIsNone(self.raw["approach"])

    def test_wrong_unit(self):
        self.key = self.stage(unit="см")
        RouteSearch(self.store).run(
            self.consult, self.operation, {"material": "Сталь"}
        )
        self.assertIsNone(self.raw["approach"])

    def test_existing_estimate_cannot_outrank_unresolved_table(self):
        self.stage()
        self.raw.update(approach=3, assumptions={"approach": {"value": 3}})
        search = RouteSearch(self.store)
        search.protect_sources(self.operation, {"material": "Сталь"})
        self.assertIsNone(self.raw["approach"])
        self.assertIn("step.1.1.approach", self.fields["blocked_by_source"])

    def test_no_external_permission(self):
        self.stage(external=False)
        search = RouteSearch(self.store)
        search.prepare_references([self.operation])
        self.assertNotIn("reference_context", self.operation)
        search.run(None, self.operation, {})
        self.assertEqual(search.requests, 0)
