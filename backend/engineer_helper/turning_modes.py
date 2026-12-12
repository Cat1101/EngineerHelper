"""Conditional external turning examples from Kennametal, metric tables."""

import math

from .machining_time import calculate_operation
from .route_plan import positive

CATALOG = (
    "https://www.kennametal.com/content/dam/final/kennametal/docs/"
    "application-data/kcu25b/kcu25b-application-data_en.pdf#page=1"
)
SETTINGS = (
    "https://www.tallk.ru/files/obr/metod/%D0%AD%D0%9C/"
    "%D0%9C%D0%A0%20%D0%9A%D0%9F%20%D0%9F%D0%9C.02%20%D0%AD%D0%9C.pdf#page=70"
)
# Steel, step 1 (CNMG120408), step 2 (cut), step 3 (P3, m/min).
# Geometry, grade, depth interval, feed interval, speed interval.
OPTIONS = {
    "skin": [
        ("FN", "KCP10B", (0.3, 2.5), (0.1, 0.3), (160, 245)),
        ("MR", "KCP10B", (1.0, 5.7), (0.2, 0.5), (160, 245)),
    ],
    "continuous": [
        ("FF", "KCP05B", (0.1, 2.7), (0.1, 0.3), (180, 275)),
        ("MN", "KCP10B", (0.5, 5.1), (0.2, 0.5), (160, 245)),
    ],
    "precision": [
        ("FF", "KCU10B", (0.1, 2.7), (0.1, 0.3), (150, 250)),
    ],
    "light_interrupt": [
        ("FN", "KCU25B", (0.3, 2.5), (0.1, 0.3), (120, 220)),
        ("MR", "KCU25B", (1.0, 5.7), (0.2, 0.5), (120, 220)),
    ],
}


def select_mode(step, limits):
    before = positive(step.get("before"))
    after = positive(step.get("after"))
    passes = positive(step.get("passes"))
    if not before or not after or not passes or not passes.is_integer():
        return None
    if after >= before or before > limits["over_slide_mm"]:
        return None
    depth = (before - after) / (2 * passes)
    for geometry, grade, depths, feeds, speeds in OPTIONS.get(
        step.get("cut"), []
    ):
        if not depths[0] <= round(depth, 8) <= depths[1]:
            continue
        choices = [
            rpm
            for rpm in limits["rpm_steps"]
            if math.pi * after * rpm / 1000 >= speeds[0]
            and math.pi * before * rpm / 1000 <= speeds[1]
        ]
        feed = next(
            (
                value
                for value in limits["longitudinal_feeds"]
                if feeds[0] <= value <= feeds[1]
            ),
            None,
        )
        if choices and feed:
            return {
                "insert": f"CNMG120408-{geometry} {grade}",
                "speed_range": speeds,
                "depth_range": depths,
                "feed_range": feeds,
                "rpm": min(choices),
                "feed": feed,
                "source": CATALOG,
                "settings": SETTINGS,
                "reference": (
                    "Kennametal, KCU25B Application Data, Steel, шаги 1–3 · "
                    "сценарий P3 до 35 HRC (строго ниже), проверить твёрдость до обработки. "
                    "1К625, пп. 12–13 · минимальные подходящие ступени подачи и оборотов "
                    "для всего интервала диаметров. Проверить мощность и жёсткость."
                ),
            }
    return None


def apply_mode(step, limits):
    resource = step.get("resource", {})
    if resource.get("status") != "purchase" or step.get("issues"):
        return
    if step.get("cut") not in OPTIONS or not step.get("mode_reference"):
        return
    mode = select_mode(step, limits)
    if not mode:
        step["issues"].append(
            "В карте P3 нет общей настройки для всех проходов или не задан съём"
        )
        return
    step["mode_table"] = mode
    step["diameter"] = step["before"]
    step["speed"] = mode["speed_range"][1]
    step["feed"] = mode["feed"]
    step["rpm_steps"] = [mode["rpm"]]
    resource["basis"] = (
        f"Сценарий закупки {mode['insert']} и совместимой державки. Проверить применимость."
    )


def apply_catalog_modes(operations, stock):
    # The grade must be independently linked to stock drawing evidence.
    if (
        not stock.get("round_mass")
        or "38Х2МЮА" not in stock["material"].upper()
    ):
        return
    for operation in operations:
        if operation["kind"] == "heat_treatment":
            break
        if operation["kind"] != "turning" or not operation.get("calculation"):
            continue
        fields = operation["calculation"]["fields"]
        if fields.get("machine_table", {}).get("model") != "1К625":
            continue
        if not fields.get("assume_p3"):
            continue
        for setup in fields["setups"]:
            for step in setup["transitions"]:
                apply_mode(step, fields["limits"])
        operation["calculation"] = calculate_operation(fields)
