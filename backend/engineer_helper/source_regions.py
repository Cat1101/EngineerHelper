"""Show only regions from an authorized, immutable source revision."""

import base64
from io import BytesIO

import pdfplumber
from PIL import Image, ImageDraw

from .knowledge_import import cell_content
from .knowledge_store import KnowledgeStore
from .nii_tables import columns, display_nii, original_lines


def picture(image):
    output = BytesIO()
    image.thumbnail((1800, 1800))
    image.save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(
        output.getvalue()
    ).decode("ascii")


def pdf_regions(data, items, *, crop):
    views = []
    with pdfplumber.open(BytesIO(data)) as pdf:
        for index in sorted({item["page"] for item in items}):
            page = pdf.pages[index - 1]
            original = page.to_image(resolution=144).original.convert("RGB")
            draw = ImageDraw.Draw(original)
            boxes = []
            for item in items:
                if item["page"] != index:
                    continue
                left, top, right, bottom = item["region"]
                scale_x = original.width / page.width
                scale_y = original.height / page.height
                box = [
                    int(left * scale_x),
                    int(top * scale_y),
                    int(right * scale_x),
                    int(bottom * scale_y),
                ]
                boxes.append(box)
                draw.rectangle(
                    box,
                    outline="#cd620d" if item is items[0] else "#148273",
                    width=3,
                )
            if crop:
                for box in boxes:
                    views.append(
                        {"page": index, "image": picture(original.crop(box))}
                    )
            else:
                focus = (boxes[0][1] + boxes[0][3]) / (2 * original.height)
                views.append(
                    {"page": index, "image": picture(original), "focus": focus}
                )
            page.close()
    return views


def sheet_rows(data, item, related):
    from openpyxl import load_workbook
    from openpyxl.utils.cell import range_boundaries

    book = load_workbook(
        BytesIO(data), read_only=True, data_only=False, keep_links=False
    )
    try:
        selected = [(item["sheet"], item["row"])]
        for source in [item, *related]:
            if source.get("sheet"):
                selected.append((source["sheet"], source["row"]))
                headers = list(source.get("headers", []))
                for cell in source.get("cells", []):
                    headers.extend(cell.get("headers", []))
                for header in headers:
                    selected.append(
                        (
                            source["sheet"],
                            range_boundaries(header["region"])[1],
                        )
                    )
        rows = []
        for name, index in dict.fromkeys(selected):
            sheet = book[name]
            values = next(
                sheet.iter_rows(min_row=index, max_row=index, values_only=True)
            )
            if (
                name == item["sheet"]
                and index == item["row"]
                and item.get("type") == "cell"
                and cell_content(values[item["column"] - 1])["raw"]
                != item["raw"]
            ):
                raise ValueError("Исходная ячейка изменилась")
            rows.append(
                {
                    "sheet": name,
                    "row": index,
                    "values": [cell_content(value)["raw"] for value in values],
                }
            )
        return rows
    finally:
        book.close()


def open_source_region(store, key, *, offered=None, preview=False):
    if offered is not None and key not in offered:
        raise ValueError("Ссылка вне выдачи")
    if store.external:
        if offered is None or preview:
            raise PermissionError("Требуется выданная ссылка")
        store.fragment(key)
        local = KnowledgeStore(store.path, access=store.access)
    else:
        local = store
    item = local.fragment(key, original=True, preview=preview)
    meta = item["metadata"]
    related = [
        local.fragment(link, preview=preview) for link in item.get("links", [])
    ]
    if any(row["revision"] != item["revision"] for row in related):
        raise ValueError("Связанные строки относятся к разным редакциям")
    result = {
        "id": key,
        "revision": item["revision"],
        "title": meta["title"],
        "edition": meta["edition"],
        "sha256": meta["sha256"],
        "text": item["text"],
        "region": item["region"],
        "column": item.get("column"),
        "row": item.get("row"),
        "sheet": item.get("sheet"),
        "page": item.get("page"),
        "notes": item.get("notes", []),
        "review_required": bool(item.get("review_required")),
        "images": [],
        "rows": [],
    }
    if meta["format"] == "nii_html":
        result.update(display_nii(item))
    elif meta["format"] == "nii_sections":
        lines = original_lines(item["original"])
        start, end = item["region"]
        result["text"] = "\n".join(lines[start - 1 : end])
        if item.get("type") == "cell":
            result["header_text"] = "\n".join(lines[4450:4472])
            result["rows"] = [
                {
                    "sheet": item["table"],
                    "row": start,
                    "values": columns(lines[start - 1]),
                }
            ]
    elif meta["format"] == "xlsx":
        result["rows"] = sheet_rows(item["original"], item, related)
    elif meta["format"] in {"pdf", "doc"}:
        data = item["exported"] or item["original"]
        result["images"] = pdf_regions(
            data, [item, *related], crop=store.external
        )
    elif meta["format"] == "djvu":
        result["images"] = djvu_regions([item, *related], crop=store.external)
    return result


def djvu_regions(items, *, crop):
    rasters = {}
    for source in items:
        page = source["page"]
        encoded = source.get("page_png")
        if encoded and rasters.setdefault(page, encoded) != encoded:
            raise ValueError("Расхождение растров одной страницы")
    views = []
    for source in items:
        page = source["page"]
        if page not in rasters:
            raise ValueError("Нужен оригинальный растр страницы DjVu")
        data = base64.b64decode(rasters[page], validate=True)
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            left, top, right, bottom = source["region"]
            if not (
                0 <= left < right <= image.width
                and 0 <= top < bottom <= image.height
            ):
                raise ValueError("Область OCR вне страницы DjVu")
            box = (left, top, right, bottom)
            if crop:
                view = image.crop(box)
            else:
                view = image.convert("RGB")
                ImageDraw.Draw(view).rectangle(box, outline="orange", width=3)
            views.append({"page": page, "image": picture(view)})
    return views
