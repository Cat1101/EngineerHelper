"""Build a separate, explicitly authorized index for the supplied case."""

import argparse
import base64
import json
from pathlib import Path

from .knowledge_import import cell_content, import_document
from .knowledge_store import KnowledgeStore, digest
from .nii_tables import band, columns, original_lines
from .norm_sources import EDITION

SECTIONS = (
    (191, 205, "Условия применения добавок и вспомогательного времени"),
    (584, 595, "Пример. Припуск, наружное точение муфты из стали 45"),
    (
        606,
        636,
        "Пример. Подвод и перебег, общая длина врезания и выхода, сталь 45",
    ),
    (826, 840, "Пример. Припуск, подготовка и наладка карусельного станка"),
    (847, 868, "Пример. Подвод и перебег, карусельный станок, серый чугун"),
    (4450, 4457, "Карта 36. Скорость резания и подача, углеродистая сталь"),
    (
        4525,
        4532,
        "Карта 37. Точение, скорость резания и подача, углеродистая сталь",
    ),
)
TOPICS = (
    (59, 92, "Припуски и предельные размеры"),
    (93, 100, "Режимы резания, скорость, подача и глубина"),
    (101, 105, "Расчёт основного и вспомогательного времени"),
    (112, 113, "Режим обработки и перекрытие времени"),
    (154, 196, "Станки, настройки и ограничения"),
    (197, 212, "Только массовое производство. Вспомогательные приёмы"),
    (213, 221, "Обслуживание, отдых, подготовка и наладка"),
)


def handbook_pages(folder, data):
    archive = json.loads((folder / "pages.json").read_text(encoding="utf-8"))
    if digest(data) != EDITION or archive["sha256"] != EDITION:
        raise ValueError("Неверная редакция Горбацевича")
    for item in archive["pages"]:
        page = item["page"]
        label = next(
            (title for low, high, title in TOPICS if low <= page <= high),
            "Технология машиностроения",
        )
        image = (folder / f"{page}.png").read_bytes()
        if digest(image) != item["digest"]:
            raise ValueError(f"Изменилась страница {page}")
        yield {
            "key": str(page),
            "page": page,
            "region": [0, 0, item["width"], item["height"]],
            "page_png": base64.b64encode(image).decode(),
            "text": label
            + " · "
            + (" ".join(item["text"].split()) or "Сверить по изображению"),
        }


def turning_cells(lines):
    # Only the rows with both values printed explicitly. Do not extrapolate
    # through visually merged cells or use the adjacent gross time columns.
    for index, row, feed, speed in ((0, 4472, 0.5, 75), (1, 4476, 0.7, 94)):
        cells = columns(lines[row])
        if cells[:2] != [str((20, 35)[index]), "2"]:
            raise ValueError("Изменились условия карты 36")
        for key, column, unit, expected in (
            ("speed", 27, "м/мин", speed),
            ("feed", 26, "мм/об", feed),
        ):
            parsed = cell_content(cells[column - 1])
            if parsed["value"] != expected:
                raise ValueError("Изменились режимы карты 36")
            yield {
                "key": f"mode.{row + 1}.{column}",
                "sheet": "Карта 36",
                "type": "cell",
                "table": "Карта 36",
                "text": f"Наружное точение · углеродистая сталь · Т5К10 · {key}",
                "unit": unit,
                "parameter": key,
                "row": row + 1,
                "column": column,
                "raw": parsed["raw"],
                "value": parsed["value"],
                "region": [row + 1, row + 1],
                "reason": f"НИИ труда · карта 36 · строка {row + 1}, столбец {column}",
                "notes": [lines[4522]],
                "conditions": {
                    "process": "turning",
                    "external_cylinder": True,
                    "production": "Мелкосерийное",
                    "material_group": "carbon_structural",
                    "strength": {"gte": 0.59, "lte": 0.74, "unit": "ГПа"},
                    "machine_group": "screw_cutting",
                    "power": {"gte": 7.5, "lte": 10, "unit": "кВт"},
                    "insert": "Т5К10",
                    "turning_class": "rz80_it12_14",
                    "length_ratio": {"lte": 10},
                    "diameter": band((20, 35), index, "мм"),
                    "depth": {"gt": 0, "lte": 2, "unit": "мм"},
                },
            }


def methodology(data):
    lines = original_lines(data)
    yield from turning_cells(lines)
    for start, end, label in SECTIONS:
        yield {
            "key": f"section.{start + 1}",
            "sheet": "НИИ труда, часть I",
            "type": "section",
            "text": label
            + " · "
            + " ".join(" ".join(lines[start:end]).split()),
            "region": [start + 1, end],
            "reason": "Методика или пример, численные значения не переносятся",
        }


def metadata(key, title, kind, fmt, edition, *, plant=False):
    return {
        "document_id": key,
        "title": title,
        "edition": edition,
        "kind": kind,
        "format": fmt,
        "rights": "Разрешена передача фрагментов Qwen для задачи защиты",
        "external": True,
        "access": "plant" if plant else "general",
    }


def unique_file(folder, pattern):
    candidates = [
        path for path in folder.glob(pattern) if not path.name.startswith("~$")
    ]
    if len(candidates) != 1:
        raise ValueError(f"Нужен один файл {pattern} в {folder}")
    return candidates[0]


def build_index(args):
    if not args.allow_qwen:
        raise ValueError("Требуется явное разрешение передачи фрагментов")
    if args.db.exists():
        raise FileExistsError("Выберите новый файл индекса")
    store = KnowledgeStore(args.db, access=("general", "plant"))
    revisions = []
    for key, pattern, kind, fmt in (
        ("equipment", "Оборудование*.pdf", "equipment", "pdf"),
        ("warehouse", "Перечень*.xlsx", "inventory", "xlsx"),
        ("capability", "Тех*возможности*.doc", "capability", "doc"),
    ):
        source = unique_file(args.materials, pattern)
        options = {}
        if fmt == "xlsx":
            from openpyxl import load_workbook

            book = load_workbook(source, read_only=True)
            options["headers"] = {book.sheetnames[0]: [6, 7]}
            book.close()
        revisions.append(
            import_document(
                store,
                metadata(key, source.name, kind, fmt, "Хакатон", plant=True),
                source.read_bytes(),
                options=options,
                exported=args.capability.read_bytes()
                if fmt == "doc"
                else None,
            )
        )
    book = unique_file(args.materials, "*.djvu").read_bytes()
    revisions.append(
        import_document(
            store,
            metadata(
                "gorbachevich",
                "Горбацевич и Шкред",
                "handbook",
                "djvu",
                "2007",
            ),
            book,
            options={"ocr": list(handbook_pages(args.pages, book))},
        )
    )
    if args.nii:
        data = args.nii.read_bytes()
        revisions.append(
            import_document(
                store,
                metadata(
                    "nii-1986-part1",
                    "НИИ труда",
                    "standard",
                    "nii_html",
                    "1986, ч. I",
                ),
                data,
            )
        )
        meta = metadata(
            "nii-method",
            "НИИ труда, методика",
            "standard",
            "nii_sections",
            "1986, ч. I",
        )
        revisions.append(
            store.stage(
                {**meta, "extractor": "nii-sections-v2"}, data, methodology
            )
        )
    for revision in revisions:
        store.activate(revision, args.reviewer)
    return store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("materials", "capability", "pages", "db"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--nii", type=Path)
    parser.add_argument("--allow-qwen", action="store_true")
    parser.add_argument("--reviewer", required=True)
    args = parser.parse_args()
    store = build_index(args)
    for entry in store.editions():
        print(entry["document_id"], entry["id"], entry["external"])


if __name__ == "__main__":
    main()
