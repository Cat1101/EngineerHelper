import json
import os
import re
from threading import Lock
from time import sleep

import requests

from .prompts import SYSTEM_PROMPT, VISUAL_PROMPT, function
from .rules import OPERATION_OPTIONS
from .vision import encode_image, is_vertical, view_position


MODEL = "qwen/qwen3-vl-8b-instruct"
SCAN_DIMENSION_SKILL_VERSION = 8
BASE_URL = "https://polza.ai/api/v1"
API_LOCK = Lock()
TITLE_FIELDS = (
    "name",
    "designation",
    "material_grade",
    "material_standard",
    "scale",
    "mass",
)
STAMP_FIELDS = {
    "название": "name",
    "обозначение": "designation",
    "масса": "mass",
    "масштаб": "scale",
}
DIAMETER_SYMBOLS = str.maketrans(
    {"φ": "⌀", "ϕ": "⌀", "Ø": "⌀", "ø": "⌀", "∅": "⌀"}
)
TOOLS = [
    function(
        "inspect_region",
        "Получить изображение области чертежа по ID YOLO.",
        "region",
    ),
    function(
        "operation_reference",
        "Проверить классы оборудования и условия для операции.",
        "kind",
        OPERATION_OPTIONS,
    ),
]


def object_schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def card_schema():
    text = {"type": "string"}
    field = {"raw": text, "region": text}
    nullable = ["object", "null"]
    stock = object_schema(
        {
            **field,
            "form": {
                "enum": [
                    "round",
                    "sheet",
                    "strip",
                    "casting",
                    "other",
                    "unknown",
                ]
            },
        }
    ) | {"type": nullable}
    dimensions = object_schema(
        {
            **field,
            "feature": text,
            "kind": {
                "enum": [
                    "external_diameter",
                    "hole_diameter",
                    "size",
                    "angle",
                    "other",
                ]
            },
        }
    )
    operations = object_schema(
        {
            "kind": {"enum": list(OPERATION_OPTIONS)},
            "reason": text,
            "region": text,
        }
    )
    schema = object_schema(
        {
            "document_type": {
                "enum": ["part_drawing", "assembly_drawing", "unknown"]
            },
            "title": object_schema(
                {
                    name: object_schema(field) | {"type": nullable}
                    for name in TITLE_FIELDS
                }
            ),
            "stock": stock,
            "dimensions": {"type": "array", "items": dimensions},
            "requirements": {"type": "array", "items": object_schema(field)},
            "operations": {"type": "array", "items": operations},
            "review": {"type": "array", "items": text},
        }
    )
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "eskd_card",
            "strict": True,
            "schema": schema,
        },
    }


def load_environment(path):
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.partition("=")
        name = name.strip()
        if separator and name.startswith("QWEN_"):
            os.environ.setdefault(name, value.strip().strip("\"'"))


def parse_response(content):
    text = content.strip()
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.I)
    return json.loads(match[1] if match else text)


def evidence(value, regions, field, allow_unlinked):
    if not isinstance(value, dict) or not isinstance(value.get("raw"), str):
        raise ValueError(f"Ожидалось поле raw в {field}")
    region = value.get("region")
    linked = region in regions or (allow_unlinked and region == "")
    if not linked or not value["raw"].strip():
        raise ValueError(f"Пустое значение или неизвестная область в {field}")


def validate(card, regions, *, allow_unlinked=False):
    if not isinstance(card, dict):
        raise ValueError("Карточка должна быть объектом JSON")
    if card["document_type"] not in (
        "part_drawing",
        "assembly_drawing",
        "unknown",
    ):
        raise ValueError("Неизвестный вид документа")
    for name in TITLE_FIELDS:
        item = card["title"][name]
        if item is not None:
            evidence(item, regions, name, allow_unlinked)
    stock = card["stock"]
    if stock is not None:
        evidence(stock, regions, "stock", allow_unlinked)
        if stock["form"] not in (
            "round",
            "sheet",
            "strip",
            "casting",
            "other",
            "unknown",
        ):
            raise ValueError("Неизвестная форма заготовки")
    for name in ("dimensions", "requirements", "operations", "review"):
        if not isinstance(card[name], list):
            raise ValueError(f"{name} должен быть списком")
    for item in card["dimensions"]:
        evidence(item, regions, "dimensions", allow_unlinked)
        if item["kind"] not in (
            "external_diameter",
            "hole_diameter",
            "size",
            "angle",
            "other",
        ):
            raise ValueError("Неизвестный вид размера")
        if not isinstance(item["feature"], str):
            raise ValueError("Ожидалось описание элемента для размера")
    for item in card["requirements"]:
        evidence(item, regions, "requirements", allow_unlinked)
    for item in card["operations"]:
        if item["kind"] not in OPERATION_OPTIONS:
            raise ValueError("Неизвестная операция")
        if item["region"] not in regions or not isinstance(
            item["reason"], str
        ):
            raise ValueError(
                "Ожидалось обоснование операции с привязкой к листу"
            )
    if not all(isinstance(item, str) for item in card["review"]):
        raise ValueError("Ожидался список текстовых замечаний")
    return card


def run_tool(name, arguments, drawing):
    if name == "inspect_region" and arguments.get("region") in drawing.regions:
        region_id = arguments["region"]
        return {"region": drawing.regions[region_id]}, drawing.image_parts(
            region_id
        )
    if (
        name == "operation_reference"
        and arguments.get("kind") in OPERATION_OPTIONS
    ):
        operation, candidate, checks = OPERATION_OPTIONS[arguments["kind"]]
        return {
            "operation": operation,
            "candidate": candidate,
            "checks": checks,
        }, []
    return {"error": "Неизвестный инструмент или неверные аргументы"}, []


class TruncatedResponse(RuntimeError):
    """A structured response reached the provider's output token limit."""


class QwenClient:
    def __init__(self):
        api_key = os.getenv("QWEN_API_KEY", "").strip()
        if not api_key:
            raise ValueError(
                "Укажите QWEN_API_KEY в окружении или в .env проекта"
            )
        self.url = (
            os.getenv("QWEN_BASE_URL", BASE_URL).rstrip("/")
            + "/chat/completions"
        )
        self.model = os.getenv("QWEN_MODEL", MODEL)
        self.native = os.getenv("QWEN_TOOL_MODE", "native") == "native"
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {api_key}"

    def post(self, payload):
        read_timeout = int(os.getenv("QWEN_READ_TIMEOUT", "240"))
        if not 1 <= read_timeout <= 900:
            raise ValueError(
                "QWEN_READ_TIMEOUT должен быть от 1 до 900 секунд"
            )
        with API_LOCK:
            for attempt in range(4):
                response = self.session.post(
                    self.url, json=payload, timeout=(15, read_timeout)
                )
                if (
                    response.status_code not in (429, 502, 503, 504)
                    or attempt == 3
                ):
                    return response
                wait = response.headers.get("Retry-After", "")
                seconds = (
                    min(int(wait), 45) if wait.isdecimal() else 5 * 2**attempt
                )
                print(
                    f"Qwen API HTTP {response.status_code}, повтор через {seconds} с",
                    flush=True,
                )
                sleep(seconds)

    def complete(
        self,
        messages,
        allow_tools=False,
        structured=False,
        max_tokens=6500,
        *,
        tool_specs=None,
        reasoning_effort=None,
        json_object=False,
    ):
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": max_tokens,
        }
        if allow_tools and self.native:
            payload.update(
                tools=TOOLS if tool_specs is None else tool_specs,
                tool_choice="auto",
            )
        if reasoning_effort:
            payload["reasoning"] = {"effort": reasoning_effort}
        if structured:
            payload["response_format"] = card_schema()
        elif json_object:
            payload["response_format"] = {"type": "json_object"}
        response = self.post(payload)
        if structured and response.status_code in (400, 422):
            payload["response_format"] = {"type": "json_object"}
            response = self.post(payload)
        if structured and response.status_code in (400, 422):
            del payload["response_format"]
            response = self.post(payload)
        if not response.ok:
            message = (
                "Проверьте ключ и разрешения"
                if response.status_code in (401, 403)
                else "Проверьте доступность модели и параметры API"
            )
            if response.status_code == 400 and allow_tools and self.native:
                message += "; для проверки совместимости можно задать QWEN_TOOL_MODE=prompt"
            raise RuntimeError(
                f"Qwen API HTTP {response.status_code}. {message}."
            )
        parsed = response.json()
        self.last_usage = parsed.get("usage")
        choices = parsed.get("choices") or []
        if not choices:
            raise RuntimeError("Qwen API вернул ответ без choices")
        choice = choices[0]
        if choice.get("finish_reason") == "length" and (
            structured or json_object
        ):
            raise TruncatedResponse("Ответ Qwen прерван по лимиту токенов")
        return choice["message"]

    def read_image(self, image, question, max_tokens, *, png=False):
        parts = [
            {"type": "text", "text": question},
            encode_image(image, png=png),
        ]
        answer = self.complete(
            [{"role": "user", "content": parts}], max_tokens=max_tokens
        )
        return (answer.get("content") or "").strip()

    def read_stamp(self, drawing):
        title_block = next(
            (
                region
                for region in drawing.regions.values()
                if region["class"] == "title_block"
            ),
            None,
        )
        if title_block is None:
            return {}, None
        region = title_block["id"]
        question = (
            "Дословно скопируй из штампа поля. Ответ строками: Название=..., "
            "Обозначение=..., Заготовка=..., Материал=..., Масса=..., Масштаб=... . "
            "В заготовке сохрани слова Круг, Лист, Полоса или Отливка и ГОСТ. "
            "В материале сохрани марку и ГОСТ. Пустое поле оставь пустым."
        )
        raw = self.read_image(
            drawing.crop(region), question, 500, png=drawing.scan
        )
        lines = {}
        for line in raw.splitlines():
            key, separator, value = line.partition("=")
            value = value.strip().strip("`* ")
            if separator and value and value not in {"—", "-", "нет", "null"}:
                lines[key.strip().strip("* ").lower()] = value
        title = {
            STAMP_FIELDS[key]: {"raw": value, "region": region}
            for key, value in lines.items()
            if key in STAMP_FIELDS
        }
        if "scale" in title and not re.fullmatch(
            r"\d+(?:[,.]\d+)?\s*:\s*\d+(?:[,.]\d+)?", title["scale"]["raw"]
        ):
            del title["scale"]
        material = re.fullmatch(
            r"(.+?)\s+(ГОСТ\s+.+)", lines.get("материал", ""), re.I
        )
        if material:
            title["material_grade"] = {"raw": material[1], "region": region}
            title["material_standard"] = {"raw": material[2], "region": region}
        stock_text = lines.get("заготовка", "")
        if re.fullmatch(r"Отливка\b.*", stock_text, re.IGNORECASE):
            return title, {
                "raw": stock_text,
                "region": region,
                "form": "casting",
            }
        stock = re.fullmatch(r"(Круг|Лист|Полоса)\s+(.+)", stock_text, re.I)
        if stock:
            forms = {"круг": "round", "лист": "sheet", "полоса": "strip"}
            return title, {
                "raw": stock[2],
                "region": region,
                "form": forms[stock[1].lower()],
            }
        return title, None

    def read_dimensions(self, drawing):
        readings = {}
        question = (
            "Дословно перепиши размерные надписи с изображения слева направо. "
            "Возвращай только надписи через точку с запятой. Обязательно сохрани "
            "символ диаметра и буквы допуска. Неразборчивую надпись замени на ?."
        )
        for regions, image in drawing.dimension_strips():
            answer = self.read_image(image, question, 220)
            values = [
                value.strip().translate(DIAMETER_SYMBOLS)
                for value in answer.strip("` ").rstrip(";").split(";")
            ]
            if len(values) != len(regions):
                continue
            for region, value in zip(regions, values):
                if re.fullmatch(
                    r"[⌀\dRrMm±+−\-][⌀\w\d±+−\-.,°×xХх*/ :()]{0,34}", value
                ) and any(ch.isdigit() for ch in value):
                    readings[region["id"]] = value
        return readings

    def read_scan_crops(self, drawing, regions):
        if self.model == MODEL:
            from .qwen_scan_skill import read_scan_dimensions

            return read_scan_dimensions(self, drawing, regions)

        from .scan_ocr import SCAN_NUMBER, normalize_scan_diameter

        readings = {}
        prompt = (
            "Первое изображение — чертёж целиком для контекста. Затем "
            "идут отдельные вырезки. Прочитай только размерную подпись "
            "в центре каждой вырезки. Верни один JSON-объект: ключ — ID "
            "вырезки, значение — подпись дословно или null. Сохрани знак "
            "диаметра, запятую, буквы и знаки отклонений. Если отклонения "
            "стоят в две строки, запиши оба числа со знаками через / "
            "в порядке сверху вниз, после номинала. Сохрани скобки."
        )
        overview = drawing.image_parts("sheet")
        for start in range(0, len(regions), 5):
            batch = regions[start : start + 5]
            parts = [{"type": "text", "text": prompt}, *overview]
            for region in batch:
                parts.extend(drawing.image_parts(region, enlarge=True))
            answer = self.complete(
                [{"role": "user", "content": parts}], max_tokens=650
            )
            try:
                values = parse_response(answer.get("content") or "")
            except ValueError:
                continue
            if not isinstance(values, dict):
                continue
            for region in batch:
                raw = values.get(region)
                if isinstance(raw, str):
                    raw = normalize_scan_diameter(raw.strip())
                    if SCAN_NUMBER.fullmatch(raw):
                        readings[region] = raw
        return readings

    def read_scan_stack(self, drawing, region):
        from .scan_ocr import BASE_NUMBER, DEVIATION, normalize_scan_diameter

        prompt = (
            "Первое изображение — чертёж целиком для контекста. Второе — "
            "одна увеличенная подпись. Прочитай только центральную подпись. "
            "В трёх отдельных полях JSON верни nominal, upper и lower. "
            "В nominal перепиши число с буквами и знаком диаметра, без "
            "отклонений и скобок. В upper перепиши верхнюю строку, "
            "в lower нижнюю. Для каждого отклонения сохрани видимые знак "
            "и десятичные разряды. Проверь обе строки глазами. Если поле "
            "неразборчиво, верни null. Все прочитанные значения — строки."
        )
        parts = [
            {"type": "text", "text": prompt},
            *drawing.image_parts("sheet"),
            *drawing.image_parts(region, enlarge=True),
        ]
        answer = self.complete(
            [{"role": "user", "content": parts}], max_tokens=260
        )
        try:
            values = parse_response(answer.get("content") or "")
        except ValueError:
            return {}
        if not isinstance(values, dict):
            return {}
        reading = {}
        nominal = values.get("nominal")
        if isinstance(nominal, str):
            nominal = normalize_scan_diameter(nominal.strip())
            if BASE_NUMBER.fullmatch(nominal):
                reading["nominal"] = nominal
        for field in ("upper", "lower"):
            raw = values.get(field)
            if isinstance(raw, str):
                raw = normalize_scan_diameter(raw.strip())
                raw = raw.replace("−", "-").replace("–", "-")
                nominal = reading.get("nominal")
                if nominal and raw.startswith(nominal):
                    raw = raw[len(nominal) :].strip()
                    if raw.startswith("(") and raw.endswith(")"):
                        raw = raw[1:-1].strip()
                if raw.startswith(("+", "-")) and DEVIATION.fullmatch(raw):
                    reading[field] = raw
        return reading

    def fallback_card(self, drawing, notes, title, stock, readings, error):
        view = next(
            (
                item
                for item in drawing.regions.values()
                if item["class"] == "view_view"
            ),
            None,
        )
        label = title.get("name", {}).get("raw", "").casefold()
        shaft = label in {"ось", "вал"} and stock and stock["form"] == "round"
        dimensions = []
        for region, value in readings.items():
            box = drawing.regions[region]["box"]
            external = (
                shaft
                and view
                and is_vertical(box)
                and view_position(box, [view]) == 0
                and value.startswith("⌀")
            )
            kind = "external_diameter" if external else "size"
            feature = (
                "Наружный диаметр на главном виде оси/вала"
                if external
                else "Размер по вырезке"
            )
            dimensions.append(
                {
                    "raw": value,
                    "region": region,
                    "feature": feature,
                    "kind": kind,
                }
            )
        operations = []
        if shaft and view:
            operations.append(
                {
                    "kind": "turning",
                    "reason": "Наружные ступени круглой детали",
                    "region": view["id"],
                }
            )
            if re.search(r"\bпаз\b", notes, re.I):
                operations.append(
                    {
                        "kind": "milling",
                        "reason": "Паз, указанный на виде или сечении",
                        "region": view["id"],
                    }
                )
        review = [
            f"Использованы прочитанные вырезки. Разбор связей модели требует проверки ({error})."
        ]
        return {
            "document_type": "part_drawing" if shaft or stock else "unknown",
            "title": dict.fromkeys(TITLE_FIELDS) | title,
            "stock": stock,
            "dimensions": dimensions,
            "requirements": [],
            "operations": operations,
            "review": review,
        }

    def reconcile_round_shaft(self, card, drawing, readings):
        name = (card["title"].get("name") or {}).get("raw", "").casefold()
        stock = card.get("stock") or {}
        if name not in {"ось", "вал"} or stock.get("form") != "round":
            return
        view = next(
            (
                region
                for region in drawing.regions.values()
                if region["class"] == "view_view"
            ),
            None,
        )
        if view is None:
            return
        diameter_regions = {}
        for region, value in readings.items():
            box = drawing.regions[region]["box"]
            if (
                value.startswith("⌀")
                and is_vertical(box)
                and view_position(box, [view]) == 0
            ):
                diameter_regions[region] = value
        if len(diameter_regions) < 2:
            return
        card["document_type"] = "part_drawing"
        card["dimensions"] = [
            dim
            for dim in card["dimensions"]
            if dim["region"] not in diameter_regions
            and not (
                dim["region"] == view["id"]
                and dim["kind"] == "external_diameter"
            )
        ]
        card["dimensions"].extend(
            {
                "raw": raw,
                "region": region,
                "kind": "external_diameter",
                "feature": "Наружный диаметр на главном виде оси/вала",
            }
            for region, raw in diameter_regions.items()
        )

    def visual_notes(self, drawing, overview_only):
        parts = (
            drawing.image_parts("sheet")
            if overview_only
            else drawing.initial_parts()
        )
        messages = [
            {"role": "system", "content": VISUAL_PROMPT},
            {"role": "user", "content": parts},
        ]
        history = []
        use_tools = not overview_only and self.native
        message = self.complete(
            messages, allow_tools=use_tools, max_tokens=2600
        )
        calls = message.get("tool_calls") or []
        if calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": message.get("content"),
                    "tool_calls": calls,
                }
            )
            images = []
            for call in calls:
                name = call["function"]["name"]
                try:
                    arguments = json.loads(call["function"]["arguments"])
                    result, frames = run_tool(name, arguments, drawing)
                except (ValueError, TypeError, AttributeError):
                    result, frames = {"error": "Неверные аргументы"}, []
                history.append(name)
                if len(images) < 6:
                    images.extend(frames)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
            messages.append(
                {
                    "role": "user",
                    "content": [
                        *images,
                        {
                            "type": "text",
                            "text": "Теперь перепиши прочитанное с листа обычным текстом по группам областей.",
                        },
                    ],
                }
            )
            message = self.complete(messages, max_tokens=2600)
        notes = message.get("content") or ""
        if not notes.strip():
            raise ValueError("Qwen не вернула текст разбора изображений")
        return notes, history

    def analyze(self, drawing, overview_only=False, *, scan_regions=None):
        focus_title = {}
        focus_stock = None
        focus_dimensions = {}
        gear = None
        roles = {}
        annotations = {}
        if not overview_only:
            focus_title, focus_stock = self.read_stamp(drawing)
            if scan_regions is None:
                focus_dimensions = self.read_dimensions(drawing)
            else:
                focus_dimensions = self.read_scan_crops(drawing, scan_regions)
                from .scan_card_skill import read_features, read_gear_table
                from .machining_annotations import read_annotations

                gear = read_gear_table(self, drawing)
                name = (focus_title.get("name") or {}).get("raw")
                roles = read_features(self, drawing, focus_dimensions, name)
                annotations = read_annotations(self, drawing)
        notes, history = self.visual_notes(drawing, overview_only)
        focus = json.dumps(
            {
                "title": focus_title,
                "stock": focus_stock,
                "dimensions": focus_dimensions,
                **(
                    {"roles": roles, "gear_table": gear}
                    if scan_regions is not None
                    else {}
                ),
            },
            ensure_ascii=False,
        )
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "Собери JSON-карточку из результатов чтения ниже. Заполни все "
                    "извлечённые поля, сохрани точные обозначения. Для группы "
                    "можно использовать общий region. Координаты есть у программы, "
                    "требуется только соответствующий ID. Ниже есть отдельное чтение "
                    "увеличенных вырезок. При расхождении дословные числа и допуски бери "
                    "из вырезок. По общему виду классифицируй каждую надпись. Наружные "
                    "ступени оси имеют класс external_diameter. Не предлагай сверление "
                    "без явно прочитанного отверстия.\n\nВырезки:\n"
                    + focus
                    + "\n\nОбщий разбор:\n"
                    + notes
                    + "\n\nДоступные области (ID, класс, координаты):\n"
                    + drawing.region_index()
                ),
            },
        ]
        for attempt in range(2):
            try:
                answer = self.complete(
                    messages, structured=True, max_tokens=2400
                )
                card = validate(
                    parse_response(answer.get("content") or ""),
                    drawing.regions,
                )
                if not any(card["title"].values()) and not card["dimensions"]:
                    raise ValueError(
                        "все поля и размеры пусты при наличии разбора"
                    )
                card["title"].update(focus_title)
                if focus_stock:
                    card["stock"] = focus_stock
                for dimension in card["dimensions"]:
                    if dimension["region"] in focus_dimensions:
                        dimension["raw"] = focus_dimensions[
                            dimension["region"]
                        ]
                self.reconcile_round_shaft(card, drawing, focus_dimensions)
                if scan_regions is not None:
                    from .scan_card_skill import apply_scan_card

                    apply_scan_card(
                        card,
                        focus_dimensions,
                        roles,
                        gear,
                        focus_stock,
                        drawing,
                        annotations,
                    )
                return card, history, notes + "\n\nЧтение вырезок:\n" + focus
            except (
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                RuntimeError,
            ) as error:
                if attempt:
                    if not (focus_title or focus_dimensions):
                        raise ValueError(
                            f"Некорректная карточка от Qwen: {error}"
                        ) from error
                    card = self.fallback_card(
                        drawing,
                        notes,
                        focus_title,
                        focus_stock,
                        focus_dimensions,
                        error,
                    )
                    if scan_regions is not None:
                        from .scan_card_skill import apply_scan_card

                        apply_scan_card(
                            card,
                            focus_dimensions,
                            roles,
                            gear,
                            focus_stock,
                            drawing,
                            annotations,
                        )
                    return (
                        card,
                        history,
                        notes + "\n\nЧтение вырезок:\n" + focus,
                    )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Исправь ответ: {error}. Верни полный JSON и сохрани все "
                            "явно прочитанные значения."
                        ),
                    }
                )
