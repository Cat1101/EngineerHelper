import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from urllib.request import Request

from engineer_helper.pdf_dimensions import extract_sheet
from engineer_helper.server import AnalysisServer
from http_session import authenticate_test_server

ROOT = Path(__file__).resolve().parents[1]


def example_pdf():
    stream = (
        b"BT /F1 9 Tf 1 0 0 1 25 142 Tm (R12) Tj "
        b"1 0 0 1 25 142 Tm (R12) Tj "
        b"1 0 0 1 70 142 Tm (R12) Tj "
        b"0 1 -1 0 235 65 Tm (R7) Tj "
        rb"1 0 0 1 75 60 Tm (50 \(2:1\)) Tj ET"
    )
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 180] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    )
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(b"%d 0 obj\n" % index + obj + b"\nendobj\n")
    xref_offset = len(pdf)
    pdf.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        pdf.extend(b"%010d 00000 n \n" % offset)
    pdf.extend(
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % xref_offset
    )
    return bytes(pdf)


class PdfTextTest(unittest.TestCase):
    def test_keeps_two_positions_and_reads_vertical_label_in_visual_order(
        self,
    ):
        with TemporaryDirectory() as work:
            path = Path(work) / "sheet.pdf"
            path.write_bytes(example_pdf())
            regions, sizes = extract_sheet(path, 1, (3000, 1800))
        self.assertEqual([item["raw"] for item in sizes], ["R12", "R12", "R7"])
        self.assertTrue(all(item["source"] == "pdf_text" for item in sizes))
        self.assertLess(regions[sizes[0]["region"]]["box"][0], 300)
        self.assertGreater(regions[sizes[1]["region"]]["box"][0], 600)

    @unittest.skipUnless(shutil.which("pdftoppm"), "Poppler is not installed")
    def test_native_pdf_runs_without_a_key_or_detector(self):
        settings = SimpleNamespace(client_dir=ROOT / "client")
        with AnalysisServer(("127.0.0.1", 0), settings) as server:
            open_api = authenticate_test_server(server)
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                address = f"http://127.0.0.1:{server.server_port}"
                for endpoint in ("preview", "analyze"):
                    request = Request(
                        f"{address}/api/{endpoint}",
                        data=example_pdf(),
                        headers={"Content-Type": "application/pdf"},
                    )
                    with open_api(request, timeout=10) as response:
                        result = json.load(response)
                    self.assertEqual(
                        result["pdf_text"]["dimension_candidates"], 3
                    )
                    self.assertEqual(result["source"]["page"], 1)
                    self.assertIsNone(result["model"])
            finally:
                server.shutdown()
                worker.join()
