import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from engineer_helper.knowledge_store import KnowledgeStore
from engineer_helper.machining_time import calculate_operation
from engineer_helper.plant_experience import experience
from engineer_helper.route_totals import summarize


def sample():
    step = {
        "method": "inspection",
        "minutes": 2,
        "count": 1,
        "mode_reference": "Замер",
    }
    setup = {
        "transitions": [step],
        "setup_total": 5,
        "setup_reference": "Журнал",
    }
    fields = {
        "scenario": True,
        "batch_size": 5,
        "batch_reference": "Заказ",
        "auxiliary": 1,
        "service": 0.1,
        "rest": 0.1,
        "piece_reference": "Протокол",
        "setups": [setup],
    }
    operation = {
        "number": "005",
        "kind": "inspection",
        "setups": [{"transitions": ["Измерить"]}],
        "calculation": calculate_operation(fields),
        "time_decision": {
            "action": "accept",
            "reason": "Проверка по журналу",
            "author": "А",
        },
    }
    draft = {
        "approval": {"author": "А", "at": "2026-01-02", "note": "Согласовано"},
        "status": "approved",
        "parameter_version": 1,
        "operations": [operation],
        "stock": {
            "material": "Сталь 45",
            "form": "round",
            "dimensions": "50×100",
            "length": 100,
        },
    }
    draft["standard"] = summarize(draft)
    return draft


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = KnowledgeStore(
            Path(directory.name) / "db", access={"plant"}
        )
        self.inputs = {
            "draft": sample(),
            "state": "Отжиг",
            "job": "A",
            "number": "005",
            "author": "А",
            "reason": "Журнал",
            "split": "reference",
        }

    def run_action(self, action, **kwargs):
        return experience(
            self.store, {**self.inputs, "action": action, **kwargs}
        )

    def test_isolation_validation_and_repeat_publication(self):
        for blocked in (
            KnowledgeStore(self.store.path),
            KnowledgeStore(self.store.path, access={"plant"}, external=True),
        ):
            with self.assertRaises(PermissionError):
                experience(blocked, {"action": "review"})
        with self.assertRaises(ValueError):
            self.run_action("archive", draft={**sample(), "status": "draft"})
        self.run_action("archive")
        self.run_action("archive", job="B", split="holdout")
        self.assertFalse(self.run_action("review")["decisions"])
        self.assertFalse(self.run_action("analogues")["matches"])
        self.run_action(
            "observe", job="B", minutes=4.3, observed="2026-02-01T10:00"
        )
        self.assertAlmostEqual(
            self.run_action("review")["validation"][0]["mae_minutes"], 1.1
        )
        self.run_action("archive", job="C")
        suggestion = self.run_action("review")["decisions"][0]
        self.assertEqual(suggestion["jobs"], 2)
        self.assertIsNone(
            self.run_action("analogues")["matches"][0]["decision"]
        )
        self.run_action("publish", id=suggestion["id"])
        match = self.run_action("analogues")["matches"][0]
        self.assertEqual(match["decision"]["action"], "accept")
        self.assertIsNone(match["actual"])
        modified = self.run_action("analogues", state="Закалка")["matches"][0]
        self.assertIsNone(modified["decision"])
        self.assertIn("state", modified["different"])
        self.run_action("withdraw", id=suggestion["id"])
        self.assertFalse(self.run_action("analogues")["matches"])
        self.assertEqual(
            self.run_action("review")["decisions"][0]["latest"]["active"], 0
        )

    def test_validation_retains_unpaired_jobs_and_weights_each_operation_once(
        self,
    ):
        self.run_action("archive", job="A", split="holdout")
        self.run_action("archive", job="B", split="holdout")
        self.run_action("archive", job="C", split="holdout")
        missing = sample()
        missing["operations"][0].pop("calculation")
        missing["operations"][0].pop("time_decision")
        missing["standard"] = summarize(missing)
        self.run_action("archive", job="D", split="holdout", draft=missing)
        before = self.run_action("review")["validation"][0]
        self.assertEqual(before["total"], 4)
        self.assertEqual(before["operations"], 0)
        self.assertIsNone(before["mae_minutes"])
        self.assertIsNone(before["bias_minutes"])
        for job, day, minutes in (
            ("A", 1, 3),
            ("A", 2, 5),
            ("B", 1, 2),
            ("D", 1, 6),
        ):
            self.run_action(
                "observe", job=job, observed=f"2026-03-0{day}", minutes=minutes
            )
        row = self.run_action("review")["validation"][0]
        self.assertEqual(row["jobs"], 4)
        self.assertEqual(row["paired_jobs"], 2)
        self.assertEqual(row["samples"], 4)
        self.assertEqual(row["missing_observation"], 1)
        self.assertEqual(row["missing_time"], 1)
        self.assertAlmostEqual(row["mae_minutes"], 1)
        self.assertAlmostEqual(row["bias_minutes"], 0.2)
        self.assertEqual(row["cases"][0]["actual"], 4)
        self.assertFalse(self.run_action("analogues")["matches"])

    def test_no_double_measurement_or_order_leakage(self):
        self.run_action("archive")
        with self.assertRaises(ValueError):
            self.run_action("archive", split="holdout")
        self.run_action("observe", minutes=4, observed="2026-02-01")
        with self.assertRaises(ValueError):
            self.run_action("observe", minutes=5, observed="2026-02-01")
        self.assertFalse(self.run_action("review")["validation"])
        self.assertEqual(
            self.run_action("analogues", job="D")["matches"][0]["actual"], 4
        )
        self.assertFalse(self.store.editions())
