"""Build a separate offline alternative after an incomplete model run."""

import argparse
import hashlib
import json
from copy import deepcopy
from html import escape
from pathlib import Path

from .portable_report import engineer_page
from .time_acceptance import recheck_route
from .time_diagnostics import audit
from .time_replay import replay_actions

OUTPUTS = frozenset(
    [
        "direct_issues",
        "direct_proposal",
        "parameter_gaps",
        "calculation",
        "parameter_review",
        "action_issues",
        "retrieval",
        "reference_context",
        "direct_review",
        "action_proposal",
        "parameter_stop",
        "explanation",
        "proposal",
        "estimate_history",
        "action_failures",
        "diameter_review",
        "original_setups",
    ]
)


def plan(operation):
    result = {k: v for k, v in operation.items() if k not in OUTPUTS}
    result["setups"] = operation.get("original_setups", operation["setups"])
    return result


def route_inputs(draft):
    if (
        draft.get("status") != "draft"
        or not draft.get("source", {}).get("sha256")
        or any(
            draft.get(key)
            for key in (
                "approval",
                "stale",
                "decisions_pending",
                "recovery",
                "engineer_inputs",
            )
        )
    ):
        raise ValueError(
            "Нужен исходный актуальный черновик с привязкой к PDF"
        )
    numbers = [op["number"] for op in draft["operations"]]
    if len(set(numbers)) != len(numbers):
        raise ValueError("Повторный номер операции")
    return numbers, {
        k: v
        for k, v in draft.items()
        if k not in {"operations", "standard", "checks"}
    }


def checked(draft):
    record = {"draft": draft, "standard": draft["standard"]}
    recheck_route(record)
    if record["replay"]["failed"]:
        raise ValueError("Не удалось проверить исходные поля расчёта")
    return record["draft"]


def values(op):
    return {
        item["name"]: item["value"]
        for item in op.get("calculation", {}).get("summary", [])
        if item["value"] is not None
    }


def eligible(current, old):
    if any(
        op.get(key)
        for op in (current, old)
        for key in (
            "engineer_inputs",
            "approval",
            "hold",
            "stale",
            "unpriced_work",
        )
    ):
        return False
    if plan(current) != plan(old):
        return False
    before = values(current)
    after = values(old)
    if "Тшт" in before or not before.keys() <= after.keys():
        return False
    if "Тшт" not in after and ("Тпз" in before or "Тпз" not in after):
        return False
    for item in current.get("calculation", {}).get("summary", []):
        if item.get("status") != "calculated" or item["value"] is None:
            continue
        if not any(
            row["name"] == item["name"]
            and row.get("status") == "calculated"
            and row["value"] == item["value"]
            for row in old["calculation"]["summary"]
        ):
            return False
    return True


def recover(fresh, archive):
    if route_inputs(fresh) != route_inputs(archive):
        raise ValueError("Различаются чертёж, версия или условия маршрута")
    result = checked(fresh)
    previous = deepcopy(archive)
    for op in previous["operations"]:
        replay_actions(op, previous["stock"])
    previous = checked(previous)
    restored = {}
    for index, (current, old) in enumerate(
        zip(result["operations"], previous["operations"], strict=True)
    ):
        if eligible(current, old):
            restored[current["number"]] = {
                "fresh": values(current),
                "archive": values(old),
            }
            old.pop("explanation", None)
            result["operations"][index] = old
    result = checked(result)
    result["recovery"] = {"operations": restored}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fresh", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    raw = {
        "fresh": args.fresh.read_bytes(),
        "archive": args.archive.read_bytes(),
    }
    draft = recover(json.loads(raw["fresh"]), json.loads(raw["archive"]))
    draft["recovery"]["sha256"] = {
        key: hashlib.sha256(data).hexdigest() for key, data in raw.items()
    }
    counts = audit(draft)["counts"]
    numbers = ", ".join(draft["recovery"]["operations"]) or "нет"
    banner = (
        "<p><strong>Архивный вариант после сбоя.</strong> "
        f"Операции из предыдущего расчёта — {escape(numbers)}. "
        "Перед применением сверьте оценки.</p>"
    )

    data = json.dumps(draft, ensure_ascii=False, allow_nan=False, indent=2)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "draft.json").write_text(data, encoding="utf-8")
    if args.sources:
        pdf = next(
            path
            for path in args.sources.glob("*.pdf")
            if hashlib.sha256(path.read_bytes()).hexdigest()
            == draft["source"]["sha256"]
        )
        trial = {
            "draft": draft,
            "meta": {"drawing": pdf.name},
            "path": pdf.parent,
        }
        page = engineer_page(trial).replace("<main>", "<main>" + banner, 1)
        (args.out / "engineer.html").write_text(page, encoding="utf-8")
    print(numbers, counts)


if __name__ == "__main__":
    main()
