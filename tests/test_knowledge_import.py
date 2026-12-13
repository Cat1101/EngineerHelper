import unittest
from io import BytesIO

from engineer_helper.knowledge_import import cell_content, extract

try:
    from openpyxl import Workbook
except ImportError:
    Workbook = None


class SourceTests(unittest.TestCase):
    def test_preserve_non_values(self):
        for text, kind in [
            (None, "empty"),
            (" — ", "dash"),
            ("=2+2", "formula"),
            ("0,0", "number"),
        ]:
            item = cell_content(text)
            self.assertEqual(item["type"], kind)
            self.assertEqual(item["raw"], text or "")
            self.assertEqual(item["value"], 0 if kind == "number" else None)

    @unittest.skipUnless(Workbook, "Требуется openpyxl")
    def test_nested_headers_do_not_fill_adjacent_blank(self):
        book = Workbook()
        sheet = book.active
        sheet.title = "Карта"
        sheet.append(["Масса", "Время, мин", None])
        sheet.merge_cells("B1:C1")
        sheet.append(["кг", "В патроне", "В центрах"])
        sheet.append(["до 3", "0,58", None])
        sheet.append(["свыше 3", "—", "=B3+1"])
        buffer = BytesIO()
        book.save(buffer)
        options = {"headers": {"Карта": [1, 2]}}
        rows = list(extract(buffer.getvalue(), "xlsx", options))
        first = rows[2]["cells"]
        self.assertEqual(first[1]["value"], 0.58)
        self.assertEqual(first[2]["type"], "empty")
        self.assertEqual(first[2]["headers"][0]["region"], "B1:C1")
        self.assertEqual(first[2]["headers"][1]["raw"], "В центрах")
        self.assertIsNone(rows[3]["cells"][2]["value"])

    def test_link_to_next_page_and_ocr_coordinates(self):
        items = [
            {
                "key": "entry",
                "page": 5,
                "printed_page": 2,
                "text": "10",
                "links": ["ocr.note"],
            },
            {
                "key": "note",
                "page": 6,
                "printed_page": 3,
                "text": "Примечание",
            },
        ]
        for item in items:
            item["region"] = [0, 0, 20, 10]
        first, note = extract(b"", "djvu", {"ocr": items})
        self.assertEqual(first["file_index"], 4)
        self.assertEqual(first["links"], [note["key"]])
        self.assertTrue(note["review_required"])
