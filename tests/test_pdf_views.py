import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from engineer_helper.drawing_variants import select_variant
from engineer_helper.pdf_card import build_pdf_card
from engineer_helper.process_draft import sheet_inputs
from PIL import Image, ImageDraw
from test_pdf_dimensions import example_pdf


def unfamiliar_sheet(second_caption="Fig.8"):
    stream = f"""
    10 100 110 50 re S 175 100 110 50 re S
    30 10 240 60 re S
    110 10 m 110 70 l S 190 10 m 190 70 l S
    30 55 m 270 55 l S 30 40 m 270 40 l S
    30 25 m 190 25 l S
    BT /F1 7 Tf
    1 0 0 1 45 156 Tm (Fig.7) Tj
    1 0 0 1 210 156 Tm ({second_caption}) Tj
    1 0 0 1 43 122 Tm (M14) Tj
    1 0 0 1 214 122 Tm (M16) Tj
    1 0 0 1 40 60 Tm (Designation) Tj
    1 0 0 1 120 60 Tm (Finish) Tj
    1 0 0 1 209 60 Tm (Fig.) Tj
    1 0 0 1 40 45 Tm (ABC) Tj
    1 0 0 1 120 45 Tm (C10) Tj
    1 0 0 1 209 45 Tm (7) Tj
    1 0 0 1 40 30 Tm (ABC-01) Tj
    1 0 0 1 120 30 Tm (C15) Tj
    1 0 0 1 209 22 Tm (8) Tj
    1 0 0 1 40 15 Tm (ABC-02) Tj
    1 0 0 1 120 15 Tm (C20) Tj ET
    """
    return example_pdf(stream.encode("ascii"))


class PdfViewsTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.raster = Path(work.name) / "new.png"
        self.pdf = self.raster.with_suffix(".pdf")
        with Image.new("RGB", (300, 180), "white") as image:
            draw = ImageDraw.Draw(image)
            draw.rectangle((10, 30, 120, 80), outline="black")
            draw.rectangle((175, 30, 285, 80), outline="black")
            image.save(self.raster)
        self.layout = {"raster": self.raster}

    def test_unseen_designations_and_merged_cells_scope_both_sources(self):
        self.pdf.write_bytes(unfamiliar_sheet())
        native = build_pdf_card(self.pdf, 1, (300, 180), layout=self.layout)
        first, second, third = self.layout["variants"]
        self.assertNotEqual(first.view_box, second.view_box)
        self.assertEqual(second.view_box, third.view_box)
        self.assertIn("C15", second.description)
        self.assertIn("C20", third.description)
        self.assertEqual(third.name, "ABC-02")
        with self.assertRaises(ValueError):
            select_variant({}, None, self.layout)
        choice = select_variant({}, third.id, self.layout)
        evidence, task, _ = sheet_inputs(self.raster, native, 1, choice)
        self.assertIn("M16", task["sheet_text"])
        self.assertNotIn("M14", task["sheet_text"])
        self.assertNotIn("C15", task["sheet_text"])
        self.assertFalse(
            any(item["label"] == "M14" for item in evidence.values())
        )

    def test_missing_figure_blocks_an_ambiguous_route(self):
        self.pdf.write_bytes(unfamiliar_sheet(second_caption="Fig.9"))
        build_pdf_card(self.pdf, 1, (300, 180), layout=self.layout)
        self.assertTrue(self.layout["issue"])
        with self.assertRaises(ValueError):
            select_variant({}, None, self.layout)
