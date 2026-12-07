import argparse
import json
import shutil
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from pathlib import Path

import requests

from .pipeline import configure_runtime, find_regions, process_file
from .qwen import (
    MODEL,
    SCAN_DIMENSION_SKILL_VERSION,
    QwenClient,
)
from .report import compare, write_card, write_index
from .vision import load_cached_predictions


ROOT = Path.cwd()
PREVIOUS = ROOT / ".local" / "yolo"


def write_json(path, value):
    text = json.dumps(value, ensure_ascii=False, indent=2)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(text + "\n", encoding="utf-8")
    temp.replace(path)


def arguments():
    parser = argparse.ArgumentParser(
        description="Build YOLO + Qwen drawing cards."
    )
    parser.add_argument(
        "images",
        nargs="*",
        type=Path,
        help="Drawing images, or omit to load the local benchmark sample",
    )
    parser.add_argument(
        "--only", help="Limit the sample to an image ID, e.g. 070840"
    )
    parser.add_argument(
        "--cached-yolo", action="store_true", help="Reuse sample predictions"
    )
    parser.add_argument(
        "--yolo-only",
        action="store_true",
        help="Save regions without calling Qwen",
    )
    parser.add_argument(
        "--overview-only",
        action="store_true",
        help="Send a single image per sheet for comparison",
    )
    parser.add_argument(
        "--device", default="0", help="Ultralytics device, e.g. 0 or cpu"
    )
    parser.add_argument(
        "--yolo-root",
        type=Path,
        default=PREVIOUS,
        help="Directory with downloads and sample results",
    )
    parser.add_argument(
        "--weights",
        type=Path,
        help="YOLO weight directory; defaults to weights/",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / ".local" / "output",
        help="Output directory",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep successful cards from the same output directory",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=1,
        choices=range(1, 5),
        help="Parallel API jobs",
    )
    parser.add_argument(
        "--line-ocr", type=Path, help="Directory with trained OCR checkpoints"
    )
    parser.add_argument(
        "--review-ocr",
        action="store_true",
        help="Ask Qwen to review uncertain OCR wording",
    )
    parser.add_argument(
        "--ocr-device",
        default="cpu",
        help="PyTorch OCR device, e.g. cpu or cuda",
    )
    scan_mode = parser.add_mutually_exclusive_group()
    scan_mode.add_argument(
        "--qwen-scan",
        action="store_true",
        help="Read high-resolution exports with YOLO crops and Qwen only",
    )
    scan_mode.add_argument(
        "--scan-ocr",
        type=Path,
        help="Use PP-OCRv6 on archived scan dimensions",
    )
    parser.add_argument(
        "--scan-text",
        type=Path,
        help="Optional YOLO26-Text detector for archival scans",
    )
    parser.add_argument(
        "--scan-cyrillic",
        type=Path,
        help="Optional Cyrillic OCR for older stacked tolerance prefixes",
    )
    parser.add_argument(
        "--refine-from",
        type=Path,
        help="Refine saved Qwen cards locally without API calls",
    )
    args = parser.parse_args()
    if args.images and (args.only or args.cached_yolo):
        parser.error("--only and --cached-yolo apply to the bundled sample")
    if args.refine_from and not (args.line_ocr and args.cached_yolo):
        parser.error("--refine-from requires --line-ocr and --cached-yolo")
    if args.refine_from and args.refine_from.resolve() == args.out.resolve():
        parser.error("--refine-from and --out must be different directories")
    if args.review_ocr and not args.line_ocr:
        parser.error("--review-ocr requires --line-ocr")
    if args.scan_text and not (args.scan_ocr or args.qwen_scan):
        parser.error("--scan-text requires --scan-ocr or --qwen-scan")
    if args.scan_cyrillic and not args.scan_ocr:
        parser.error("--scan-cyrillic requires --scan-ocr")
    if args.qwen_scan and (args.overview_only or args.line_ocr):
        parser.error(
            "--qwen-scan requires cropped reading and excludes --line-ocr"
        )
    if args.refine_from and args.scan_ocr:
        parser.error(
            "--scan-ocr uses new regions and cannot replay a saved Qwen card"
        )
    return args


def sources(args):
    if args.images:
        paths = {path.name: path.resolve() for path in args.images}
        if len(paths) != len(args.images):
            raise ValueError("У исходных файлов должны быть разные имена")
        return paths, {}

    results = args.yolo_root / "results"
    sample = json.loads((results / "sample.json").read_text(encoding="utf-8"))
    selection = [
        item
        for item in sample
        if args.only is None or item["name"] == args.only
    ]
    if not selection:
        raise ValueError(f"В выборке нет листа {args.only}")
    return (
        {
            item["file"]: results / "originals" / item["file"]
            for item in selection
        },
        {item["file"]: item["name"] for item in selection},
    )


def evaluate(archive, drawing_id, result):
    with archive.extractfile(f"dataset/targets/{drawing_id}.json") as source:
        truth = json.load(source)
    scores = compare(result["card"], truth)
    if drawing_id == "070840":
        check = result["stock_check"]
        scores["stock_conflict_correct"] = (
            check["status"] == "nominal_conflict"
            and check["stock_mm"] == 60
            and check["finished_mm"] == 88
        )
    else:
        scores["unexpected_stock_conflict"] = (
            result["stock_check"]["status"] == "nominal_conflict"
        )
    return scores


def previous_cards(args, paths, client):
    summary = args.out / "summary.json"
    if not args.resume or client is None or not summary.is_file():
        return {}
    mode = "overview" if args.overview_only else "regions"
    entries = json.loads(summary.read_text(encoding="utf-8"))
    reusable = {}
    for entry in entries:
        source = paths.get(entry["file"])
        if source is None or entry.get("error") or not entry.get("page"):
            continue
        report = args.out / f"{source.stem}.json"
        copy = args.out / "images" / source.name
        if not (report.is_file() and copy.is_file()):
            continue
        if not (args.out / entry["page"]).is_file():
            continue
        result = json.loads(report.read_text(encoding="utf-8"))
        if result.get("model") != client.model or result.get("mode") != mode:
            continue
        if bool(result.get("ocr")) != bool(args.line_ocr):
            continue
        if bool(result.get("ocr_review_requested")) != args.review_ocr:
            continue
        if ("scan_ocr" in result) != bool(args.scan_ocr):
            continue
        if (result.get("scan_reading_mode") == "qwen") != args.qwen_scan:
            continue
        if (
            (args.scan_ocr or args.qwen_scan)
            and not args.overview_only
            and not result.get("separate_scan_crops")
        ):
            continue
        if (
            (args.scan_ocr or args.qwen_scan)
            and not args.overview_only
            and client.model == MODEL
            and result.get("scan_dimension_skill_version")
            != SCAN_DIMENSION_SKILL_VERSION
        ):
            continue
        if not result.get("visual_notes"):
            continue
        if copy.read_bytes() == source.read_bytes():
            reusable[source.name] = entry
    return reusable


def run(args):
    configure_runtime(ROOT)
    use_api = not args.yolo_only and (not args.refine_from or args.review_ocr)
    client = QwenClient() if use_api else None
    ocr_model = None
    if args.line_ocr:
        from .line_ocr import LineRecognizer

        ocr_model = LineRecognizer(args.line_ocr, args.ocr_device)
    scan_readers = None
    if args.scan_ocr:
        from .scan_ocr import PaddleScanReader

        fallback_reader = (
            PaddleScanReader(args.scan_cyrillic)
            if args.scan_cyrillic
            else None
        )
        scan_readers = PaddleScanReader(args.scan_ocr), fallback_reader
    has_card = client is not None or args.refine_from is not None
    paths, test_ids = sources(args)
    results = args.yolo_root / "results"
    if args.cached_yolo:
        predictions = load_cached_predictions(results)
    else:
        weights = args.weights or (
            ROOT / "weights"
            if args.yolo_root == PREVIOUS
            else args.yolo_root / "downloads"
        )
        predictions = find_regions(
            list(paths.values()),
            weights,
            args.device,
            scan=bool(scan_readers) or args.qwen_scan,
            scene_weights=args.scan_text,
        )

    args.out.mkdir(parents=True, exist_ok=True)
    images = args.out / "images"
    images.mkdir(exist_ok=True)
    reusable = previous_cards(args, paths, client)
    archive_path = args.yolo_root / "downloads" / "dataset.tar"
    archive = (
        tarfile.open(archive_path, "r:")
        if test_ids and has_card and archive_path.is_file()
        else nullcontext(None)
    )
    entries = dict(reusable)
    with archive as ground_truth, ThreadPoolExecutor(args.jobs) as pool:
        for file in reusable:
            print(f"Лист {file} · готовая карточка", flush=True)
        pending = {
            pool.submit(
                process_file,
                path,
                predictions[file],
                QwenClient() if client else None,
                args,
                ocr_model,
                scan_readers,
            ): file
            for file, path in paths.items()
            if file not in reusable
        }
        for future in as_completed(pending):
            file = pending[future]
            path = paths[file]
            entry = {"file": file}
            try:
                drawing, result = future.result()
                if ground_truth is not None:
                    result["evaluation"] = evaluate(
                        ground_truth, test_ids[file], result
                    )
                    entry["evaluation"] = result["evaluation"]
                write_json(args.out / f"{path.stem}.json", result)
                if has_card:
                    entry["page"] = f"{path.stem}.html"
                    shutil.copyfile(path, images / file)
                    write_card(args.out / entry["page"], drawing, result)
                    entry["status"] = result["stock_check"]["message"]
                    stage = "OCR" if args.refine_from else "API"
                    seconds = result[
                        "elapsed_ocr_seconds"
                        if args.refine_from
                        else "elapsed_api_seconds"
                    ]
                    print(
                        f"Готово: {file} · {stage} {seconds:g} с", flush=True
                    )
                else:
                    count = len(predictions[file])
                    entry["status"] = f"YOLO · {count} областей"
            except (
                OSError,
                ValueError,
                RuntimeError,
                KeyError,
                requests.RequestException,
            ) as error:
                entry["error"] = True
                entry["status"] = str(error)
                print(
                    f"Ошибка на листе {file}: {error}",
                    file=sys.stderr,
                    flush=True,
                )
            entries[file] = entry
            ordered = [entries[name] for name in paths if name in entries]
            write_json(args.out / "summary.json", ordered)
            write_index(
                args.out / "index.html",
                ordered,
                "YOLO + Qwen + OCR"
                if ocr_model
                else client.model
                if client
                else "YOLO",
            )
            if entry.get("error") and entry["status"].startswith(
                ("Qwen API HTTP 401", "Qwen API HTTP 403")
            ):
                for task in pending:
                    task.cancel()
                break

    print(args.out / "index.html", flush=True)
    return int(any(entry.get("error") for entry in entries.values()))


def main():
    try:
        return run(arguments())
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
