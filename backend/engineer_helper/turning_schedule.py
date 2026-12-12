"""Select and replay a discrete spindle setting for each external pass."""

import math

from .route_plan import positive
from .turning_norms import model_profile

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


def pass_schedule(before, after, count, speeds, limits):
    rows = []
    diameter = before
    for index in range(1, count + 1):
        end = (
            after
            if index == count
            else before - (before - after) * index / count
        )
        rpm = next(
            (
                value
                for value in limits["rpm_steps"]
                if limits["rpm_min"] <= value <= limits["rpm_limit"]
                and math.pi * end * value / 1000 >= speeds[0]
                and math.pi * diameter * value / 1000 <= speeds[1]
            ),
            None,
        )
        if rpm is None:
            return []
        rows.append({"before": diameter, "after": end, "rpm": rpm})
        diameter = end
    return rows


def select_mode(step, limits):
    before = positive(step.get("before"))
    after = positive(step.get("after"))
    passes = positive(step.get("passes"))
    if not before or not after or (passes and not passes.is_integer()):
        return None
    if after >= before or before > limits["over_slide_mm"]:
        return None
    removal = (before - after) / 2
    candidates = []
    for geometry, grade, depths, feeds, speeds in OPTIONS.get(
        step.get("cut"), []
    ):
        minimum = math.ceil(removal / depths[1])
        schedule = []
        for count in range(max(minimum, int(passes or 0)), 101):
            if round(removal / count, 8) < depths[0]:
                break
            schedule = pass_schedule(before, after, count, speeds, limits)
            if schedule:
                break
        feed = next(
            (
                value
                for value in limits["longitudinal_feeds"]
                if feeds[0] <= value <= feeds[1]
            ),
            None,
        )
        if schedule and feed:
            candidates.append(
                {
                    "insert": f"CNMG120408-{geometry} {grade}",
                    "speed_range": speeds,
                    "depth_range": depths,
                    "feed_range": feeds,
                    "rpm": schedule[0]["rpm"],
                    "passes": schedule,
                    "minimum": minimum,
                    "requested": passes,
                    "feed": feed,
                    "source": CATALOG,
                    "settings": SETTINGS,
                    "reference": (
                        "Kennametal, KCU25B Application Data, Steel, шаги 1–3 · "
                        "сценарий P3 до 35 HRC (строго ниже), проверить твёрдость до обработки. "
                        "1К625, пп. 12–13 · минимальные подходящие ступени подачи и оборотов "
                        "для каждого прохода. Проверить мощность и жёсткость."
                    ),
                }
            )
    if not candidates:
        return None
    return min(candidates, key=lambda mode: len(mode["passes"]))


def verified_passes(row):
    """Regenerate the schedule from the local catalog, including after JSON replay."""
    limits = model_profile("1К625")["limits"]
    if row.get("method") != "turning" or row.get("internal"):
        return None
    table = row["mode_table"]
    expected = select_mode({**row, "passes": table.get("requested")}, limits)
    if not expected or any(
        table.get(key) != expected[key] for key in ("insert", "passes", "feed")
    ):
        return None
    if any(
        list(expected[key]) != table.get(key)
        and expected[key] != table.get(key)
        for key in ("speed_range", "feed_range", "depth_range")
    ):
        return None
    if (
        positive(row.get("feed")) != expected["feed"]
        or positive(row.get("speed")) != expected["speed_range"][1]
        or positive(row.get("diameter")) != positive(row.get("before"))
        or positive(row.get("passes")) != len(expected["passes"])
    ):
        return None
    steps = row.get("rpm_steps")
    if not isinstance(steps, list):
        return None
    low = positive(row.get("rpm_min"))
    high = positive(row.get("rpm_limit"))
    if not low or not high:
        return None
    for item in expected["passes"]:
        rpm = item["rpm"]
        if rpm not in steps or not low <= rpm <= high:
            return None
        limit = positive(row.get("feed_limit"))
        if limit and expected["feed"] * rpm > limit:
            return None
    return expected["passes"]
