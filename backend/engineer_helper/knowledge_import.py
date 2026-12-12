"""Preserve original addresses and cell contents before engineering review."""

import math
import re
from io import BytesIO
from zipfile import ZipFile

import pdfplumber

from .knowledge_store import canonical, digest
from .knowledge_tables import with_cells
from .nii_tables import extract_nii

NUMBER = re.compile(r"[+−-]?\d+(?:[.,]\d+)?")


def cell_content(value):
    raw = "" if value is None else str(value)
    text = raw.strip()
    number = None
    if not text:
        kind = "empty"
    elif text in {"-", "—", "–", "−"}:
        kind = "dash"
    elif NUMBER.fullmatch(text):
        number = float(text.replace(",", ".").replace("−", "-"))
        if not math.isfinite(number):
            raise ValueError("Недопустимое значение ячейки")
        kind = "number"
    elif text.startswith("="):
        kind = "formula"
    else:
        kind = "text"
    return {"raw": raw, "value": number, "type": kind}


def workbook_fragments(data, options):
    from openpyxl import load_workbook

    with ZipFile(BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > 100_000_000:
            raise ValueError("Слишком большой объём распакованных данных")
    workbook = load_workbook(BytesIO(data), data_only=False, keep_links=False)
    for sheet in workbook:
        if sheet.max_row * sheet.max_column > 500_000:
            raise ValueError("Слишком большая область листа")
        first = options.get("headers", {}).get(sheet.title, [])
        merged = {}
        for area in sheet.merged_cells.ranges:
            for position in area.cells:
                merged[position] = (area.start_cell, str(area))
        for row in sheet.iter_rows():
            if not any(item.value is not None for item in row):
                continue
            cells = []
            for item in row:
                origin, region = merged.get(
                    (item.row, item.column), (item, item.coordinate)
                )
                headers = []
                for index in first:
                    header = sheet.cell(index, item.column)
                    source, address = merged.get(
                        (index, item.column), (header, header.coordinate)
                    )
                    if source.value is not None:
                        headers.append(
                            {"raw": str(source.value), "region": address}
                        )
                cell = {
                    **cell_content(item.value),
                    "region": region,
                    "coordinate": item.coordinate,
                    "headers": headers,
                }
                if origin is not item:
                    cell["merged_into"] = origin.coordinate
                cells.append(cell)
            index = row[0].row
            yield {
                "key": f"{sheet.title}!{index}",
                "type": "header" if index in first else "row",
                "sheet": sheet.title,
                "row": index,
                "region": f"{row[0].coordinate}:{row[-1].coordinate}",
                "cells": cells,
                "text": " · ".join(
                    cell["raw"] for cell in cells if cell["raw"].strip()
                ),
            }


def page_address(page, options):
    index = page.page_number
    return {
        "page": index,
        "file_index": index - 1,
        "printed_page": options.get("printed_pages", {}).get(str(index)),
    }


def pdf_fragments(data, options):
    with pdfplumber.open(BytesIO(data)) as pdf:
        for page in pdf.pages:
            address = page_address(page, options)
            prefix = str(page.page_number)
            for index, line in enumerate(
                page.extract_text_lines(return_chars=False), 1
            ):
                content = line["text"].strip()
                if not content:
                    continue
                kind = "section"
                if re.match("примечани", content, flags=re.IGNORECASE):
                    kind = "note"
                elif "=" in content:
                    kind = "formula"
                yield {
                    **address,
                    "key": f"{prefix}.line.{index}",
                    "type": kind,
                    "text": content,
                    "region": [
                        line["x0"],
                        line["top"],
                        line["x1"],
                        line["bottom"],
                    ],
                }
            for index, table in enumerate(page.find_tables(), 1):
                name = f"{prefix}.table.{index}"
                for number, (row, values) in enumerate(
                    zip(table.rows, table.extract()), 1
                ):
                    text = " · ".join(value for value in values if value)
                    if not text.strip():
                        continue
                    cells = [
                        {**cell_content(value), "region": box}
                        for value, box in zip(values, row.cells)
                    ]
                    yield {
                        **address,
                        "type": "row",
                        "key": f"{name}.{number}",
                        "text": text,
                        "region": row.bbox,
                        "table": name,
                        "row": number,
                        "cells": cells,
                    }
            page.close()


def extracted_pages(options):
    for record in options.get("ocr", []):
        page = record["page"]
        if not isinstance(page, int) or page < 1:
            raise ValueError("Недопустимая страница OCR")
        region = record["region"]
        if not (
            len(region) == 4
            and 0 <= region[0] < region[2]
            and 0 <= region[1] < region[3]
        ):
            raise ValueError("Некорректная область OCR")
        yield {
            **record,
            "key": "ocr." + record["key"],
            "file_index": page - 1,
            "ocr": True,
            "review_required": True,
        }


def extract(data, kind, options):
    if kind == "nii_html":
        if options:
            raise ValueError(
                "Разметка проверенной редакции задана в программе"
            )
        yield from extract_nii(data, cell_content)
        return
    if kind == "xlsx":
        records = workbook_fragments(data, options)
    elif kind in {"pdf", "doc"}:
        records = pdf_fragments(data, options)
    elif kind == "djvu" and options.get("ocr"):
        records = ()
    else:
        raise ValueError(
            "Нужен PDF, XLSX, DOC с экспортом или DjVu с разметкой"
        )
    relations = options.get("links", {})
    for row in records:
        yield {**row, "links": relations.get(row["key"], [])}
    yield from extracted_pages(options)


def import_document(store, meta, original, *, exported=None, options=None):
    options = options or {}
    metadata = {
        **meta,
        "extractor": "source-regions-v1",
        "layout_sha256": digest(canonical(options).encode()),
    }
    return store.stage(
        metadata,
        original,
        lambda data: with_cells(
            extract(data, meta["format"], options), options.get("tables")
        ),
        exported=exported,
    )
