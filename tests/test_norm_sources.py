import unittest

from engineer_helper.norm_sources import table_values


class NormTests(unittest.TestCase):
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
