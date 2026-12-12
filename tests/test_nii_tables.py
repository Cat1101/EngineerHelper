import unittest
from unittest.mock import patch

from engineer_helper.knowledge_import import extract
from engineer_helper.nii_tables import display_nii, table_specs


class NiiTableTests(unittest.TestCase):
    def test_require_exact_edition(self):
        with self.assertRaisesRegex(ValueError, "сверки"):
            list(extract(b"<div>123</div>", "nii_html", {}))

    def test_extract_and_reopen_columns_from_verified_rows(self):
        rows = [""] * 20275
        for _, _, _, specs in table_specs():
            for row, column, expected, _ in specs:
                cells = rows[row].split("│")[1:-1] or [""] * 12
                if expected is not None:
                    cells[column - 1] = str(expected).replace(".", ",")
                elif row >= 20268:
                    cells[column - 1] = "-"
                rows[row] = "│" + "│".join(cells) + "│"
        rows[191] = "Время включает добавки"
        with patch(
            "engineer_helper.nii_tables.original_lines", return_value=rows
        ):
            items = list(extract(b"sample", "nii_html", {}))
            self.assertEqual(len(items), 96)
            self.assertEqual(len({item["key"] for item in items}), 96)
            self.assertEqual(
                sum(item["cell_type"] == "empty" for item in items), 2
            )
            self.assertEqual(
                sum(item["cell_type"] == "dash" for item in items), 2
            )
            selected = next(
                item for item in items if item["key"] == "nii.1437.8"
            )
            self.assertEqual(selected["value"], 0.58)
            self.assertTrue(selected["includes_additions"])
            view = display_nii({**selected, "original": b"sample"})
            self.assertEqual(view["rows"][0]["values"][7], "0,58")
            self.assertEqual(view["notes"], [rows[191]])
            rows[1436] = rows[1436].replace("0,58", "0,72")
            with self.assertRaisesRegex(ValueError, "расхождение"):
                list(extract(b"sample", "nii_html", {}))
