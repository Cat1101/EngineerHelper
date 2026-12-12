import re
import sqlite3
import unicodedata
from contextlib import closing
from hashlib import sha256
from io import BytesIO

import pdfplumber
from pdfminer.pdfparser import PDFSyntaxError


def clean(value):
    return " ".join((value or "").replace("\uf0c6", "⌀").split())


def table_passages(table):
    heading = ""
    designation = ""
    has_model_column = False
    for raw_row in table.extract():
        row = [clean(cell) for cell in raw_row]
        cells = [cell for cell in row if cell]
        if not cells:
            continue
        if "Наименование" in cells and "Модель" in cells:
            has_model_column = True
            designation = ""
            heading = ""
            continue
        if len(cells) == 1 and len(row) >= 4:
            designation = ""
            heading = cells[0]
            if re.search(r"группа\s+станков", heading, re.IGNORECASE):
                has_model_column = True
            yield heading
            continue
        if has_model_column and len(row) == 4 and row[2] and row[3].isdigit():
            if row[1]:
                designation = row[1]
            elif row[0]:
                designation = ""
            inherited = f"Группа моделей: {designation}" if designation else ""
            cells = [
                row[1] or inherited,
                f"Модель: {row[2]}",
                f"Количество: {row[3]}",
            ]
        if len(row) == 6 and row[0].isdigit() and row[2] and row[4].isdigit():
            cells = [
                row[1],
                f"Модель: {row[2]}",
                f"Система ЧПУ: {row[3]}" if row[3] else "",
                f"Количество: {row[4]}",
                row[5],
            ]
        if heading:
            cells.insert(0, f"Раздел таблицы: {heading}")
        yield " · ".join(cell for cell in cells if cell)


SHOP_HEADING = re.compile(
    r"(?:[А-ЯЁ][а-яё-]+ участок(?:\s*№\s*\d+)?|"
    r"Служба ремонта и технического обслуживания)\.?"
)


def page_passages(page, shop=""):
    tables = page.find_tables()

    def outside_tables(obj):
        if obj["object_type"] != "char":
            return True
        x = (obj["x0"] + obj["x1"]) / 2
        y = (obj["top"] + obj["bottom"]) / 2
        return not any(
            left <= x <= right and top <= y <= bottom
            for left, top, right, bottom in (table.bbox for table in tables)
        )

    rows = page.filter(outside_tables).extract_text_lines(return_chars=False)
    headings = [
        (row["top"], clean(row["text"]))
        for row in rows
        if SHOP_HEADING.fullmatch(clean(row["text"]))
    ]
    passages = []
    for table in tables:
        sections = [text for top, text in headings if top < table.bbox[1]]
        section = sections[-1] if sections else shop
        for passage in table_passages(table):
            passages.append(f"{section} · {passage}" if section else passage)

    lines = [clean(row["text"]) for row in rows]
    lines = [line for line in lines if line != str(page.page_number)]
    for start in range(0, len(lines), 4):
        passages.append(" ".join(lines[start : start + 5]))
    return passages, headings[-1][1] if headings else shop


def search_text(text):
    return unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")


def fts_query(text):
    tokens = dict.fromkeys(re.findall(r"[^\W_]+", search_text(text)))
    parts = []
    for token in list(tokens)[:12]:
        prefix = "*" if len(token) >= 4 and token.isalpha() else ""
        parts.append(f'"{token}"{prefix}')
    return " AND ".join(parts)


def alternative_query(text):
    normalized = search_text(text)
    replacements = (
        (r"\bшлиц[а-я]*(?:[- ](?:фрез|нарез)[а-я]*)?\b", "шлиц"),
        (r"\b(?:токарные|токарный|точение|обточка)\b", "токарн"),
        (r"\b(?:шлифование|шлифовка)\b", "шлифов"),
        (r"\bсверление\b", "сверлил"),
        (r"\bрастачивание\b", "расточн"),
        (r"\bазотирование\b", "азотир"),
    )
    for pattern, stem in replacements:
        normalized = re.sub(pattern, stem, normalized)
    return re.sub(r"\b(?:станок|станки|обработка|для)\b", " ", normalized)


def pdf_passages(path, data):
    try:
        with pdfplumber.open(BytesIO(data)) as pdf:
            shop = ""
            for page in pdf.pages:
                passages, shop = page_passages(page, shop)
                for passage in dict.fromkeys(passages):
                    if len(passage) > 8:
                        yield page.page_number, passage
                page.close()
    except PDFSyntaxError as error:
        raise ValueError(f"Не удалось прочитать PDF {path.name}.") from error


class PlantDocuments:
    def __init__(self, database, paths):
        self.database = database
        self.paths = {}
        self.page_count = 0
        passages = []
        for path in paths:
            if path.suffix.casefold() != ".pdf":
                raise ValueError(
                    "В индекс документации принимаются только PDF."
                )
            data = path.read_bytes()
            identity = sha256(data).hexdigest()
            if identity in self.paths:
                continue
            source = list(pdf_passages(path, data))
            if not source:
                raise ValueError(
                    f"В документе {path.name} нет текста для FTS5."
                )
            self.paths[identity] = path
            self.page_count += len({page for page, _ in source})
            passages.extend(
                (search_text(text), text, identity, path.name, page)
                for page, text in source
            )
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db, db:
            try:
                db.execute(
                    """CREATE VIRTUAL TABLE IF NOT EXISTS plant_passages
                    USING fts5(searchable, text UNINDEXED, source_id UNINDEXED,
                               document UNINDEXED, page UNINDEXED)"""
                )
            except sqlite3.OperationalError as error:
                if "no such module: fts5" in str(error):
                    raise ValueError("Нужен Python с SQLite FTS5.") from error
                raise
            db.execute("DELETE FROM plant_passages")
            db.executemany(
                "INSERT INTO plant_passages VALUES (?, ?, ?, ?, ?)", passages
            )

    def search(self, query, *, limit=6):
        expression = fts_query(query)
        if not expression:
            return []
        with closing(sqlite3.connect(self.database)) as db:
            sql = """SELECT text, source_id, document, page FROM plant_passages
                WHERE plant_passages MATCH ?
                ORDER BY (instr(text, 'Служба ремонта') > 0),
                         (instr(text, 'Модель: ') > 0) DESC, rank, rowid LIMIT ?"""
            rows = db.execute(sql, (expression, limit)).fetchall()
            if not rows:
                alternative = fts_query(alternative_query(query))
                if alternative and alternative != expression:
                    rows = db.execute(sql, (alternative, limit)).fetchall()
        return [
            {
                "text": text,
                "source_id": identity,
                "document": name,
                "page": page,
            }
            for text, identity, name, page in rows
            if identity in self.paths
        ]

    def document(self, identity):
        path = self.paths.get(identity)
        if path is None:
            return None
        data = path.read_bytes()
        if sha256(data).hexdigest() != identity:
            return None
        return data
