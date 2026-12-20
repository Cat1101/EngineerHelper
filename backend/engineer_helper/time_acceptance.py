"""Post-run evaluation only. Never imported by the production planner."""

import argparse
import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

from .calculation_versions import formula_version
from .machining_time import calculate_operation
from .route_totals import summarize
from .thread_labels import normalize_thread_text
from .thread_preparation import method_for
from .time_coverage import CUTTING, input_steps
from .time_holds import held


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def normalize(text):
    text = normalize_thread_text(text).replace("ø", "⌀").replace("∅", "⌀")
    return re.sub(r"\s+|(?<=отв)\.", "", text)


def callouts(draft):
    evidence = draft.get("evidence", {})
    return {
        key: evidence[key]["label"]
        for surface in draft.get("surfaces", [])
        for key in surface["dimension_refs"]
    }


def label_matches(expected, text):
    fit = re.search(r"(?<=\d)[hHнНkKкКfF]\d{1,2}", expected)
    if fit:
        letters = str.maketrans("НнКк", "HhKk")
        if fit[0].translate(letters) not in text.translate(letters):
            return False
    token = normalize(expected)
    suffix = r"(?![\d.])" if token[-1].isdigit() else ""
    prefix = r"(?<![\d.])" if token[0].isdigit() else ""
    return bool(re.search(prefix + re.escape(token) + suffix, normalize(text)))


def repeat_count(label):
    match = re.search(r"(?<!\d)(\d+)\s*(?:отв\.?|сфер)", label.casefold())
    return int(match[1]) if match else 1


def transition_bindings(operations, ref, applicable, expected):
    bindings = []
    for op in operations:
        for i, group in enumerate(op.get("work", []), 1):
            for j, step in enumerate(group, 1):
                if method_for(op["kind"], step) not in applicable:
                    continue
                for zone in step.get("zones") or [step]:
                    if zone.get("drawing_ref") != ref:
                        continue
                    count = zone.get("count") or step.get("count") or 1
                    bindings.append(
                        {
                            "key": f"{op['number']}/{i}/{j}",
                            "count": count,
                            "hold": held(op, step),
                            "count_matches": count == expected,
                        }
                    )
    return bindings


def evaluate(draft, spec):
    labels = callouts(draft)
    unused = dict(sorted(labels.items()))
    gaps = []
    matches = {}
    refs = []
    for value in spec.get("labels", []):
        match = next(
            (
                key
                for key, text in unused.items()
                if label_matches(value, text)
            ),
            None,
        )
        refs.append(match)
        if match:
            matches[match] = unused.pop(match)
        else:
            gaps.append(f"Нет отдельной привязки {value}")
    operations = draft["operations"]
    bindings = {}
    for key, label in matches.items():
        ids = {
            surface["id"]
            for surface in draft["surfaces"]
            if key in surface["dimension_refs"]
        }
        linked = [
            op for op in operations if ids.intersection(op["surface_ids"])
        ]
        if "x9g" in normalize(label):
            applicable = {"splines"}
        elif re.search(r"m\d", normalize(label)):
            applicable = {"threading"}
        else:
            applicable = CUTTING
        expected = repeat_count(label)
        bindings[key] = transition_bindings(linked, key, applicable, expected)
        if not bindings[key]:
            gaps.append(
                f"{key} · {label} · нет отдельного перехода по выноске"
            )
        elif not any(not step["hold"] for step in bindings[key]):
            gaps.append(
                f"{key} · {label} · нет свободного от ограничений перехода"
            )
        for step in bindings[key]:
            if not step["count_matches"]:
                gaps.append(
                    f"{key} · {step['key']} · повторов {step['count']}, требуется {expected}"
                )
        if not any(op["kind"] == "inspection" for op in linked):
            gaps.append(f"{key} · {label} · нет привязки контроля")
        if ("k6" in label or "h8" in label) and "x9g" not in normalize(label):
            sequence = [op["kind"] for op in linked if op["kind"] in CUTTING]
            if not sequence or sequence[0] != "turning":
                gaps.append(f"{key} · проверить порядок обработки ступени")
    actions = " ".join(op["action"] for op in operations)
    variant = draft.get("variant") or {}
    if spec.get("variant") and variant.get("name") != spec["variant"]:
        gaps.append("Другое исполнение")
    for value in spec.get("absent", []):
        if normalize(value) in normalize(
            actions + " " + " ".join(labels.values())
        ):
            gaps.append(f"Проверить чужое исполнение · {value}")
    for value in spec.get("process", []):
        if value == "пор":
            found = re.search(
                r"\bпор(?:а|ы|у|ой|ами|ах|ам|ист\w*)?\b", actions.casefold()
            )
        else:
            found = normalize(value) in normalize(actions)
        if not found:
            gaps.append(f"Нет явного действия · {value}")
    stock = draft.get("stock", {})
    if normalize(spec.get("material", "")) not in normalize(
        stock.get("material", draft.get("blank", ""))
    ):
        gaps.append("Не подтверждён основной материал")
    if spec.get("casting") and (
        stock.get("form") != "casting"
        or stock.get("within_limits") is not True
    ):
        gaps.append(
            "Не подтверждена масса исходной отливки в пределах участка"
        )
    if spec.get("tap") and not any(
        [
            item.get("thread", {}).get(key)
            for key in ("diameter_mm", "pitch_mm")
        ]
        == spec["tap"]
        for op in operations
        for _, step, _ in input_steps(op.get("calculation", {}))
        if step.get("method") == "threading"
        if any(
            label_matches(value, labels.get(step.get("drawing_ref"), ""))
            for value in spec.get("labels", [])
            if normalize(value).startswith("m" + str(spec["tap"][0]) + "x")
        )
        for item in op["sources"]
        if item["id"] == step.get("resource", {}).get("tool_id")
    ):
        gaps.append("Не назначен метчик с подтверждённым диаметром и шагом")
    if spec.get("spheres") and not any(
        re.search(r"(?:8|восьм)\S*\s*сфер", op["action"].casefold())
        and len(
            {
                key
                for surface in draft["surfaces"]
                if surface["id"] in op["surface_ids"]
                for key in surface["dimension_refs"]
                if "сфер" in labels[key].casefold()
            }
        )
        >= 2
        for op in operations
    ):
        gaps.append(
            "Проверить связь обеих выносок сфер с требованием о восьми"
        )
    return {
        "matched": matches,
        "open": gaps,
        "refs": refs,
        "bindings": bindings,
    }


def assigned_sources(op):
    ids = set(op["machines"] + op["tools"])
    for _, step, _ in input_steps(op.get("calculation", {})):
        tool = step.get("resource", {}).get("tool_id")
        if tool:
            ids.add(tool)
    return [item for item in op["sources"] if item["id"] in ids]


def transition_label(step):
    zones = step.get("zones")
    if zones:
        refs = sorted(zone["drawing_ref"] for zone in zones)
        name = "общий проход (" + ", ".join(refs) + ")"
    else:
        name = step["drawing_ref"]
    return f"{name} × {step.get('count') or 1}"


def signatures(draft):
    surfaces = {
        row["id"]: ",".join(sorted(row["dimension_refs"]))
        for row in draft["surfaces"]
    }
    signatures = {
        "Выноски": sorted(
            f"{key} · {value}" for key, value in callouts(draft).items()
        ),
        "Переходы": [],
        "Ресурсы": [],
        "Порядок": [],
    }
    for op in draft["operations"]:
        kind = op["kind"]
        signatures["Порядок"].append(f"{op['number']} · {kind}")
        for setup in op.get("work", []):
            for step in setup:
                signatures["Переходы"].append(
                    f"{kind} · {transition_label(step)}"
                )
        if not op.get("work"):
            ids = sorted(surfaces[key] for key in op["surface_ids"])
            signatures["Переходы"].append(f"{kind} · {' / '.join(ids)}")
        for item in assigned_sources(op):
            location = item.get("source", item)
            key = location.get("row") or location.get("page")
            name = item.get("name") or item.get("text")
            signatures["Ресурсы"].append(
                f"{kind} · {location['document']} · {key} · {name}"
            )
    return signatures


def timing_group(operation, surfaces):
    """Compare only like work, preserving phase, setups and repetition counts."""
    groups = [
        ", ".join(sorted(transition_label(step) for step in setup))
        for setup in operation.get("work", [])
    ]
    if not groups:
        refs = [
            ref
            for identity in operation["surface_ids"]
            for ref in surfaces[identity]["dimension_refs"]
        ]
        if not refs:
            return None
        groups = [", ".join(sorted(refs))]
    phase = {"rough": "черновая", "finish": "чистовая"}.get(
        operation.get("turning_phase")
    )
    title = operation.get("title") or operation["kind"]
    return " · ".join(filter(None, (title, phase, " / ".join(groups))))


def timing_comparison(runs):
    series = {}
    for index, trial in enumerate(runs):
        draft = trial.get("draft")
        if not draft:
            continue
        surfaces = {row["id"]: row for row in draft["surfaces"]}
        grouped = defaultdict(list)
        for operation, row in zip(
            draft["operations"], trial["standard"]["rows"], strict=True
        ):
            key = timing_group(operation, surfaces)
            if key:
                grouped[key].append(row)
        for key, rows in grouped.items():
            # Multiple indistinguishable operations cannot be paired across runs.
            if len(rows) != 1:
                continue
            row = rows[0]
            for metric in ("piece", "setup"):
                state = row.get("states", {}).get(metric, row["status"])
                if (
                    state not in {"calculated", "estimate"}
                    or row[metric] is None
                ):
                    continue
                data = series.setdefault((key, metric), [None] * len(runs))
                data[index] = {
                    "number": row["number"],
                    "minutes": row[metric],
                    "status": state,
                }
    comparison = []
    for (group, metric), data in sorted(series.items()):
        values = [entry["minutes"] for entry in data if entry is not None]
        comparison.append(
            {
                "group": group,
                "metric": metric,
                "runs": data,
                "spread": max(values) - min(values)
                if len(values) > 1
                else None,
            }
        )
    return comparison


def compare(runs):
    valid = [item for item in runs if item.get("draft")]
    if not valid:
        return {}
    result = {}
    for title in valid[0]["signatures"]:
        series = [Counter(item["signatures"][title]) for item in valid]
        keys = sorted(set().union(*series))
        result[title] = {
            key: [row[key] for row in series]
            for key in keys
            if len({row[key] for row in series}) > 1
        }
    return result


def durations(directory):
    elapsed = defaultdict(float)
    if not (directory / "calls.json").is_file():
        return {}
    for call in read(directory / "calls.json"):
        request = read(directory / (call["id"] + ".request.json"))
        content = request["messages"][-1]["content"]
        if isinstance(content, list):
            content = content[0]["text"]
        stage = json.loads(content)["stage"]
        elapsed[stage] += call["seconds"]
    return dict(elapsed)


def recorded_rubles(directory):
    path = directory / "calls.json"
    if not path.exists():
        return None
    amounts = [row.get("usage", {}).get("cost_rub") for row in read(path)]
    if not amounts or None in amounts:
        return None
    return sum(map(float, amounts))


def api_failures(directory):
    failures = []
    for path in sorted(directory.glob("call-*.response.json")):
        try:
            response = read(path)
        except (ValueError, UnicodeError):
            failures.append(f"{path.name} · нечитаемый ответ API")
            continue
        if not isinstance(response, dict) or not response.get("choices"):
            failures.append(f"{path.name} · API не вернул варианты")
        elif response["choices"][0].get("finish_reason") == "length":
            failures.append(f"{path.name} · ответ оборван по лимиту токенов")
    return failures


def recheck_route(record):
    if "draft" not in record:
        return
    archived = record["draft"]
    draft = deepcopy(archived)
    failures = {}
    checked = 0
    for operation in draft.get("operations", []):
        previous = operation.pop("calculation", None)
        if not previous:
            continue
        checked += 1
        try:
            operation["calculation"] = calculate_operation(previous["fields"])
        except (KeyError, ValueError, TypeError) as error:
            failures[operation["number"]] = str(error)
    updated = summarize(draft)
    differences = {}
    for old, new in zip(
        archived.get("operations", []), draft.get("operations", [])
    ):
        before = old.get("calculation", {})
        after = new.get("calculation", {})
        changed = sorted(
            key
            for key in before.keys() | after.keys()
            if before.get(key) != after.get(key)
        )
        if changed:
            differences[new["number"]] = changed
            new.pop("explanation", None)
    if differences or updated != record["standard"]:
        draft.pop("approval", None)
        draft["status"] = "draft"
    draft["standard"] = updated
    record["draft"] = draft
    record["replay"] = {
        "checked": checked,
        "changed": differences,
        "failed": failures,
    }
    recorded_version = archived.get("versions", {}).get("formulas")
    if recorded_version:
        record["replay"]["same_formulas"] = (
            recorded_version == formula_version()
        )
    if updated != record["standard"]:
        record["recorded_standard"] = record["standard"]
        record["standard"] = updated


def reference_coverage(draft):
    operations = draft["operations"]
    inputs = [op.get("calculation", {}).get("fields", {}) for op in operations]
    setups = [setup for fields in inputs for setup in fields.get("setups", [])]
    steps = [step for setup in setups for step in setup["transitions"]]
    return {
        "operations": len(operations),
        "explained": sum(bool(op.get("explanation")) for op in operations),
        "allowance_rate": sum(
            bool(row.get("time_basis"))
            or any(item["unit"] == "%" for item in row.get("norms", []))
            for row in inputs
        ),
        "setup_package": sum(
            bool(setup.get("setup_total")) for setup in setups
        ),
        "setup_only": sum(
            any(item["unit"] == "мин" for item in row.get("norms", []))
            for row in inputs
        ),
        "auxiliary": sum(
            bool(row.get("time_basis")) and row.get("auxiliary") is not None
            for row in inputs
        ),
        "mode_table": sum(bool(step.get("mode_table")) for step in steps),
        "length_source": sum(
            bool(step.get("length_source")) for step in steps
        ),
    }


def collect(directory, spec):
    meta = read(directory / "run.json")
    record = {
        "meta": meta,
        "manifest": read(directory.parent / "manifest.json"),
        "durations": durations(directory),
        "rubles": recorded_rubles(directory),
        "api_failures": api_failures(directory),
        "path": str(directory.resolve()),
    }
    if not (directory / "draft.json").is_file():
        return record
    draft = read(directory / "draft.json")
    record.update(
        draft=draft,
        references=reference_coverage(draft),
        evaluation=evaluate(draft, spec),
        signatures=signatures(draft),
        standard=draft.get("standard") or summarize(draft),
    )
    return record


def selected_parts(numbers, criteria):
    if not numbers:
        return set(range(len(criteria)))
    if any(number < 1 or number > len(criteria) for number in numbers):
        raise ValueError("Нет перечня для выбранного листа")
    return {number - 1 for number in numbers}


def bundle(roots, criteria, *, selected=None):
    parts = defaultdict(list)
    for root in roots:
        for directory in sorted(root.glob("part-*-run-*")):
            index = int(directory.name.split("-")[1]) - 1
            if selected is not None and index not in selected:
                continue
            if index >= len(criteria):
                raise ValueError("Нет перечня для этого листа")
            parts[index].append(collect(directory, criteria[index]))
    for index, runs in parts.items():
        if len({item["path"] for item in runs}) != len(runs):
            raise ValueError("Повторная ссылка на один запуск")
        if any("seconds" not in item["meta"] for item in runs):
            raise ValueError("В серии есть незавершённый запуск")
        settings = {
            (
                row["meta"]["drawing"],
                row["meta"]["variant"],
                row["manifest"]["version"],
                row["manifest"]["model"],
                row["manifest"]["temperature"],
                row["manifest"]["reasoning_override"],
                tuple(sorted(row["manifest"]["sha256"].items())),
            )
            for row in runs
        }
        if len(settings) != 1:
            raise ValueError(f"Разные настройки серии {index + 1}")
    return parts


def supplemental_runs(roots, parts, criteria):
    for root in roots:
        for directory in sorted(root.glob("part-*-run-*")):
            meta = read(directory / "run.json")
            if "seconds" not in meta:
                raise ValueError("Запуск не завершён")
            for index, group in parts.items():
                if group[0]["meta"]["drawing"] == meta["drawing"]:
                    record = collect(directory, criteria[index])
                    record["part_index"] = index
                    yield record
                    break
            else:
                raise ValueError("В серии нет такого листа")


def main():
    from .time_report import write_reports

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--criteria", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, action="append", default=[])
    parser.add_argument("--additional", type=Path, action="append", default=[])
    parser.add_argument("--recheck", action="store_true")
    parser.add_argument(
        "--portable",
        action="store_true",
        help="Встроить чертёж и JSON маршрута в HTML для локальной защиты",
    )
    parser.add_argument(
        "--part",
        type=int,
        action="append",
        help="Номер листа в перечне, начиная с 1. Повторите для каждого листа серии.",
    )
    parser.add_argument("roots", type=Path, nargs="+")
    args = parser.parse_args()
    criteria = read(args.criteria)
    selected = selected_parts(args.part, criteria)
    parts = bundle(args.roots, criteria, selected=selected)
    baseline = list(supplemental_runs(args.baseline, parts, criteria))
    additional = list(supplemental_runs(args.additional, parts, criteria))
    if args.recheck:
        for runs in [*parts.values(), additional]:
            for record in runs:
                recheck_route(record)
    write_reports(
        args.out,
        parts,
        criteria,
        baseline,
        additional,
        selected=selected,
        portable=args.portable,
    )


if __name__ == "__main__":
    main()
