import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from engineer_helper.portable_report import portable_archive, sheet_data
from engineer_helper.time_report import operation_details


class PortableReportTests(unittest.TestCase):
    def test_scanned_handbook_match_renders_with_page(self):
        hit = {
            "document": "Справочник",
            "page": 12,
            "text": "Расчёт",
            "use": "Только пример",
        }
        op = {
            "number": "005",
            "title": "Сверление",
            "action": "Сверлить",
            "checks": [],
            "retrieval": {
                "stop": "Готово",
                "events": [[{"result": {"matches": [hit]}}]],
            },
            "sources": [],
            "machines": [],
            "tools": [],
        }
        row = {"status": "incomplete", "missing": [], "warnings": []}
        self.assertIn(
            "Справочник · с. 12 · Расчёт · Только пример",
            operation_details(op, row),
        )

    def test_roundtrip_text_cannot_close_script(self):
        draft = {"note": "</script><img src=x>", "evidence": {}}
        fragment = portable_archive({"draft": draft})
        self.assertNotIn("<img", fragment)
        content = re.search(
            r'<script type="application/json">(.*?)</script>', fragment
        )
        self.assertEqual(json.loads(content[1]), draft)

    def test_changed_pdf_is_not_displayed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sources").mkdir()
            (root / "sources" / "test.pdf").write_bytes(b"edited")
            source = {"format": "pdf", "max_side": 4800, "sha256": "changed"}
            with self.assertRaisesRegex(ValueError, "не совпадает"):
                sheet_data(
                    {
                        "path": str(root / "trial"),
                        "meta": {"drawing": "test.pdf"},
                        "draft": {"source": source},
                    }
                )
