"""Generate self-contained HTML and the comparison sheet from saved runs."""

import json
from hashlib import sha256
from html import escape
from pathlib import Path

from .acceptance_coverage import independent_coverage
from .portable_report import VIEWER, engineer_page, portable_archive
from .time_acceptance import assigned_sources, compare, timing_comparison
from .trial_integrity import audit_series

STYLE = """
body {max-width:1280px;margin:2em auto;padding:0 3vw;color:#202b36;background:#f4f7fa;
font:16px/1.45 "Segoe UI",sans-serif}
h1,h2,h3 {line-height:1.2;color:#145fa8;break-after:avoid}
h2 {border-top:1px solid #c6cfd9;padding-top:1em;margin-top:1.6em}
a {color:#145fa8} p,li {max-width:98ch;overflow-wrap:anywhere} summary {cursor:pointer;font-weight:650}
details {border:1px solid #c6cfd9;margin:.5em 0;padding:.85em;background:white;border-radius:3px}
.scroll {overflow:auto} table {width:100%;border-collapse:collapse;font-size:.88em;background:white}
td,th {border-bottom:1px solid #d5dee8;padding:7px;text-align:left;vertical-align:top}
th {background:#e4ebf3} td {font-variant-numeric:tabular-nums;max-width:33em;overflow-wrap:anywhere}
tr {break-inside:avoid} .flag {padding:.8em;border-left:4px solid #a56512;background:#fff2dc}
small {color:#435971} @media print {body{margin:0;padding:0;font-size:10pt}.scroll{overflow:visible}
table{font-size:8pt} details{border:0} details::details-content{content-visibility:visible}}
"""
COLUMNS = [
    "Деталь",
    "Серия",
    "Припуски",
    "Режимы",
    "Тшт и Тпз",
    "По источникам",
    "Тшт¹",
    "Тпз¹",
    "Тшт-к¹",
    "Запросы",
    "Секунды",
    "Стоимость²",
]
STATUS = {
    "estimate": "Инженерная оценка",
    "incomplete": "Недостаточно данных",
    "calculated": "По источникам",
}


def text(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        value = f"{value:.5f}".rstrip("0").rstrip(".").replace(".", ",")
    return escape(str(value))


def table(headers, rows):
    heading = "".join(f"<th>{text(header)}</th>" for header in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{text(value)}</td>" for value in row)
        body.append(f"<tr>{cells}</tr>")
    return (
        f'<div class="scroll"><table><thead><tr>{heading}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )


def listing(lines):
    return (
        "<ul>"
        + "".join(f"<li>{text(item)}</li>" for item in lines if item)
        + "</ul>"
    )


def details(title, content):
    return f"<details><summary>{text(title)}</summary>{content}</details>"


def page(path, title, body):
    path.write_text(
        '<!doctype html><html lang="ru"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{text(title)}</title><style>{STYLE}</style><body>"
        "<small>EngineerHelper · Мелкосерийное производство · Загрузка 0,75</small>"
        f"<h1>{text(title)}</h1>{body}</body></html>",
        encoding="utf-8",
    )


def overview(title, index, trial):
    meta = trial["meta"]
    standard = trial.get("standard")
    values = [title, index]
    if standard:
        for key in ("allowances", "modes", "times"):
            metric = standard["coverage"][key]
            values.append(f"{metric['complete']}/{metric['total']}")
        values.append(standard["source_count"])
        values.extend(
            standard["totals"][key] for key in ("piece", "setup", "unit")
        )
    else:
        values.extend(["Сбой", None, None, None, None, None, None])
    values.extend(meta.get(key) for key in ("requests", "seconds", "cost"))
    return values


def sources(operation):
    items = []
    for row in assigned_sources(operation):
        ref = row.get("source", row)
        items.append(
            [
                row["id"],
                row.get("name") or row.get("text"),
                ref["document"],
                ref.get("page") or ref.get("sheet"),
                ref.get("row"),
                ref.get("date"),
            ]
        )
    if not items:
        return "<p>Кандидаты из каталогов не назначены.</p>"
    return table(
        ["ID", "Позиция", "Документ", "Страница / лист", "Строка", "Дата"],
        items,
    )


def metrics(items):
    return table(
        ["Показатель", "Значение", "Ед.", "Расчёт"],
        (
            [item[key] for key in ("name", "value", "unit", "formula")]
            for item in items
        ),
    )


def transition_details(step, result):
    resource = step.get("resource", {})
    fields = {
        "before": "До, мм",
        "after": "После, мм",
        "diameter": "D, мм",
        "passes": "Ходы",
        "count": "Повторы",
        "length": "Зона, мм",
        "approach": "Подвод, мм",
        "overrun": "Перебег, мм",
        "speed": "V, м/мин",
        "feed": "Подача",
        "teeth": "Зубья",
        "minutes": "На приём, мин",
        "load": "Загрузка, шт.",
        "cycle": "Цикл, мин",
    }
    unit = {"milling": "мм/зуб", "grinding": "мм/мин", "splines": "мм/мин"}
    fields["feed"] += ", " + unit.get(step["method"], "мм/об")
    values = [
        f"{title} · {step[key]}"
        for key, title in fields.items()
        if step.get(key) is not None
    ]
    if step.get("zones"):
        zones = ", ".join(
            f"{zone['surface_id']} / {zone['drawing_ref']}"
            for zone in step["zones"]
        )
        values.append(
            f"Общий проход · {zones} · {step['common_basis']} · время учтено один раз"
        )
    if length := step.get("length_source"):
        values.extend([f"Длина |{length['formula']}| мм", length["reason"]])
    if mode := step.get("mode_table") or step.get("mode_candidate"):
        if step.get("mode_candidate"):
            values.append("Кандидат без начисления времени")
        if mode.get("passes"):
            values.append(
                f"Проходов по карте {len(mode['passes'])}, предложено {mode['requested'] or '—'}"
            )
        values.extend(
            [
                mode["insert"],
                mode["reference"],
                mode["source"],
                mode["settings"],
            ]
        )
    resource_note = {
        "purchase": "Проверить закупку",
        "cooperation": "Кооперация",
    }
    return (
        f"<p>{text(' / '.join(values))}</p>"
        + metrics(result["metrics"])
        + listing(
            [
                result["reference"],
                *result["missing"],
                *step.get("issues", []),
                resource.get("tool_id")
                or resource_note.get(resource.get("status")),
                resource.get("basis"),
            ]
        )
        + listing(
            f"{key} · {reason}"
            for key, reason in resource.get("rejected", {}).items()
        )
    )


def operation_details(op, row):
    body = listing(
        [op["action"], *op["checks"], *row["missing"], *row["warnings"]]
    )
    if review := op.get("action_review"):
        body += details(
            "Первый ответ по ручным действиям · принято исправлений "
            + str(len(review["accepted"])),
            listing(review["issues"]),
        )
    if op.get("action_issues"):
        body += "<h4>Отклонённые оценки действий</h4>" + listing(
            op["action_issues"]
        )
    body += sources(op)
    for zone, review in op.get("diameter_review", {}).items():
        outcome = (
            "Принята согласованная оценка Qwen"
            if review["accepted"]
            else "Оставлены исходные размеры"
        )
        body += details(
            f"Сверка диаметров · {zone} · {outcome}",
            listing(review["issues"]),
        )
    if search := op.get("retrieval"):
        lines = [search["stop"]]
        lines.extend(
            check["message"] for check in search.get("visual_checks", [])
        )
        if "requests" in search:
            lines.append(
                f"Запросов {search['requests']} · токенов {search['tokens']} · "
                f"{text(search['cost_rub'])} ₽ · {text(search['seconds'])} с"
            )
        for question, scopes in search.get("remaining", {}).items():
            lines.append(f"Уточнить · {question} · {', '.join(scopes)}")
        for target in search.get("prefetch_errors", []):
            lines.append(f"Не удалось заранее проверить таблицу · {target}")
        for events in [search.get("initial_tables", []), *search["events"]]:
            for event in events:
                output = event["result"]
                lines.extend(output.get("issues", []))
                if output.get("error"):
                    lines.append(output["error"])
                for group, label in (
                    ("matches", "Кандидат"),
                    ("unknown", "Уточнить"),
                    ("rejected", "Отклонено"),
                ):
                    for hit in output.get(group, []):
                        lines.append(
                            " · ".join(
                                [
                                    label,
                                    hit.get("document_id")
                                    or hit.get("document", ""),
                                    hit.get("key")
                                    or f"с. {hit.get('page', '—')}",
                                    hit["text"],
                                    *([hit["use"]] if hit.get("use") else []),
                                    *hit.get("rejected", []),
                                    *hit.get("missing", []),
                                ]
                            )
                        )
        body += details("Поиск по справочникам", listing(dict.fromkeys(lines)))
    if op.get("explanation"):
        body += listing(["Комментарий Qwen · " + op["explanation"]])
    feasibility = op.get("feasibility", {})
    body += listing(
        feasibility.get(key) for key in ("shop", "tooling", "limits")
    )
    calc = op.get("calculation")
    if calc:
        data = calc["fields"]
        if calc.get("parameters"):
            body += details(
                "Параметры и основания",
                table(
                    [
                        "Поле",
                        "Значение",
                        "Ед.",
                        "Статус",
                        "Происхождение",
                        "Предложение Qwen",
                        "Основание",
                        "Проверка",
                        "Источник",
                        "Влияет на",
                    ],
                    (
                        [
                            key,
                            item["value"]
                            if item["status"] != "incomplete"
                            else None,
                            item["unit"],
                            STATUS[item["status"]],
                            item["origin"],
                            item["proposal"]
                            if isinstance(item.get("proposal"), (int, float))
                            and item["proposal"] != item["value"]
                            else None,
                            item["reason"],
                            " · ".join(
                                [
                                    item["verify"],
                                    item.get("alternative", ""),
                                    *item["issues"],
                                ]
                            ).strip(" ·"),
                            " · ".join(
                                [
                                    *item["evidence_ids"],
                                    *item.get("drawing_refs", []),
                                ]
                            ),
                            ", ".join(item.get("affects", [])),
                        ]
                        for key, item in calc["parameters"].items()
                    ),
                ),
            )
        if data.get("actions"):
            if data.get("time_basis", {}).get("batch_setups"):
                body += (
                    "<p>Длительность, основания и способы проверки предложены Qwen. "
                    "Сверьте их с фактическими условиями каждого установа.</p>"
                )
            body += table(
                [
                    "Оценка приёма",
                    "Секунды",
                    "Повторы",
                    "Минуты",
                    "На что",
                    "Основание",
                    "Проверка",
                    "Альтернатива",
                ],
                (
                    [
                        action["name"],
                        action["seconds"],
                        action["count"],
                        action["minutes"],
                        "Партию" if action["scope"] == "batch" else "Деталь",
                        action["reason"],
                        action["verify"],
                        action["alternative"],
                    ]
                    for action in data["actions"]
                ),
            )
        if data.get("norms"):
            body += table(
                [
                    "Справочник",
                    "Страница",
                    "Таблица",
                    "Установка",
                    "Величина",
                    "Ед.",
                ],
                (
                    [
                        item[key]
                        for key in (
                            "document",
                            "page",
                            "table",
                            "fixture",
                            "value",
                            "unit",
                        )
                    ]
                    for item in data["norms"]
                ),
            )
        profile = data.get("machine_table")
        if profile:
            body += listing(
                [
                    (
                        f"{profile['model']} · {profile['document']} · с. {profile['page']} · табл. {profile['table']} · "
                        f"{profile['limits']['rpm_min']}…{profile['limits']['rpm_limit']} об/мин"
                    )
                ]
            )
            if profile.get("url"):
                body += listing([profile["url"]])
        if data.get("conditions"):
            body += listing([data["conditions"]])
        if calc["status"] == "estimate" and data.get("action_scenarios"):
            titles = {
                "main": "Основной",
                "minimum": "Минимум",
                "maximum": "Максимум",
            }
            body += table(
                ["Вариант", "Оценка Тшт-к, мин/шт.", "Основание"],
                (
                    [titles[key], item["value"], item["basis"]]
                    for key, item in data["action_scenarios"].items()
                ),
            )
        if basis := data.get("time_basis"):
            body += listing(
                [
                    basis["method"],
                    basis["document"],
                    basis["url"],
                    *basis["references"],
                ]
            )
        if row["status"] != "incomplete":
            body += metrics(calc["summary"])
        body += listing(
            [
                calc["method"],
                data["batch_reference"],
                data.get("piece_reference"),
            ]
        )
        if extra := data.get("supplement"):
            body += listing(
                [
                    "Допущения по "
                    + ", ".join(extra["fields"])
                    + " · "
                    + extra["reason"]
                ]
            )
        body += table(
            ["Тв, мин", "Тобс, мин", "Тотд, мин", "Суммарно, %"],
            [
                [
                    data.get(key)
                    for key in (
                        "auxiliary",
                        "service",
                        "rest",
                        "service_rest_percent",
                    )
                ]
            ],
        )
        for i, setup in enumerate(data["setups"]):
            title = op["setups"][i]
            body += f"<h4>Установ {i + 1} · {text(title['name'])}</h4>"
            if setup.get("setup_total"):
                body += f"<p>Комплекс Тпз {text(setup['setup_total'])} мин/партию · {text(setup.get('setup_reference'))}</p>"
            else:
                body += f"<p>Подготовка {text(setup.get('prepare'))} мин · завершение {text(setup.get('finish'))} мин · {text(setup.get('setup_reference'))}</p>"
            for j, step in enumerate(setup["transitions"]):
                body += f"<strong>{i + 1}.{j + 1} · {text(title['transitions'][j])}</strong>"
                body += transition_details(
                    step, calc["setups"][i]["transitions"][j]
                )
    return details(
        f"{op['number']} · {op['title']} · {STATUS[row['status']]}", body
    )


MODE_LABELS = {"sources": "Только источники", "assistant": "Помощник"}
MEASURE_LABELS = {
    "piece": "Тшт",
    "setup": "Тпз",
    "batch": "Партия",
    "unit": "Тшт-к",
}


def summary_value(row, key):
    value = row[key]
    status = row.get("states", {}).get(key)
    if not status or value is None:
        return value
    return f"{text(value)} · {STATUS[status]}"


def summary_rows(standard):
    for row in standard["rows"]:
        yield [
            row["number"],
            row["title"],
            ", ".join(row["machines"]),
            ", ".join(row["tools"]),
            *(
                summary_value(row, key)
                for key in ("piece", "setup", "batch_size", "batch", "unit")
            ),
            STATUS[row["status"]],
        ]
    if standard.get("modes"):
        for mode, title in MODE_LABELS.items():
            data = standard["modes"][mode]
            values = {
                key: f"{text(data['totals'][key])} · {count} из {len(standard['rows'])}"
                for key, count in data["coverage"].items()
            }
            yield [
                "Σ",
                title,
                "",
                "",
                values["piece"],
                values["setup"],
                standard["batch_size"] if data["coverage"]["batch"] else None,
                values["batch"],
                values["unit"],
                "Частичная сумма" if data["partial"] else "Итого",
            ]
        return
    totals = standard["totals"]
    yield [
        "Σ",
        "Частичная сумма" if standard["partial"] else "Итого",
        "",
        "",
        totals["piece"],
        totals["setup"],
        standard["batch_size"],
        totals["batch"],
        totals["unit"],
        "Оценка"
        if standard["estimate"]
        else "См. ограничения"
        if standard["partial"]
        else "По источникам",
    ]


def time_highlights(standard):
    modes = standard.get("modes")
    if not modes:
        return ""
    data = modes["assistant"]
    total = len(standard["rows"])
    title = "Частичная сумма" if data["partial"] else "Трудоёмкость детали"
    rows = []
    for key in ("piece", "setup", "unit", "batch"):
        count = data["coverage"][key]
        value = data["totals"][key]
        state = (
            "estimate"
            if count > modes["sources"]["coverage"][key]
            else "calculated"
        )
        rows.append(
            [
                MEASURE_LABELS[key],
                value,
                f"{count} из {total}",
                STATUS[state if count else "incomplete"],
                ", ".join(data["excluded"][key]),
            ]
        )
    result = f"<h2>{title} · Помощник</h2>"
    result += table(
        ["Показатель", "Минуты", "Операции", "Статус", "Исключены"], rows
    )
    if components := data.get("components"):
        result += "<p>Составляющие Тшт показаны отдельно. К итогам их повторно не прибавляют.</p>"
        result += table(
            ["Составляющая", "Мин/шт.", "Операции", "Статус", "Включены"],
            (
                [
                    label,
                    item["total"],
                    f"{len(item['values'])} из {total}",
                    STATUS[item["status"]],
                    ", ".join(item["values"]),
                ]
                for key, label in (
                    ("main", "То · основное"),
                    ("operation.auxiliary", "Тв · вспомогательное"),
                )
                for item in [components[key]]
            ),
        )
    return result


def route(trial, index, *, portable=False):
    directory = Path(trial["path"])
    body = f'<h2 id="run-{index}">Прогон {index}</h2>'
    if not portable:
        body += f'<a href="{directory.as_uri()}">Архив запросов и ответов</a>'
    body += listing(trial.get("api_failures", []))
    if replay := trial.get("replay"):
        body += (
            f"<p>Локальный пересчёт без Qwen · операций {replay['checked']}, "
            f"изменений {len(replay['changed'])}, ошибок {len(replay['failed'])}</p>"
        )
        body += listing(
            f"{number} · {replay['failed'].get(number) or ', '.join(keys)}"
            for number, keys in replay["changed"].items()
        )
    if "recorded_standard" in trial:
        body += "<p>После повторной проверки изменился состав расчёта. Исходная строка до проверки</p>"
        original = {**trial, "standard": trial["recorded_standard"]}
        body += table(
            COLUMNS, [overview(trial["meta"]["drawing"], index, original)]
        )
    if "draft" not in trial:
        return body + listing([trial["meta"].get("error") or "Нет результата"])
    draft, standard = trial["draft"], trial["standard"]
    if versions := draft.get("versions"):
        body += details(
            "Версии входов и расчёта · SHA-256",
            table(
                ["Компонент", "Контрольная сумма"],
                (
                    [label, value]
                    for key, label in (
                        ("drawing", "Чертёж"),
                        ("plant_documents", "Документы предприятия"),
                        ("instructions", "Инструкции Qwen"),
                        ("formulas", "Расчётные модули"),
                        ("norms", "Встроенные источники"),
                    )
                    for value in (
                        versions.get(key, [])
                        if key == "plant_documents"
                        else [versions.get(key)]
                    )
                ),
            ),
        )
    if trial.get("replay", {}).get("same_formulas") is False:
        body += '<p class="flag">Изменилась версия расчётных модулей.</p>'
    for event in draft.get("time_history", []):
        body += details(
            f"Версия {event['version']} · {event['number']} · {event['author']} · {event['at']}",
            listing([event["reason"]])
            + table(
                ["Область", "Показатель", "До, мин", "После, мин"],
                (
                    [
                        scope,
                        MEASURE_LABELS[key],
                        change["before"],
                        change["after"],
                    ]
                    for scope, values in {
                        **event["operations"],
                        "Сумма по детали": event["totals"],
                    }.items()
                    for key, change in values.items()
                ),
            ),
        )
    if search := draft.get("retrieval"):
        body += table(
            ["Поиск Qwen", "Токены", "Стоимость, ₽", "Секунды", "Индекс"],
            [
                [
                    search["requests"],
                    search["tokens"],
                    search["cost_rub"],
                    search["seconds"],
                    search["index"],
                ]
            ],
        )
    body += f"<p>{text((draft.get('variant') or {}).get('description'))}</p>"
    body += f"<p>{text(draft['blank'])}</p>"
    stock = draft.get("stock", {})
    limit = stock.get("capability", {})
    body += listing(
        [
            stock.get("material"),
            stock.get("dimensions"),
            stock.get("tolerance"),
            stock.get("basis"),
            stock.get("mass_basis"),
        ]
    )
    body += table(
        ["До обработки, кг", "Готовая деталь, кг", "Диапазон", "Источник"],
        [
            [
                stock.get("mass_kg"),
                stock.get("finished_kg"),
                {
                    True: "В пределах",
                    False: "Вне пределов",
                    None: "Не подтверждено",
                }[stock.get("within_limits")],
                f"{limit.get('document', '—')} · с. {limit.get('page', '—')} · {limit.get('text', '')}",
            ]
        ],
    )
    body += details(
        "Предварительный маршрут",
        listing(
            f"{op['number']} · {op['title']} · {op['action']}"
            for op in draft.get("preliminary", [])
        ),
    )
    body += "<h3>Маршрут после подбора ресурсов · минуты</h3>"
    body += table(
        [
            "№",
            "Операция",
            "Оборудование",
            "Инструмент",
            "Тшт",
            "Тпз",
            "N",
            "Партия",
            "Тшт-к",
            "Статус",
        ],
        summary_rows(standard),
    )
    if standard.get("modes"):
        for mode, title in MODE_LABELS.items():
            excluded = standard["modes"][mode]["excluded"]
            lines = [
                f"{MEASURE_LABELS[key]} · {', '.join(numbers)}"
                for key, numbers in excluded.items()
                if numbers
            ]
            if lines:
                body += details(
                    title + " · исключены по показателям", listing(lines)
                )
    else:
        body += f'<p class="flag">Исключены из суммы · {text(", ".join(standard["excluded"]))}</p>'
    body += listing(standard["issues"])
    body += "<h3>Независимая сверка</h3>" + listing(
        trial["evaluation"]["open"]
    )
    body += details(
        "Проверенные привязки",
        table(
            [
                "Выноска",
                "На чертеже",
                "Операция / установ / переход × повторы",
            ],
            (
                [
                    key,
                    value,
                    ", ".join(
                        f"{step['key']} × {step['count']}"
                        + (" · ограничение" if step["hold"] else "")
                        for step in trial["evaluation"]
                        .get("bindings", {})
                        .get(key, [])
                    ),
                ]
                for key, value in trial["evaluation"]["matched"].items()
            ),
        ),
    )
    body += details(
        "Замечания по листу и противоречия",
        listing(
            [
                *draft["checks"],
                *(
                    item["title"] + " · " + item["impact"]
                    for item in draft["findings"]
                ),
            ]
        ),
    )
    rows = []
    for surface in draft["surfaces"]:
        labels = [
            draft["evidence"][key]["label"]
            for key in surface["dimension_refs"]
        ]
        reason = standard["coverage"]["allowances"]["gaps"].get(surface["id"])
        rows.append(
            [
                surface["id"],
                surface["name"],
                " / ".join(labels),
                " / ".join(surface["dimension_refs"]),
                ", ".join(surface["operation_numbers"]),
                reason or surface.get("exclusion") or "Есть расчёт",
            ]
        )
    body += details(
        "Карта поверхностей и цепочки",
        table(
            [
                "ID",
                "Поверхность",
                "Размеры",
                "Области",
                "Операции",
                "Припуски",
            ],
            rows,
        ),
    )
    chain_rows = []
    for identity, chains in standard["coverage"]["chains"].items():
        for chain in chains:
            for step in chain["steps"]:
                chain_rows.append(
                    [
                        identity,
                        step["drawing_ref"],
                        step["key"],
                        step["before"],
                        step["after"],
                        step["side_mm"],
                        step["diameter_mm"],
                        chain["change_mm"],
                        step["basis"],
                    ]
                )
    body += details(
        "Размеры и съём по переходам, мм",
        table(
            [
                "ID",
                "Выноска",
                "Переход",
                "До",
                "После",
                "На сторону",
                "На диаметр",
                "Съём за цепочку",
                "Основание",
            ],
            chain_rows,
        ),
    )
    for op, row in zip(draft["operations"], standard["rows"]):
        body += operation_details(op, row)
    return body


def variation(runs):
    differences = compare(runs)
    body = "<h3>Различия между запусками</h3>"
    body += "<p>Для каждой строки показано число появлений по успешным запускам в порядке серий. Причина каждого несовпадения открыта. Требуется сверить привязку, состав переходов и выбор кандидатов с источником.</p>"
    for title, items in differences.items():
        rows = [
            [key, " / ".join(map(str, counts))]
            for key, counts in items.items()
        ]
        body += details(
            f"{title} · {len(items)} расхождений",
            table(["Признак", "Число появлений"], rows),
        )
    body += (
        "<p>Тшт и Тпз сопоставлены отдельно по виду обработки и выноскам. "
        "Для переходов учитываются стадия, разбивка по установам и повторы. "
        "Одинаковые операции внутри одного запуска не объединены. "
        "Размах указан при наличии хотя бы двух сопоставимых значений.</p>"
    )
    series = timing_comparison(runs)
    if not series:
        return body + "<p>Нет рассчитанных строк для оценки разброса.</p>"
    rows = []
    for group in series:
        times = [
            f"{item['number']} · {text(item['minutes'])} · {STATUS[item['status']]}"
            if item
            else None
            for item in group["runs"]
        ]
        label = (
            "Тшт, мин/шт." if group["metric"] == "piece" else "Тпз, мин/партию"
        )
        rows.append([group["group"], label, *times, group["spread"]])
    labels = [f"№ {i + 1}" for i in range(len(runs))]
    return body + table(["Группа", "Показатель", *labels, "Размах, мин"], rows)


def labor_rows(parts, criteria):
    for index, runs in parts.items():
        for number, trial in enumerate(runs, 1):
            times = trial["durations"]
            local = trial["meta"].get("local_seconds", {})
            yield [
                criteria[index]["title"],
                number,
                times.get("observe"),
                local.get("search"),
                local.get("find_inventory"),
                times.get("select"),
                times["plan"]
                + times.get("turning_scope", 0)
                + times.get("grip_review", 0)
                if "plan" in times
                else None,
                times["estimate"]
                + times.get("supplement", 0)
                + times.get("diameter_review", 0)
                + times.get("batch_plan", 0)
                + times.get("actions", 0)
                if "estimate" in times
                else None,
                times.get("audit"),
                times.get("explain"),
                trial["meta"].get("seconds"),
            ]


def labor_form(parts, criteria):
    template = (
        Path(__file__).with_name("labor.html").read_text(encoding="utf-8")
    )
    runs = [
        row["meta"]["started"] for series in parts.values() for row in series
    ]
    identity = sha256(json.dumps(runs).encode()).hexdigest()
    sections = "".join(
        f"<section><h2>{text(criteria[i]['title'])}</h2></section>"
        for i in parts
    )
    return template.replace(
        "<main></main>", f'<main data-series="{identity}">{sections}</main>'
    )


def reference_table(parts, criteria):
    rows = []
    for index, runs in parts.items():
        for number, run in enumerate(runs, 1):
            references = run.get("references", {})
            rows.append(
                [
                    criteria[index]["title"],
                    number,
                    *[
                        references.get(key)
                        for key in (
                            "operations",
                            "allowance_rate",
                            "auxiliary",
                            "setup_only",
                            "setup_package",
                            "mode_table",
                            "length_source",
                            "explained",
                        )
                    ],
                ]
            )
    return table(
        [
            "Деталь",
            "Серия",
            "Операций",
            "Обслуживание и отдых",
            "Тв",
            "Только наладка",
            "Комплекс Тпз",
            "Карта режима",
            "Осевая длина",
            "Пояснения Qwen",
        ],
        rows,
    )


def coverage_table(parts, criteria):
    rows = []
    for index, runs in parts.items():
        spec = criteria[index]
        for number, run in enumerate(runs, 1):
            data = independent_coverage(run, spec)
            if not data:
                continue
            run["independent_coverage"] = data
            slots = len(data["callouts"])
            count = data["operations"]
            for mode, title in (
                ("sources", "Только источники"),
                ("assistant", "Помощник"),
            ):
                values = data["totals"][mode]
                rows.append(
                    [
                        spec["title"],
                        number,
                        title,
                        f"{values['allowances']}/{slots}",
                        f"{values['modes']}/{slots}",
                        f"{values['piece']}/{count}",
                        f"{values['setup']}/{count}",
                    ]
                )
    if not rows:
        return ""
    return (
        "<h2>Охват по режимам расчёта</h2>"
        "<p>Припуски и режимы сверяются с независимым списком выносок. "
        "Пропуски и повторяющиеся группы остаются в знаменателе. "
        "Тшт и Тпз посчитаны отдельно по операциям построенного маршрута. "
        "Архивы без статусов параметров не участвуют.</p>"
        + table(
            [
                "Деталь",
                "Серия",
                "Режим",
                "Припуски",
                "Режимы резания",
                "Тшт",
                "Тпз",
            ],
            rows,
        )
    )


def write_reports(
    root,
    parts,
    criteria,
    baseline=(),
    additional=(),
    *,
    selected=None,
    portable=False,
):
    root.mkdir(exist_ok=True, parents=True)
    links = []
    all_rows = []
    note = (
        '<p class="flag">Автономные результаты. Согласования технолога нет. '
        "Оценка при N = 10 основана на допущении. Охват каждого показателя рассчитан отдельно.</p>"
        "<p>¹ В минутах по включённым операциям. Это частичные суммы при пропусках. "
        "² Стоимость по usage.cost API. Прочерк означает нехватку данных.</p>"
    )
    if any(
        "recorded_standard" in run for group in parts.values() for run in group
    ):
        note += "<p>В сводке применена повторная локальная проверка исходных расчётов. Для изменившихся строк исходные показатели приведены рядом с архивом прогона. Ответы модели сохранены без правок.</p>"
    for index, runs in parts.items():
        title = criteria[index]["title"]
        manifest = runs[0]["manifest"]
        rows = [overview(title, i, run) for i, run in enumerate(runs, 1)]
        all_rows.extend(rows)
        highlights = (
            time_highlights(runs[0]["standard"])
            if len(runs) == 1 and "draft" in runs[0]
            else ""
        )
        report = highlights + note + table(COLUMNS, rows)
        report += coverage_table({index: runs}, criteria)
        report += f"<p>{text(manifest['model'])} · температура {text(manifest['temperature'])} · {text(manifest['version'][:10])}</p>"
        report += variation(runs)
        if portable:
            report += VIEWER
        for i, run in enumerate(runs, 1):
            if portable and "draft" in run:
                if run["standard"].get("modes"):
                    filename = f"engineer-{index + 1}-{i}.html"
                    page(root / filename, title, engineer_page(run))
                    report += f'<p><a href="{filename}">Отчёт для технолога · {text(title)}</a></p>'
                report += portable_archive(run)
            report += route(run, i, portable=portable)
        file = f"part-{index + 1}.html"
        links.append(f'<a href="{file}">{text(title)}</a>')
        page(root / file, title, report)
    summary = note + "<p>" + " &nbsp; · &nbsp; ".join(links) + "</p>"
    summary += table(COLUMNS, all_rows)
    summary += coverage_table(parts, criteria)
    trials = [trial for runs in parts.values() for trial in runs]
    if trials and all(trial["rubles"] is not None for trial in trials):
        amount = sum(trial["rubles"] for trial in trials)
        summary += (
            f"<p>По usage.cost_rub за текущую серию · {text(amount)} ₽.</p>"
        )
    summary += "<h2>Какие данные удалось подобрать</h2>"
    summary += (
        "<p>Число операций с табличными составляющими и пояснениями. "
        "Комплексы Тпз считаются по установам, карты режима и осевые длины по переходам. "
        "Отдельные значения могут быть доступны даже при разрыве цепочки размеров. "
        "Для каждого итога учтены только доступные значения.</p>"
    )
    summary += reference_table(parts, criteria)
    summary += "<h2>Проверка по независимому перечню</h2>"
    summary += "<p>Замечания и несовпадения требуют сверки. Один вопрос может касаться нескольких переходов. Число ошибок технолог подтверждает отдельно.</p>"
    summary += table(
        [
            "Деталь",
            "Серия",
            "Привязки",
            "Вопросы сверки",
            "Замечания маршрута",
            "Внесено правок карточки",
        ],
        (
            [
                criteria[index]["title"],
                number,
                f"{len(trial['evaluation']['matched'])}/{len(criteria[index]['labels'])}",
                len(trial["evaluation"]["open"]),
                len(trial["draft"]["findings"]),
                trial["draft"].get("corrections"),
            ]
            for index, runs in parts.items()
            for number, trial in enumerate(runs, 1)
            if "draft" in trial
        ),
    )
    audit = audit_series(parts, len(criteria), selected=selected)
    summary += "<h2>Проверка контрольной серии</h2>"
    names = [criteria[index - 1]["title"] for index in audit["selected_parts"]]
    summary += (
        f"<p>Выбрано листов {len(names)} из {len(criteria)} · "
        f"{text(', '.join(names))}. Результаты относятся только к этим листам.</p>"
    )
    summary += (
        f"<p>Основных запусков {audit['runs']} · "
        f"уникальных ответов API {audit['distinct_responses']}</p>"
    )
    if not audit["complete"]:
        summary += (
            '<p class="flag">Неполная контрольная серия. Для проверки '
            "повторяемости нужны три запуска каждого листа с одинаковыми настройками.</p>"
        )
        summary += listing(audit["issues"])
    else:
        summary += "<p>Архивы и идентификаторы ответов проверены. Различия маршрутов приведены в отчётах по листам.</p>"
    previous = [
        overview(
            item["meta"]["drawing"], item["manifest"]["version"][:7], item
        )
        for item in baseline
    ]
    if previous:
        summary += "<h2>До изменения алгоритма</h2>" + table(COLUMNS, previous)
        summary += listing(item["meta"].get("error") for item in baseline)
    if additional:
        summary += "<h2>Дополнительные запуски вне серии</h2>"
        summary += "<p>Сбои основной серии сохранены. Эти запуски не входят в её суммы и сравнение.</p>"
        for index, trial in enumerate(additional, 1):
            title = trial["meta"]["drawing"]
            revision = trial["manifest"]["version"][:7]
            row = overview(title, revision, trial)
            sample = {trial["part_index"]: [trial]}
            details = table(COLUMNS, [row]) + coverage_table(sample, criteria)
            details += reference_table(sample, criteria)
            file = f"additional-{index}.html"
            summary += f'<a href="{file}">{text(title)} · {text(revision)}</a>'
            summary += details
            embedded = (
                VIEWER + portable_archive(trial)
                if portable and "draft" in trial
                else ""
            )
            page(
                root / file,
                title,
                note
                + details
                + embedded
                + route(trial, index, portable=portable),
            )
    summary += "<h2>Продолжительность этапов, с</h2>"
    page(
        root / "labor.html",
        "Хронометраж работы технолога",
        labor_form(parts, criteria),
    )
    summary += '<p><a href="labor.html">Сравнить трудозатраты вручную и с помощником</a></p>'
    summary += "<p>Время запросов Qwen и локальных поисков. Общее время также включает подготовку PDF и вычисления. Поиск кандидатов измерен отдельно от их совместной оценки. Аудит выполняется до выбора ресурсов. Это машинное время. Для оценки экономии нужен независимый ручной хронометраж технолога на тех же листах.</p>"
    summary += table(
        [
            "Деталь",
            "Серия",
            "Чтение",
            "Станки",
            "Склад",
            "Подбор",
            "Маршрут",
            "Нормирование",
            "Аудит",
            "Пояснение",
            "Всего",
        ],
        labor_rows(parts, criteria),
    )
    page(root / "index.html", "Приёмка нормирования", summary)
    (root / "summary.json").write_text(
        json.dumps(
            {
                "columns": COLUMNS,
                "series_audit": audit,
                "run_count": len(trials) + len(additional),
                "additional_results": [
                    {
                        key: value
                        for key, value in item.items()
                        if key != "draft"
                    }
                    for item in additional
                ],
                "baseline": previous,
                "additional": [
                    overview(
                        item["meta"]["drawing"],
                        item["manifest"]["version"][:7],
                        item,
                    )
                    for item in additional
                ],
                "runs": all_rows,
                "seconds": list(labor_rows(parts, criteria)),
                "parts": [
                    {
                        "title": criteria[index]["title"],
                        "differences": compare(runs),
                        "timing": timing_comparison(runs),
                        "results": [
                            {
                                key: value
                                for key, value in run.items()
                                if key != "draft"
                            }
                            for run in runs
                        ],
                    }
                    for index, runs in parts.items()
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
