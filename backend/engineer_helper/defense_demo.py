"""Bundle saved estimates and clearly separated fallback reports for offline use."""

import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .portable_report import engineer_page
from .route_totals import summarize
from .time_report import page, table, text


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_trial(run, revision=None):
    original = read(run / "draft.json")
    draft = read(revision) if revision else original
    source = draft["source"]
    if not source.get("sha256") or source != original["source"]:
        raise ValueError(
            "Уточнение относится к другому листу или версии чертежа"
        )
    if not draft.get("operations"):
        raise ValueError("В расчёте нет маршрута")
    if revision or "components" not in draft["standard"]["modes"]["assistant"]:
        draft["standard"] = summarize(draft)
    return {"draft": draft, "path": run, "meta": read(run / "run.json")}


def write_demo(output, cases):
    output.mkdir(parents=True, exist_ok=True)
    links = []
    rows = []
    files = []
    complete = total = setups = 0
    estimates = []
    for index, (trial, archive, warning) in enumerate(cases, 1):
        draft = trial["draft"]
        title = Path(trial["meta"]["drawing"]).stem
        counts = draft["standard"]["modes"]["assistant"]["coverage"]
        size = len(draft["operations"])
        if archive:
            status = "Архив · вне сравнения"
        else:
            status = "После уточнений"
            complete += counts["piece"]
            setups += counts["setup"]
            total += size
            for row in draft["standard"].get("rows", []):
                if row["piece"] is None:
                    continue
                estimates.append(
                    [
                        title,
                        row["number"] + " · " + row["title"],
                        row["piece"],
                        row["setup"],
                        row["batch_size"],
                        row["unit"],
                        row["batch"],
                    ]
                )
        filename = f"engineer-{index}.html"
        rows.append(
            [
                title,
                status,
                f"{counts['piece']} из {size}",
                f"{counts['setup']} из {size}",
            ]
        )
        links.append(
            f'<li><a href="{filename}">{text(title)}</a> · {status}</li>'
        )
        notice = f'<p class="flag"><b>{status}.</b> {text(warning)}</p>'
        path = output / filename
        page(path, title, notice + engineer_page(trial))
        files.append(path)
    body = ""
    if total:
        percent = text(round(100 * complete / total, 1))
        body += f"<h2>Полный Тшт · {complete} из {total} операций ({percent} %)</h2>"
        setup_percent = text(round(100 * setups / total, 1))
        body += (
            f"<p>Тпз · {setups} из {total} операций ({setup_percent} %)</p>"
        )
    body += (
        "<p>Расчёты выполнены по сохранённым маршрутам. В долю входят все операции "
        "уточнённых маршрутов. Частичные суммы и архив исключены из числителя. "
        "Оценки требуют проверки технологом.</p>"
        + table(["Деталь", "Версия", "Полный Тшт", "Тпз"], rows)
        + "<h2>Открыть отчёт</h2><ul>"
        + "".join(links)
        + "</ul>"
        + "<p>Откройте операцию, чтобы увидеть расчёт по переходам и причины пропусков. "
        "Обозначения на чертеже доступны без подключения к сети.</p>"
    )
    if estimates:
        body += "<h2>Операции с полным Тшт</h2>"
        body += "<p>Время в минутах. Таблица содержит оценки отдельных операций. Полное время изготовления детали по ним определить нельзя.</p>"
        body += table(
            [
                "Деталь",
                "Операция",
                "Тшт",
                "Тпз",
                "Партия, шт.",
                "Тшт-к",
                "На партию",
            ],
            estimates,
        )
    index_page = output / "index.html"
    page(index_page, "Маршруты и нормы времени", body)
    files.append(index_page)
    destination = output.parent / f"{output.name}.zip"
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as backup:
        for path in files:
            backup.write(path, path.name)
    with ZipFile(destination) as backup:
        for path in files:
            if backup.read(path.name) != path.read_bytes():
                raise ValueError(f"Ошибка проверки копии {path.name}")
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--case",
        action="append",
        nargs=3,
        required=True,
        metavar=("RUN", "DRAFT_OR_ARCHIVE", "NOTE"),
        help="Каталог прогона, путь к уточнённому JSON или слово archive, примечание",
    )
    args = parser.parse_args()
    cases = []
    for run, revision, note in args.case:
        archive = revision == "archive"
        trial = load_trial(Path(run), None if archive else Path(revision))
        cases.append((trial, archive, note))
    print(write_demo(args.out, cases))


if __name__ == "__main__":
    main()
