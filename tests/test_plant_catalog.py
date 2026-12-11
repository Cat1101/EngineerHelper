import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from engineer_helper.plant_catalog import (
    Catalog,
    operation_resources,
    read_machines,
    tap_record,
)
from engineer_helper.thread_labels import thread_callout


class PlantCatalogTest(unittest.TestCase):
    def test_reads_quantity_and_keeps_scale_and_external_thread_out(self):
        thread = thread_callout("7 отв. М5×0,8-6Н")
        self.assertEqual(
            thread,
            {"diameter_mm": 5, "pitch_mm": 0.8, "tolerance": "6H", "count": 7},
        )
        self.assertEqual(thread_callout("M5-6Н 2 отв.")["count"], 2)
        self.assertIsNone(thread_callout("M5")["count"])
        self.assertIsNone(thread_callout("Е(2:1)"))
        self.assertIsNone(thread_callout("M5-6h"))
        self.assertIsNone(thread_callout("m5"))
        self.assertEqual(thread_callout("3×М8-6Н")["count"], 3)
        self.assertIsNone(thread_callout("R5"))

    def test_resources_keep_stock_and_evidence_and_exclude_wrong_pitch(self):
        tools = tuple(
            tap_record(
                name,
                quantity,
                {
                    "row": row,
                    "document": "inventory.xlsx",
                    "date": "2026-01-01",
                },
            )
            for row, name, quantity in (
                (1, "МЕТЧИК М5х0,8 6Н, шт", 2),
                (2, "МЕТЧИК M5x0,5 6H, шт", 10),
                (3, "МЕТЧИК М52х1,5, шт", 10),
                (4, "МЕТЧИК бесстружечный M5x0,8 6H, шт", 0),
                (5, "МЕТЧИК M5, шт", 10),
            )
        )
        dimension = {"raw": "М5x0,8-6Н", "feature": "Резьба", "region": "d17"}
        result = operation_resources(
            dimension, Catalog(machines=(), tools=tools)
        )
        self.assertEqual(result["region"], "d17")
        self.assertEqual(
            [tool["source"]["row"] for tool in result["tools"]], [1, 5, 4]
        )
        self.assertEqual(result["tools"][0]["unit"], "шт")
        self.assertTrue(result["tools"][-1]["forming"])
        self.assertEqual(result["tools"][-1]["status"], "no_stock")

    def test_machine_catalog_requires_page_and_keeps_evidence(self):
        row = {
            "model": "Training 01",
            "shop": "Учебный участок",
            "operations": ["drilling"],
            "document": "equipment.pdf",
            "page": 3,
            "evidence": "Модель перечислена в сверлильной группе.",
        }
        with TemporaryDirectory() as work:
            path = Path(work) / "machines.json"
            path.write_text(json.dumps([row]), encoding="utf-8")
            catalog = Catalog(machines=read_machines(path))
            machine = catalog.find_machines("drilling")[0]
            self.assertEqual(machine["source"]["page"], 3)
            self.assertEqual(machine["status"], "needs_review")
            self.assertEqual(catalog.find_machines("turning"), [])
            del row["page"]
            path.write_text(json.dumps([row]), encoding="utf-8")
            with self.assertRaises(ValueError):
                read_machines(path)
