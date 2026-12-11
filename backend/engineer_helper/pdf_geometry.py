import json
import os
from functools import lru_cache
from pathlib import Path

import requests
from PIL import Image, ImageDraw

from .prompts import function
from .qwen import QwenClient, parse_response
from .rules import OPERATION_OPTIONS
from .vision import Drawing, encode_image


SKILLS = Path(__file__).parent / "skills/pdf-geometry"
ROUTE_STAGES = {
    "blank": ["Материал", "Вид заготовки", "Размеры и запас под обработку"],
    "route": ["Исполнение", "Поверхность", "Установ и технологические базы"],
    "equipment": [
        "Габариты заготовки",
        "Установ и оснастка",
        "Паспорт станка",
    ],
    "allowance": [
        "Размер заготовки",
        "Размер после перехода",
        "Методика припуска",
    ],
    "tool": [
        "Материал и состояние",
        "Параметры перехода",
        "Каталог инструмента",
    ],
    "cutting": [
        "Длина рабочего хода",
        "Инструмент и материал",
        "Норматив режимов",
    ],
    "inspection": ["Критические размеры", "Средство и схема контроля"],
    "route_final": [
        "Согласованные установы",
        "Ресурсы",
        "Переходы и контроль",
    ],
    "time": ["Методика Тшт", "Методика Тпз", "Переходы и установ"],
}
STATUSES = {"linked", "needs_review", "excluded"}
GEOMETRY_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "inspect_pdf_region",
            "description": "Получить крупную вырезку подписи или контекст со стрелками. Ответ содержит изображение и координаты.",
            "parameters": {
                "type": "object",
                "properties": {
                    "region": {"type": "string"},
                    "scope": {"type": "string", "enum": ["label", "context"]},
                },
                "required": ["region", "scope"],
                "additionalProperties": False,
            },
        },
    },
    function(
        "operation_inputs",
        "Что подтвердить для класса операции",
        "kind",
        OPERATION_OPTIONS,
    ),
    function(
        "route_stage",
        "Исходные данные для этапа технологического ТЗ",
        "stage",
        ROUTE_STAGES,
    ),
]


@lru_cache(maxsize=1)
def geometry_skill():
    return "\n\n".join(
        (SKILLS / name).read_text(encoding="utf-8")
        for name in ("SKILL.md", "route-readiness.md")
    )


def marked_pdf_region(drawing, key, scope):
    left, top, right, bottom = drawing.regions[key]["box"]
    width, height = drawing.image.size
    pad = round(max(width, height) * 0.145) if scope == "context" else 36
    start_x, start_y = max(0, left - pad), max(0, top - pad)
    window = (
        start_x,
        start_y,
        min(width, right + pad),
        min(height, bottom + pad),
    )
    tile = drawing.image.crop(window)
    if scope == "context":
        pen = ImageDraw.Draw(tile)
        pen.rectangle(
            (
                left - start_x - 2,
                top - start_y - 2,
                right - start_x + 2,
                bottom - start_y + 2,
            ),
            outline="#bf1f60",
            width=4,
        )
    elif bottom - top > (right - left) * 1.4:
        angle = drawing.regions[key].get("angle", 0)
        if angle in (90, 270):
            tile = tile.rotate(-angle, expand=True)
    if scope == "label" and max(tile.size) < 480:
        tile = tile.resize(
            (tile.width * 3, tile.height * 3), Image.Resampling.BICUBIC
        )
    return {"region": key, "box": window}, encode_image(
        tile, max_side=1550, png=True
    )


def execute_geometry_tool(name, arguments, drawing, allowed):
    if not isinstance(arguments, dict):
        return {"error": "Проверьте аргументы."}, None
    if name == "inspect_pdf_region":
        key, scope = arguments.get("region"), arguments.get("scope")
        if (
            isinstance(key, str)
            and key in allowed
            and scope in ("label", "context")
        ):
            return marked_pdf_region(drawing, key, scope)
    if name == "operation_inputs":
        kind = arguments.get("kind")
        if isinstance(kind, str) and kind in OPERATION_OPTIONS:
            operation, equipment, checks = OPERATION_OPTIONS[kind]
            return {
                "operation": operation,
                "equipment_class": equipment,
                "check": checks,
            }, None
    if name == "route_stage":
        stage = arguments.get("stage")
        if isinstance(stage, str) and stage in ROUTE_STAGES:
            return {
                "stage": stage,
                "required_inputs": ROUTE_STAGES[stage],
            }, None
    return {"error": "Инструмент или область вне текущей проверки."}, None


def tool_messages(answer, drawing, allowed):
    messages = []
    images = []
    calls = answer.get("tool_calls") or []
    if not isinstance(calls, list) or not 1 <= len(calls) <= 4:
        return [], []
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get("id"), str):
            return [], []
        function_call = call.get("function")
        if not isinstance(function_call, dict):
            return [], []
        try:
            arguments = json.loads(function_call.get("arguments", "{}"))
        except (ValueError, TypeError):
            arguments = None
        result, image = execute_geometry_tool(
            function_call.get("name"), arguments, drawing, allowed
        )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call["id"],
                "content": json.dumps(result, ensure_ascii=False),
            }
        )
        if image:
            images.extend(
                [
                    {
                        "type": "text",
                        "text": f"Результат вырезки {result['region']}.",
                    },
                    image,
                ]
            )
    return messages, images


def proposal(value, original):
    if not isinstance(value, dict):
        return {"status": "needs_review"}
    info = {}
    for field in ("view", "feature", "evidence", "visual_reading"):
        text = value.get(field)
        if isinstance(text, str) and text.strip() and len(text.strip()) <= 500:
            info[field] = text.strip()
    status = value.get("status")
    if (
        not isinstance(status, str)
        or status not in STATUSES
        or (
            status == "linked"
            and not all(
                info.get(field) for field in ("view", "feature", "evidence")
            )
        )
    ):
        status = "needs_review"
    if original["text_status"] == "extracted":
        info.pop("visual_reading", None)
    questions = value.get("questions")
    if isinstance(questions, list):
        info["questions"] = [
            item.strip()
            for item in questions
            if isinstance(item, str) and 0 < len(item.strip()) <= 350
        ][:3]
    return {"status": status, **info}


def review_pdf_geometry(raster, native, selected, client=None):
    if client is None:
        client = QwenClient()
        client.model = os.getenv("QWEN_PDF_MODEL") or client.model
    drawing = Drawing(raster, [], scan=True)
    drawing.regions.update(native["regions"])
    records = {item["region"]: item for item in native["card"]["dimensions"]}
    if (
        not selected
        or len(selected) > 6
        or not set(selected).issubset(records)
    ):
        raise ValueError(
            "Выберите от одной до шести областей текстового слоя."
        )
    reviews = {}
    errors = []
    tools_used = []
    for start in range(0, len(selected), 3):
        batch = selected[start : start + 3]
        values, called, failures = review_with_retry(
            client, drawing, records, batch
        )
        reviews.update(
            {key: proposal(values.get(key), records[key]) for key in batch}
        )
        tools_used.extend(called)
        errors.extend(failures)
    return {
        "model": client.model,
        "tools_used": tools_used,
        "associations": reviews,
        "errors": errors,
    }


def review_with_retry(client, drawing, records, batch):
    try:
        values, called = review_batch(client, drawing, records, batch)
    except (RuntimeError, requests.RequestException) as error:
        recoverable = str(error) in {
            "Ответ Qwen прерван по лимиту токенов",
            "Qwen не вернула карточку привязок.",
        }
        if not recoverable or len(batch) == 1:
            return {}, [], [{"regions": batch, "message": str(error)}]
        values, called, errors = {}, [], []
        for key in batch:
            result, tools, failures = review_with_retry(
                client, drawing, records, [key]
            )
            values.update(result)
            called.extend(tools)
            errors.extend(failures)
        return values, called, errors
    return values, called, []


def review_batch(client, drawing, records, selected):
    parts = drawing.image_parts("sheet")
    for key in selected:
        item = records[key]
        parts.append(
            {
                "type": "text",
                "text": f"{key}: {item['raw']} · {item['text_status']}",
            }
        )
        parts.append(marked_pdf_region(drawing, key, "context")[1])
        if item["text_status"] == "needs_review":
            parts.append(marked_pdf_region(drawing, key, "label")[1])
    messages = [
        {"role": "system", "content": geometry_skill()},
        {"role": "user", "content": parts},
    ]
    reasoning = os.getenv("QWEN_PDF_REASONING_EFFORT") or None
    token_limit = 3800
    tools_used = []
    try:
        answer = client.complete(
            messages,
            allow_tools=True,
            tool_specs=GEOMETRY_TOOLS,
            max_tokens=token_limit,
            reasoning_effort=reasoning,
            json_object=True,
        )
    except RuntimeError as error:
        if "Qwen API HTTP 400." not in str(error):
            raise
        answer = client.complete(
            messages, max_tokens=token_limit, reasoning_effort=reasoning
        )
    if answer.get("tool_calls"):
        results, images = tool_messages(answer, drawing, set(selected))
        if results:
            tools_used = [
                item["function"].get("name") for item in answer["tool_calls"]
            ]
            messages.append(
                {
                    "role": "assistant",
                    "content": answer.get("content"),
                    "tool_calls": answer["tool_calls"],
                }
            )
            messages.extend(results)
            messages.append(
                {
                    "role": "user",
                    "content": [
                        *images,
                        {
                            "type": "text",
                            "text": "Верни итоговый JSON по выбранным ID.",
                        },
                    ],
                }
            )
            answer = client.complete(
                messages,
                max_tokens=token_limit,
                reasoning_effort=reasoning,
                json_object=True,
            )
    try:
        values = parse_response(answer.get("content") or "")
    except ValueError:
        values = None
    if not isinstance(values, dict):
        raise RuntimeError("Qwen не вернула карточку привязок.")
    return values, tools_used
