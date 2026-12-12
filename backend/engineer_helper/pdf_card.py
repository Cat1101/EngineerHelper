import logging

from pdfminer.pdfparser import PDFSyntaxError

from .pdf_dimensions import extract_sheet
from .qwen import TITLE_FIELDS


def build_pdf_card(pdf_path, page, size, *, layout=None):
    try:
        regions, dimensions = extract_sheet(
            pdf_path, page, size, layout=layout
        )
    except (OSError, ValueError, IndexError, PDFSyntaxError) as error:
        logging.getLogger(__name__).warning(
            "PDF text layer unavailable: %s", type(error).__name__
        )
        return None
    if not any(item["text_status"] == "extracted" for item in dimensions):
        return None
    candidates = sum(
        item["text_status"] == "needs_review" for item in dimensions
    )
    return {
        "card": {
            "document_type": "part_drawing",
            "title": dict.fromkeys(TITLE_FIELDS),
            "stock": None,
            "dimensions": dimensions,
            "requirements": [],
            "operations": [],
            "review": [
                "Сверьте исполнение, штамп и техтребования по листу.",
                "Размерные линии и принадлежность к элементам требуют сверки.",
            ],
        },
        "regions": regions,
        "machine_hints": [],
        "stock_check": {
            "status": "needs_input",
            "message": "Укажите заготовку из штампа.",
        },
        "model": None,
        "pdf_text": {
            "dimension_candidates": len(dimensions),
            "transcription_review": candidates,
        },
    }
