import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from engineer_helper.defense_demo import load_trial, write_demo


def example(title, total, complete):
    return {
        "meta": {"drawing": title},
        "draft": {
            "operations": [{} for _ in range(total)],
            "standard": {
                "modes": {
                    "assistant": {
                        "coverage": {"piece": complete, "setup": total}
                    }
                }
            },
        },
    }


class DemoTests(TestCase):
    @patch(
        "engineer_helper.defense_demo.engineer_page",
        return_value="<main></main>",
    )
    def test_comparison_excludes_archive_and_zip_omits_unrelated_files(
        self, viewer
    ):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "show"
            output.mkdir()
            (output / "private.txt").write_text("private", encoding="utf-8")
            trial = example("Вал", 3, 1)
            row = {
                "number": "010",
                "title": "Точение",
                "piece": 3.75,
                "setup": 8,
                "batch_size": 10,
                "unit": 4.55,
                "batch": 45.5,
            }
            trial["draft"]["standard"]["rows"] = [
                row,
                {**row, "number": "015", "piece": None},
            ]
            backup = write_demo(
                output,
                [
                    (trial, False, "<script>"),
                    (example("Архив", 11, 0), True, "Без ответа"),
                ],
            )
            with ZipFile(backup) as bundle:
                html = bundle.read("index.html").decode()
                self.assertIn("Тпз · 3 из 3", html)
                self.assertIn("010 · Точение", html)
                self.assertIn("3,75", html)
                self.assertNotIn("015 · Точение", html)
                self.assertEqual(
                    set(bundle.namelist()),
                    {"index.html", "engineer-1.html", "engineer-2.html"},
                )
                self.assertIn(
                    "1 из 3 операций (33,3 %)",
                    bundle.read("index.html").decode(),
                )
                self.assertIn(
                    "&lt;script&gt;", bundle.read("engineer-1.html").decode()
                )
                self.assertIn(
                    "Архив · вне сравнения",
                    bundle.read("engineer-2.html").decode(),
                )

    def test_mismatched_page_rejected_even_for_the_same_pdf(self):
        with TemporaryDirectory() as directory:
            run = Path(directory)
            for index, name in enumerate(("draft.json", "revision.json")):
                data = {"source": {"sha256": "same", "page": index}}
                (run / name).write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "листу"):
                load_trial(run, run / "revision.json")
