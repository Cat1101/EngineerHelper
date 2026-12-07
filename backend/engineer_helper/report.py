import json
import re
from collections import Counter
from html import escape
from pathlib import Path
from urllib.parse import quote


PAGE = Path(__file__).with_name("page.html")
TITLES = {
    "name": "Наименование",
    "designation": "Обозначение",
    "material_grade": "Материал",
    "material_standard": "Стандарт материала",
    "scale": "Масштаб",
    "mass": "Масса по штампу",
    "stock": "Заготовка",
}
DOC_TYPES = {
    "part_drawing": "Чертёж детали",
    "assembly_drawing": "Сборочный чертёж",
    "unknown": "Тип документа требует проверки",
}


def anchored(text, region):
    return f'<button type="button" class="ref" data-region="{escape(region)}">{escape(text)}</button>'


def title_rows(card):
    output = []
    for key, label in TITLES.items():
        item = card["stock"] if key == "stock" else card["title"][key]
        value = anchored(item["raw"], item["region"]) if item else "—"
        output.append(f"<tr><th>{label}</th><td>{value}</td></tr>")
    return "".join(output)


def section(label, items):
    if not items:
        return ""
    content = "".join(f"<li>{item}</li>" for item in items)
    return f"<section><h2>{label}</h2><ul>{content}</ul></section>"


def deviation_rows(stack):
    upper = escape(stack.get("upper") or "—")
    lower = escape(stack.get("lower") or "—")
    return f"<br>Верхнее отклонение {upper}<br>Нижнее отклонение {lower}"


def gear_table_section(table):
    if not table:
        return ""
    from .scan_card_skill import GEAR_LABELS

    rows = []
    for key, label in GEAR_LABELS.items():
        value = table["fields"].get(key)
        cell = anchored(value, table["region"]) if value else "—"
        rows.append(f"<tr><th>{label}</th><td>{cell}</td></tr>")
    return (
        "<section><h2>Параметры зубчатого венца</h2><table>"
        + "".join(rows)
        + "</table></section>"
    )


def write_card(path, drawing, result):
    card = result["card"]
    name = card["title"]["name"]
    label = name["raw"] if name else drawing.path.stem
    name_text = escape(label)
    warning = result["stock_check"]
    warning_place = ""
    if warning["status"] != "not_applicable":
        regions = "".join(
            anchored(text, region)
            for text, region in zip(
                ("Заготовка", "Наружный диаметр"), warning.get("evidence", [])
            )
        )
        warning_place = (
            f'<p class="warning">{escape(warning["message"])} {regions}</p>'
        )
    dimensions = [
        anchored(item["raw"], item["region"])
        + " — "
        + escape(item["feature"])
        + (deviation_rows(item["deviations"]) if "deviations" in item else "")
        for item in card["dimensions"]
    ]
    review = [escape(item) for item in card["review"]]
    for stack in result.get("scan_review", []):
        entry = anchored(
            "Сверить двухстрочный допуск", stack["region"]
        ) + deviation_rows(stack)
        qwen = stack.get("qwen")
        if qwen:
            nominal = escape(qwen.get("nominal") or "—")
            entry += f"<br>Повторное чтение Qwen, номинал {nominal}"
            if stack["qwen_deviations_agree"]:
                entry += "<br>Оба отклонения совпали с OCR"
            elif qwen.get("upper") or qwen.get("lower"):
                entry += deviation_rows(qwen)
        elif stack.get("qwen_error"):
            entry += "<br>Повторное чтение Qwen недоступно"
        review.append(entry)
    requirements = [
        anchored(item["raw"], item["region"]) for item in card["requirements"]
    ]
    local_requirements = [
        anchored(item["raw"], item["region"])
        for item in card.get("local_requirements", [])
    ]
    tolerances = [
        anchored(item["raw"], item["region"]) + " — " + escape(item["feature"])
        for item in card.get("geometric_tolerances", [])
    ]
    roughness = [
        anchored(item["raw"], item["region"])
        for item in card.get("roughness", [])
    ]
    options = []
    for item in result["machine_hints"]:
        operation = anchored(item["operation"], item["region"])
        options.append(
            f"{operation} · {escape(item['status'])}<br>"
            f"<strong>{escape(item['candidate'])}</strong><br>"
            f"{escape(item['reason'])}<br>{escape(item['checks'])}"
        )
    boxes = {key: value["box"] for key, value in drawing.regions.items()}
    data = json.dumps({"size": drawing.image.size, "boxes": boxes})
    markup = f"""
<header><a href="index.html">Все чертежи</a><h1>{name_text}</h1>
<p>{DOC_TYPES[card["document_type"]]} · {escape(drawing.path.stem)}</p></header>
<main class="card-grid">
  <div class="drawing"><div class="sheet"><img src="images/{quote(drawing.path.name)}" alt="Чертёж"><span id="selection" hidden></span></div></div>
  <article>
    {warning_place}
    <section><h2>Карточка</h2><table>{title_rows(card)}</table></section>
    {section("Размеры и элементы", dimensions)}
    {gear_table_section(card.get("gear_table"))}
    {section("Геометрические допуски", tolerances)}
    {section("Шероховатость", roughness)}
    {section("Технические требования", requirements)}
    {section("Местные обозначения", local_requirements)}
    {section("Подсказки по станкам", options)}
    {section("Проверить технологу", review)}
  </article>
</main>
<script id="drawing-data" type="application/json">{data}</script>
"""
    write_page(path, name_text, markup)


def write_page(path, title, markup):
    page = PAGE.read_text(encoding="utf-8")
    path.write_text(
        page.replace("{{title}}", title).replace("{{content}}", markup),
        encoding="utf-8",
    )


def write_index(path, entries, model):
    rows = []
    for entry in entries:
        label = escape(entry["file"])
        if entry.get("page"):
            label = f'<a href="{quote(entry["page"])}">{label}</a>'
        status = escape(entry["status"])
        evaluation = entry.get("evaluation")
        details = "—"
        if evaluation:
            details = (
                f"{sum(evaluation['fields'].values())}/{len(evaluation['fields'])} полей · "
                f"{evaluation['dimensions']['correct']}/{evaluation['dimensions']['expected']} размеров"
            )
        rows.append(
            f"<tr><th>{label}</th><td>{status}</td><td>{details}</td></tr>"
        )
    markup = (
        f"<header><h1>Разбор чертежей ЕСКД</h1><p>{escape(model)}</p></header>"
        "<main><table><thead><tr><th>Лист</th><th>Результат</th><th>Сверка с эталоном</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></main>"
    )
    write_page(path, "Разбор чертежей ЕСКД", markup)


def normalized(value):
    text = re.sub(r"\s+", "", value or "")
    text = re.sub(r"(?<=\d)(?:мм|кг)$", "", text)
    return text.translate(
        str.maketrans(
            {"Ø": "⌀", "∅": "⌀", "−": "-", "–": "-", "x": "×", "х": "×"}
        )
    )


def compare_values(predicted, expected):
    counts = Counter(normalized(value) for value in predicted)
    reference = Counter(normalized(value) for value in expected)
    return {
        "correct": sum((counts & reference).values()),
        "expected": sum(reference.values()),
        "extra": list((counts - reference).elements()),
        "missing": list((reference - counts).elements()),
    }


def compare(card, truth):
    title = truth.get("title_block") or {}
    material = title.get("material") or {}
    expected_title = {
        "name": (title.get("name") or {}).get("raw"),
        "designation": (title.get("designation") or {}).get("raw"),
        "material_grade": material.get("grade"),
        "material_standard": material.get("standard"),
        "stock": (material.get("stock") or {}).get("raw"),
        "scale": (title.get("scale") or {}).get("raw"),
        "mass": (title.get("mass") or {}).get("raw"),
    }
    fields = card["title"] | {"stock": card["stock"]}
    actual_title = {
        key: (fields[key] or {}).get("raw") for key in expected_title
    }
    return {
        "fields": {
            key: normalized(actual_title[key]) == normalized(value)
            for key, value in expected_title.items()
        },
        "expected_fields": expected_title,
        "document_type_correct": card["document_type"]
        == truth["document_type"],
        "dimensions": compare_values(
            (item["raw"] for item in card["dimensions"]),
            (item["raw"] for item in truth["dimensions"]),
        ),
        "technical_requirements": compare_values(
            (item["raw"] for item in card["requirements"]),
            (item["text"] for item in truth["technical_requirements"]),
        ),
    }
