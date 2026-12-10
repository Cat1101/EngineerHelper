import json
import os
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import requests

from .grouped_callouts import propose_lines
from .qwen import (
    MODEL,
    SCAN_DIMENSION_SKILL_VERSION,
    QwenClient,
    load_environment,
)
from .rules import machine_hints, round_stock_check
from .vision import TASK_SIZES, Drawing, detect


@dataclass(frozen=True)
class ProcessingOptions:
    qwen_scan: bool = True
    overview_only: bool = False
    refine_from: Path | None = None
    review_ocr: bool = False
    grouped_callouts: bool = False


def configure_runtime(root, env_file=None):
    load_environment(env_file or root / ".env")
    os.environ.setdefault(
        "YOLO_CONFIG_DIR", str(root / ".local" / "ultralytics")
    )
    os.environ.setdefault("YOLO_AUTOINSTALL", "false")


def find_regions(paths, weights, device, *, scan=False, scene_weights=None):
    required_weights = [weights / f"{task}.pt" for task in TASK_SIZES]
    if scene_weights is not None:
        required_weights.append(scene_weights)
    missing = [str(path) for path in required_weights if not path.is_file()]
    if missing:
        raise FileNotFoundError("Отсутствуют веса YOLO: " + ", ".join(missing))
    predictions = detect(paths, weights, device)
    if not scan:
        return predictions

    from .scan_ocr import add_scan_regions, tiled_text

    extras = tiled_text(paths, weights / "text.pt", device, scene_weights)
    return {
        name: add_scan_regions(regions, extras[name])
        for name, regions in predictions.items()
    }


def analyze_image(
    path, weights, device, scene_weights=None, *, grouped_callouts=False
):
    client = QwenClient()
    predictions = find_regions(
        [path], weights, device, scan=True, scene_weights=scene_weights
    )
    return process_file(
        path,
        predictions[path.name],
        client,
        ProcessingOptions(grouped_callouts=grouped_callouts),
        None,
        None,
    )


def process_file(path, source_regions, client, args, ocr_model, scan_readers):
    print(f"Лист {path.name}", flush=True)
    scan_mode = bool(scan_readers) or args.qwen_scan
    if (
        args.qwen_scan
        and getattr(args, "grouped_callouts", False)
        and client is not None
    ):
        source_regions = [*source_regions, *propose_lines(source_regions)]
    drawing = Drawing(path, source_regions, scan=scan_mode)
    scan_regions = None
    scan_values = None
    result = {
        "file": path.name,
        "size": drawing.image.size,
        "regions": drawing.regions,
    }
    if scan_readers:
        from .scan_ocr import (
            dimensions_for_card,
            read_scan_dimensions,
        )

        scan_values = read_scan_dimensions(drawing, *scan_readers)
        result["scan_ocr"] = scan_values
        result["scan_dimensions"] = dimensions_for_card(
            drawing, scan_values, []
        )
        result["scan_review"] = [
            {"region": region, **stack}
            for region, value in scan_values.items()
            if (stack := value.get("stack"))
            and not stack.get("raw")
            and (stack["upper"] or stack["lower"])
        ]
    if scan_mode and client is not None and not args.overview_only:
        from .machining_annotations import add_tolerance_frames
        from .scan_ocr import measurement_scan_regions

        add_tolerance_frames(drawing)
        scan_regions = [
            region["id"]
            for region in measurement_scan_regions(drawing, scan_values)
        ]
        result["scan_candidate_regions"] = scan_regions
        result["scan_reading_mode"] = (
            "qwen" if args.qwen_scan else "paddle_qwen"
        )
    if args.refine_from:
        previous = json.loads(
            (args.refine_from / f"{path.stem}.json").read_text(
                encoding="utf-8"
            )
        )
        if (
            previous["regions"] != drawing.regions
            or (args.refine_from / "images" / path.name).read_bytes()
            != path.read_bytes()
        ):
            raise ValueError(
                f"Изображение или области YOLO изменились для {path.name}"
            )
        for field in (
            "model",
            "mode",
            "elapsed_api_seconds",
            "tool_calls",
            "visual_notes",
        ):
            result[field] = previous[field]
        card = previous.get("qwen_card", previous["card"])
    elif client is not None:
        begin = perf_counter()
        card, tool_calls, visual_notes = client.analyze(
            drawing,
            overview_only=args.overview_only,
            scan_regions=scan_regions,
        )
        if scan_mode:
            result["separate_scan_crops"] = scan_regions is not None
        if scan_regions is not None and client.model == MODEL:
            result["scan_dimension_skill"] = "qwen-scan-dimensions"
            result["scan_dimension_skill_version"] = (
                SCAN_DIMENSION_SKILL_VERSION
            )
        if scan_regions is not None:
            for stack in result.get("scan_review", []):
                if (
                    stack["upper"]
                    and stack["lower"]
                    and stack["nominal_needs_review"]
                ):
                    try:
                        reading = client.read_scan_stack(
                            drawing, stack["region"]
                        )
                    except (RuntimeError, requests.RequestException) as error:
                        stack["qwen_error"] = str(error)
                        continue
                    stack["qwen"] = reading
                    stack["qwen_deviations_agree"] = all(
                        reading.get(field, "").replace(".", ",")
                        == stack[field].replace(".", ",")
                        for field in ("upper", "lower")
                    )
        result.update(
            model=client.model,
            mode="overview" if args.overview_only else "regions",
            elapsed_api_seconds=round(perf_counter() - begin, 2),
            tool_calls=tool_calls,
            visual_notes=visual_notes,
        )
    else:
        return drawing, result
    if ocr_model:
        from .ocr_refinement import refine_card

        begin = perf_counter()
        result["qwen_card"] = card
        card, trace = refine_card(
            card,
            drawing,
            ocr_model,
            notes=result.get("visual_notes", ""),
            reviewer=client if args.review_ocr else None,
        )
        result["ocr"] = trace
        result["ocr_review_requested"] = args.review_ocr
        result["elapsed_ocr_seconds"] = round(perf_counter() - begin, 3)
    if scan_readers:
        if "qwen_card" not in result:
            result["qwen_card"] = {**card, "review": list(card["review"])}
        card["dimensions"] = dimensions_for_card(
            drawing,
            scan_values,
            card["dimensions"],
            prefer_qwen=scan_regions is not None,
            excluded={
                item["region"] for item in card.get("geometric_tolerances", [])
            },
        )
    stock_check = round_stock_check(card)
    result.update(
        card=card,
        stock_check=stock_check,
        machine_hints=machine_hints(card, stock_check, drawing.regions),
    )
    return drawing, result
