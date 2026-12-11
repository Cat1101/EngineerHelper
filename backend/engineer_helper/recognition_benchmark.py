import argparse
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

from .grouped_callouts import GROUPED_CALLOUT

NUMERIC_REGIONS = {
    "dimension",
    "deviation",
    "hole_callout",
    "gdt_value",
    "scan_text",
    GROUPED_CALLOUT,
}
EQUIVALENT_SIGNS = str.maketrans("МХхНØ∅−", "MXxH⌀⌀-")


def normalized_label(value):
    value = unicodedata.normalize("NFC", value).translate(EQUIVALENT_SIGNS)
    return re.sub(r"\s+", "", value)


def overlap(expected, candidate):
    left, top, right, bottom = expected
    x1, y1, x2, y2 = candidate
    area = max(0, min(right, x2) - max(left, x1)) * max(
        0, min(bottom, y2) - max(top, y1)
    )
    expected_area = (right - left) * (bottom - top)
    predicted_area = (x2 - x1) * (y2 - y1)
    if expected_area <= 0 or predicted_area <= 0:
        return 0
    if area / expected_area < 0.5 or area / predicted_area < 0.35:
        return 0
    return area / (expected_area + predicted_area - area)


def nearest_detection(expected, regions):
    scores = (
        (overlap(expected, region["box"]), key)
        for key, region in regions.items()
        if region["class"] in NUMERIC_REGIONS
    )
    score, key = max(scores, default=(0, None))
    return key if score else None


def evaluate_label(truth, regions, card):
    box = truth["box"]
    detected = nearest_detection(box, regions)
    row = {
        **truth,
        "detection": "found" if detected else "miss",
        "region": detected,
    }
    if card is None:
        return {**row, "card_result": "unmeasured"}
    dimensions = card.get("dimensions", []) + card.get(
        "geometric_tolerances", []
    )
    predicted = []
    for item in dimensions:
        region = regions.get(item["region"])
        if region and (score := overlap(box, region["box"])):
            predicted.append((score, item))
    best = max(predicted, key=lambda match: match[0], default=None)
    if truth.get("exclude"):
        return {**row, "card_result": "false_positive" if best else "excluded"}
    if best is None:
        return {
            **row,
            "card_result": "card_miss" if detected else "detection_miss",
        }
    item = best[1]
    row = {**row, "actual": item["raw"], "actual_feature": item.get("feature")}
    if normalized_label(item["raw"]) != normalized_label(truth["raw"]):
        return {**row, "card_result": "reading_error"}
    for field in ("kind", "feature"):
        if field in truth and item.get(field) != truth[field]:
            return {**row, "card_result": "association_error"}
    return {**row, "card_result": "correct"}


def evaluate(truth_by_file, runs):
    report = {}
    for filename, labels in truth_by_file.items():
        run = runs[filename]
        if isinstance(run, list):
            regions = {
                str(index): region for index, region in enumerate(run, 1)
            }
            card = None
        else:
            regions = run["regions"]
            card = run.get("qwen_card", run.get("card"))
        results = [evaluate_label(label, regions, card) for label in labels]
        report[filename] = {
            "detection": dict(Counter(item["detection"] for item in results)),
            "card": dict(Counter(item["card_result"] for item in results)),
            "labels": results,
        }
    return report


def main():
    parser = argparse.ArgumentParser(
        description="Сверка распознавания с размеченным листом."
    )
    parser.add_argument("--truth", required=True, type=Path)
    parser.add_argument("--results", required=True, type=Path)
    args = parser.parse_args()
    truth = json.loads(args.truth.read_text(encoding="utf-8-sig"))
    if args.results.is_dir():
        runs = {
            name: json.loads(
                (args.results / f"{Path(name).stem}.json").read_text(
                    encoding="utf-8-sig"
                )
            )
            for name in truth
        }
    else:
        runs = json.loads(args.results.read_text(encoding="utf-8-sig"))
    print(json.dumps(evaluate(truth, runs), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
