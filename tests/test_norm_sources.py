import unittest

from engineer_helper.machining_time import transition
from engineer_helper.norm_sources import EDITION, machine_table, table_values
from engineer_helper.transition_resources import apply_machine


class NormTests(unittest.TestCase):
    def test_exact_handbook_model_and_limits(self):
        book = {"sha256": EDITION, "document": "Справочник"}
        self.assertIsNone(machine_table("2Н135А", book))
        self.assertIsNone(machine_table("2Н135 или 16К20", book))
        step = {
            "method": "drilling",
            "before": 0,
            "after": 36,
            "diameter": 36,
            "length": 60,
            "feed": 0.1,
            "speed": 120,
            "count": 1,
            "passes": 1,
            "mode_reference": "Карта",
        }
        operation = {
            "machines": ["A"],
            "kind": "drilling",
            "sources": [{"id": "A", "text": "Модель: 2Н135"}],
        }
        fields = {"setups": [{"transitions": [step]}]}
        apply_machine(operation, {}, fields, book, {"material": "Сталь"})
        self.assertIn("35 мм", str(transition(step)["missing"]))
        step.update(diameter=10, after=10)
        self.assertEqual(transition(step)["metrics"][2]["value"], 1400)
        step["length"] = 251
        self.assertIsNone(transition(step)["minutes"])
        step.update(length=30, speed=0.1)
        self.assertIsNone(transition(step)["minutes"])

    def test_decimal_rpm_steps(self):
        profile = machine_table("16К20", {"sha256": EDITION})
        step = {
            "method": "turning",
            "before": 100,
            "after": 96,
            "diameter": 100,
            "speed": 10,
            "passes": 2,
            "mode_reference": "Карта",
            "count": 1,
            "feed": 0.1,
            "length": 50,
            **profile["limits"],
        }
        self.assertEqual(transition(step)["metrics"][2]["value"], 31.5)
        self.assertAlmostEqual(transition(step)["minutes"], 100 / 3.15)

    def test_cells_match_scanned_tables(self):
        self.assertEqual(
            table_values("turning", "chuck", 200, 4),
            [(216, "6.3", 10, "мин"), (214, "6.1", 6.5, "%")],
        )
        self.assertEqual(
            table_values("drilling", "radial_two_bolts", 51, 5)[0],
            (216, "6.4", 6, "мин"),
        )
        self.assertEqual(
            table_values("splines", "spline_centres", None, None)[0],
            (218, "6.6", 20, "мин"),
        )
        self.assertFalse(table_values("turning", "chuck", 301, 4))
        self.assertFalse(table_values("drilling", "chuck", 51, 5))
        self.assertFalse(table_values("turning", "centres", 130, 3))
        self.assertFalse(table_values("grinding", "centres", 201, 2))
