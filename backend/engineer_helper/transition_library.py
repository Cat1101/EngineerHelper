"""Search methods separately from cells that can supply a calculation."""

from .knowledge_search import exact_search
from .knowledge_tables import choose_cell
from .machining_time import transition
from .route_plan import positive
from .time_assumptions import MODE, estimate_units, mode_blocker
from .time_coverage import CUTTING, metric
from .turning_schedule import CATALOG, OPTIONS, SETTINGS

TOPICS = {
    "allowance": "расчёт припусков предельных размеров припуск заготовки",
    "speed": "режимы резания скорость резания мощность",
    "feed": "подача глубина резания число проходов",
    "passes": "глубина резания проходов",
    "approach": "подвод врезания перебег резца рабочий ход",
    "overrun": "перебег выход врезание резца",
    "auxiliary": "вспомогательное время установка снятие смена инструмента измерение",
    "setup_total": "подготовительно заключительное наладка подготовка",
    "service_rest_percent": "обслуживание рабочего места отдых личные надобности",
    "minutes": "контроль проверка измерение зачистка ручное время",
    "load": "вместимость печи размер загрузки",
    "cycle": "термообработка цикл оборудования печи",
}
METHODS = {
    "turning": "точение токарные",
    "drilling": "сверление сверлильные",
    "boring": "растачивание расточные",
    "grinding": "шлифование шлифовальные",
    "threading": "нарезание резьбы",
    "milling": "фрезерование фрезерные",
    "splines": "шлицефрезерные",
    "blank": "раскрой заготовка",
    "heat_treatment": "термообработка печи",
    "inspection": "контроль измерение",
    "marking": "маркировка",
    "deburring": "зачистка",
    "fitting": "доводка",
}


ANCHORS = {
    "allowance": ("припуск",),
    "speed": ("скорост", "режим"),
    "feed": ("подач",),
    "passes": ("проход", "глубина резания"),
    "approach": ("врезани", "подвод"),
    "overrun": ("перебег",),
    "auxiliary": ("вспомогательн", "установку и снятие"),
    "setup_total": ("наладк", "подготовительн"),
    "service_rest_percent": ("отдых", "обслуживани"),
    "minutes": ("измерени", "контрол", "зачист", "проверк"),
    "load": ("загрузк", "вместимост"),
    "cycle": ("цикл", "термообработ"),
}


def relevant_passages(store, topic, method, question):
    kinds = ["standard", "handbook", "plant_card", "passport", "tool_catalog"]
    if topic in {"load", "cycle"}:
        kinds.append("capability")
    keys = exact_search(store, question, kinds, 40)
    if not keys:
        return []
    with store.connect() as db:
        texts = dict(
            db.execute(
                "SELECT id, text FROM passages WHERE id IN ("
                + ",".join("?" for _ in keys)
                + ")",
                keys,
            )
        )
    scored = []
    for key in keys:
        text = texts.get(key, "").casefold()
        if not any(anchor in text for anchor in ANCHORS[topic]):
            continue
        if "только массовое производство" in text:
            continue
        terms = set(TOPICS[topic].split())
        score = sum(term in text for term in terms)
        score += sum(
            2 for term in METHODS.get(method, "").split() if term in text
        )
        if (
            topic in {"approach", "overrun"}
            and method == "turning"
            and "карусель" in text
        ):
            continue
        if (
            topic in {"cycle", "load"}
            and method == "heat_treatment"
            and not any(term in text for term in ("печи", "термообработ"))
        ):
            continue
        scored.append((score, key))
    return [key for _, key in sorted(scored, key=lambda pair: -pair[0])]


def search_handbook(store, topic, method, query="", *, limit=2):
    if topic not in TOPICS:
        raise ValueError("Неизвестный параметр справочника")
    question = " ".join(
        (TOPICS[topic], METHODS.get(method, ""), query)
    ).strip()
    matches = []
    for key in relevant_passages(store, topic, method, question):
        passage = store.fragment(key)
        if passage.get("type") == "cell":
            continue
        text = passage["text"]
        if passage["document_id"] == "nii-method" and text.startswith(
            "Пример."
        ):
            # Examples explain the terms, never the numerical travel of a new drawing.
            if topic not in {"approach", "overrun"}:
                continue
            text = text.split(" · ", 1)[0]
            text += " Врезание и перебег учитываются суммарно один раз. Раздельной нормы здесь нет."
        start = 0
        if len(text) > 550:
            offsets = [
                text.casefold().find(word) for word in TOPICS[topic].split()
            ]
            start = max(
                0, next((value for value in offsets if value > 65), 0) - 100
            )
        matches.append(
            {
                "id": key,
                "document": passage["metadata"]["title"],
                "edition": passage["metadata"]["edition"],
                "page": passage.get("page") or passage.get("sheet"),
                "region": passage["region"],
                "text": (text[:90] + " … " if start > 90 else "")
                + text[start : start + 550],
                "review_required": bool(passage.get("review_required")),
                "use": "Только методика. Без переноса чисел из примеров или OCR",
            }
        )
        if len(matches) == limit:
            break
    return {"matches": matches}


def catalog_reference(stock):
    if (
        not stock
        or not stock.get("round_mass")
        or "38Х2МЮА" not in stock.get("material", "").upper()
    ):
        return None
    return {
        "id": CATALOG,
        "document": "Kennametal · KCU25B Application Data",
        "page": 1,
        "use": "Только продольное наружное точение до термообработки, при допущении P3 ниже 35 HRC, закупка пластины и совместимой державки. Режим выбирает сервер.",
        "settings": SETTINGS,
        "options": {
            cut: [
                {
                    "geometry": geometry,
                    "grade": grade,
                    "depth_mm": depth,
                    "feed_mm_rev": feed,
                    "speed_m_min": speed,
                }
                for geometry, grade, depth, feed, speed in rows
            ]
            for cut, rows in OPTIONS.items()
        },
    }


def reference_context(store, method, stock=None):
    topics = (
        ["allowance", "speed", "approach"]
        if method in CUTTING
        else ["minutes"]
    )
    if method == "heat_treatment":
        topics = ["cycle", "load"]
    if method == "turning":
        topics.append("overrun")
    records = {}
    if method == "turning" and (catalog := catalog_reference(stock)):
        records["speed"] = catalog
    seen = set()
    material = (stock or {}).get("material", "").upper()
    for topic in topics:
        if topic in records:
            continue
        result = search_handbook(store, topic, method)
        for hit in result["matches"]:
            text = hit["text"].casefold()
            if "углеродистая" in text and material and "38Х2МЮА" in material:
                continue
            if "карусель" in text or (
                "сталь 45" in text and method != "turning"
            ):
                continue
            if hit["id"] not in seen:
                records[topic] = hit
                seen.add(hit["id"])
                break
    return records


def scope_for(i, j):
    return f"step.{i + 1}.{j + 1}"


def transition_targets(fields):
    targets = {}
    for i, setup in enumerate(fields.get("setups", [])):
        for j, step in enumerate(setup["transitions"]):
            if step.get("issues") or not step.get("method"):
                continue
            scope = scope_for(i, j)
            for name, unit in estimate_units(step).items():
                if step.get(name) is not None:
                    continue
                if name in MODE and (
                    step.get("mode_table") or step.get("mode_candidate")
                ):
                    continue
                targets[f"{scope}.{name}"] = (step, scope, name, unit)
    return targets


def transition_context(step, base, fields):
    context = {**base, "process": step["method"]}
    for name in ("before", "after", "diameter", "length"):
        if value := positive(step.get(name)):
            context[name] = {"value": value, "unit": "мм"}
    for key in (
        "cut",
        "turning_class",
        "drawing_ref",
        "surface_id",
        "internal",
        "count",
        "passes",
    ):
        if step.get(key) not in (None, ""):
            context[key] = step[key]
    context["external_cylinder"] = (
        step["method"] == "turning"
        and bool(step.get("cut"))
        and not step.get("internal")
    )
    if context.get("machine") in {"1К625", "16К20"}:
        context["machine_group"] = "screw_cutting"
    if step.get("resource", {}).get("tool_id"):
        context["tool_id"] = step["resource"]["tool_id"]
    result = transition(step)
    for name, label in (
        ("allowance", "Припуск на сторону"),
        ("depth", "Глубина за проход"),
    ):
        if value := metric(result, label):
            context[name] = {"value": value, "unit": "мм"}
    if "length" in context and "diameter" in context:
        context["length_ratio"] = (
            context["length"]["value"] / context["diameter"]["value"]
        )
    context["batch_size"] = fields.get("batch_size")
    return context


def choose_transition(store, target, command, offered, fields, context):
    step, scope, name, unit = transition_targets(fields)[target]
    conditions = transition_context(step, context, fields)
    selected = choose_cell(
        store, name, scope, unit, command, offered, conditions
    )
    source = selected["source"]
    required = {"process"}
    if name in MODE:
        problem = mode_blocker(step, fields, context)
        if problem:
            raise ValueError(problem)
        required.update(("material", "tool_id"))
    if name == "minutes":
        required.add("drawing_ref")
    if not required <= source["conditions"].keys() or selected["value"] < 0:
        raise ValueError("Не подтверждена применимость ячейки к переходу")
    value = selected["value"]
    if name in {"passes", "load"} and not float(value).is_integer():
        raise ValueError("Требуется целое значение")
    if name == "feed" and step["method"] in {"turning", "boring"}:
        feeds = fields.get("limits", {}).get("longitudinal_feeds")
        if feeds and value not in feeds:
            raise ValueError("Нет подтверждённой ступени подачи")
    trial = {**step, name: value}
    result = transition(trial)
    if any("предел" in message for message in result["missing"]):
        raise ValueError("Выход за ограничения оборудования")
    selected["conditions"] = conditions
    fields.setdefault("source_inputs", {})[target] = selected
    step[name] = value
    return selected
