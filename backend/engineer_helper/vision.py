import base64
import gc
import json
from io import BytesIO
from pathlib import Path

from PIL import Image


TASK_SIZES = {"layout": 1280, "text": 1536, "arrows": 1280, "symbols": 1280}
OVERVIEW_CLASSES = {
    "title_block",
    "technical_requirements",
    "specification",
    "view_view",
    "view_section",
    "view_detail",
    "view_flat_pattern",
    "view_isometric",
}


def load_cached_predictions(results):
    by_file = {}
    for task in TASK_SIZES:
        path = results / f"results-{task}.json"
        for drawing in json.loads(path.read_text(encoding="utf-8"))[
            "drawings"
        ]:
            regions = by_file.setdefault(drawing["file"], [])
            predictions = [item["prediction"] for item in drawing["matched"]]
            predictions.extend(drawing["extra"])
            regions.extend(
                {**prediction, "task": task} for prediction in predictions
            )
    return by_file


def detect(files, weights, device):
    import torch
    from ultralytics import YOLO

    by_file = {path.name: [] for path in files}
    for task, size in TASK_SIZES.items():
        print(f"YOLO · {task}", flush=True)
        model = YOLO(weights / f"{task}.pt")
        sources = [str(path) for path in files]
        for result in model.predict(
            sources,
            imgsz=size,
            conf=0.25,
            max_det=3000,
            batch=1,
            device=device,
            stream=True,
            verbose=False,
        ):
            predictions = by_file[Path(result.path).name]
            for (
                x1,
                y1,
                x2,
                y2,
                score,
                label,
            ) in result.boxes.data.cpu().tolist():
                predictions.append(
                    {
                        "task": task,
                        "class": result.names[int(label)],
                        "confidence": score,
                        "box": [x1, y1, x2, y2],
                    }
                )
        del model, result
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    return by_file


def encode_image(image, *, max_side=1800, png=False):
    image = image.copy()
    image.thumbnail((max_side, max_side))
    buffer = BytesIO()
    if png:
        image.save(buffer, format="PNG")
    else:
        image.save(buffer, format="JPEG", quality=94, subsampling=0)
    data = base64.b64encode(buffer.getvalue()).decode("ascii")
    image_format = "png" if png else "jpeg"
    return {
        "type": "image_url",
        "image_url": {
            "url": f"data:image/{image_format};base64,{data}",
            "detail": "high",
        },
    }


class Drawing:
    def __init__(self, path, predictions, *, scan=False):
        self.path = path
        self.scan = scan
        with Image.open(path) as image:
            self.image = image.convert("RGB")
        self.regions = {
            "sheet": {
                "id": "sheet",
                "class": "sheet",
                "box": [0, 0, *self.image.size],
            },
        }
        for number, item in enumerate(predictions, 1):
            region_id = f"r{number}"
            self.regions[region_id] = {**item, "id": region_id}

    def crop(self, region_id):
        region = self.regions[region_id]
        x1, y1, x2, y2 = region["box"]
        width, height = self.image.size
        if region["class"].startswith("view_"):
            pad = max(55, round((y2 - y1) * 0.6))
        else:
            pad = 12
        return self.image.crop(
            (
                max(0, int(x1) - pad),
                max(0, int(y1) - pad),
                min(width, round(x2) + pad),
                min(height, round(y2) + pad),
            )
        )

    def image_parts(self, region_id, *, enlarge=False):
        image = self.crop(region_id)
        if enlarge:
            if is_vertical(self.regions[region_id]["box"]):
                image = image.transpose(Image.Transpose.ROTATE_270)
            scale = min(4, 1800 / max(image.size))
            if scale > 1:
                image = image.resize(
                    (round(image.width * scale), round(image.height * scale)),
                    Image.Resampling.BICUBIC,
                )
        overview = region_id == "sheet"
        return [
            {
                "type": "text",
                "text": f"Фрагмент {region_id} ({self.regions[region_id]['class']})",
            },
            encode_image(
                image,
                max_side=3200 if self.scan and overview else 1800,
                png=self.scan and not overview,
            ),
        ]

    def initial_parts(self):
        parts = self.image_parts("sheet")
        overviews = [
            item
            for item in self.regions.values()
            if item["class"] in OVERVIEW_CLASSES
        ]
        overviews.sort(
            key=lambda item: (
                item["class"] not in {"title_block", "technical_requirements"},
                -item["confidence"],
            )
        )
        for region in overviews[:6]:
            parts.extend(self.image_parts(region["id"]))
        return parts

    def region_index(self):
        lines = []
        for item in self.regions.values():
            if item.get("task") == "arrows":
                continue
            coords = ",".join(str(round(value)) for value in item["box"])
            lines.append(f"{item['id']} {item['class']} {coords}")
        return "\n".join(lines)

    def dimension_strips(self):
        regions = [
            item
            for item in self.regions.values()
            if item["class"] == "dimension"
        ]
        views = [
            item
            for item in self.regions.values()
            if item["class"] in {"view_view", "view_section", "view_detail"}
        ]
        for vertical in (True, False):
            selected = [
                item
                for item in regions
                if is_vertical(item["box"]) == vertical
            ]
            if vertical:
                selected.sort(
                    key=lambda item: (
                        view_position(item["box"], views),
                        item["box"][0],
                    )
                )
            else:
                selected.sort(
                    key=lambda item: (
                        round(item["box"][1] / 65),
                        item["box"][0],
                    )
                )
            for start in range(0, min(len(selected), 60), 5):
                group = selected[start : start + 5]
                strip = Image.new("RGB", (270 * len(group), 145), "white")
                for index, region in enumerate(group):
                    left, top, right, bottom = region["box"]
                    piece = self.image.crop(
                        (
                            int(left) - 1,
                            int(top) - 1,
                            round(right) + 1,
                            round(bottom) + 1,
                        )
                    )
                    if vertical:
                        piece = piece.transpose(Image.Transpose.ROTATE_270)
                    piece = piece.resize(
                        (piece.width * 6, piece.height * 6),
                        Image.Resampling.BICUBIC,
                    )
                    piece.thumbnail((254, 123))
                    strip.paste(
                        piece,
                        (
                            270 * index + (270 - piece.width) // 2,
                            (145 - piece.height) // 2,
                        ),
                    )
                yield group, strip


def is_vertical(box):
    left, top, right, bottom = box
    return bottom - top > (right - left) * 1.25


def view_position(box, views):
    left, top, right, bottom = box
    x, y = (left + right) / 2, (top + bottom) / 2
    for index, view in enumerate(views):
        vx1, vy1, vx2, vy2 = view["box"]
        if vx1 < x < vx2 and vy1 < y < vy2:
            return index
    return len(views)
