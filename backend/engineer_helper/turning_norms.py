"""Small-batch screw-cutting lathes. Only explicitly checked table cells."""

import math
import re

from .norm_sources import column
from .route_plan import positive

SOURCE = (
    "https://meganorm.ru/mega_doc/norm_update_26042025/normativy/0/"
    "obshchemashinostroitelnye_ukrupnennye_normativy_vremeni_na_754.html"
)
PASSPORT = "https://ru.djvu.online/file/MoapAGeCpVtwV"
CITATION = "НИИ труда, 1986, ч. I"
HANDLING = {
    # Card 3, sheet 1. Gross time already includes service and rest.
    "key_no_alignment": (1, (0.25, 0.39, 0.58, 0.70, 0.91, 1.20)),
    "key_alignment_05": (2, (0.59, 0.80, 1.05, 1.20, 1.40, 1.75)),
    "key_alignment_01": (3, (1.25, 1.65, 2.15, 2.30, 2.85, 3.40)),
}
WITH_CENTRE = {
    "key_no_alignment": (4, (0.32, 0.44, 0.60, 0.69, 0.83, 1.03)),
    "key_alignment_01": (8, (0.53, 0.73, 0.98, 1.10, 1.35, 1.65)),
}
MASS_BANDS = (0.3, 1, 3, 5, 10, 20)
SIZE_BANDS = (30, 50, 100, 500)
LENGTH_BANDS = (100, 500, 1000, 2500)
TRANSITION = {
    # Appendix 3. Measured diameter and length. No interpolation.
    "rz80_it12_14": (
        1,
        (
            (0.38, 0.59, 0.75, None),
            (0.43, 0.65, 0.81, None),
            (0.49, 0.75, 0.92, 1.62),
            (0.65, 1.08, 1.30, 2.27),
        ),
    ),
    "rz20_40_it11": (
        2,
        (
            (0.59, 0.81, 0.97, None),
            (0.65, 0.97, 1.13, None),
            (0.70, 1.08, 1.24, 1.94),
            (1.08, 1.40, 1.73, 2.05),
        ),
    ),
}
# Card 2, sheet 1, universal fixture. Columns for swing up to 400 and 630.
PREPARATION = {
    ("simple", 1, 2): (1, (7, 9), (10, 12)),
    ("simple", 3, 4): (2, (9, 11), (12, 14)),
    ("medium", 3, 4): (3, (10, 12), (15, 17)),
    ("medium", 5, 6): (4, (12, 15), (17, 20)),
    ("medium", 7, 9): (5, (15, 17), (20, 22)),
    ("complex", 4, 5): (6, (18, 20), (22, 26)),
    ("complex", 6, 8): (7, (20, 23), (25, 30)),
    ("complex", 9, 12): (8, (23, 27), (30, 35)),
}


def model_profile(text):
    if not re.search(r"(?<![\w-])1К625(?![\w-])", text.upper()):
        return None
    return {
        "document": "Руководство 1К625, 1970",
        "url": PASSPORT,
        "page": "3–4, 20, 22",
        "table": "раздел I, п. 1, 2, 6, 7, 10",
        "model": "1К625",
        "limits": {
            "swing_mm": 500,
            "over_slide_mm": 260,
            "rpm_min": 12.5,
            "rpm_limit": 2000,
            "rpm_steps": [
                12.5,
                16,
                20,
                25,
                31.5,
                40,
                50,
                63,
                80,
                100,
                125,
                160,
                200,
                250,
                315,
                400,
                500,
                630,
                800,
                1000,
                1250,
                1600,
                2000,
            ],
            # Verified subset needed for the available CNMG charts, page 22.
            "longitudinal_feeds": [
                0.11,
                0.12,
                0.13,
                0.14,
                0.15,
                0.17,
                0.195,
                0.21,
                0.23,
                0.26,
                0.28,
                0.30,
                0.34,
                0.39,
                0.43,
                0.47,
            ],
            "power_kw": [7.5, 10],
        },
    }


def setup_minutes(swing, conditions):
    tools = positive(conditions.get("tool_count"))
    change = conditions.get("change_fixture")
    if not tools or not tools.is_integer() or not isinstance(change, bool):
        return None
    if conditions.get("fixture") not in ("chuck", "centres", "chuck_centre"):
        return None
    if swing not in (400, 500):
        return None
    for (level, low, high), (position, same, replaced) in PREPARATION.items():
        if conditions.get("complexity") == level and low <= tools <= high:
            limit = 400 if swing == 400 else 630
            values = replaced if change else same
            value = values[0 if swing == 400 else 1]
            return value, f"карта 2, лист 1, поз. {position}, до {limit} мм"
    return None


def handling_minutes(mass, conditions, length=None):
    fixture = conditions.get("fixture")
    key = conditions.get("clamping")
    index = column(mass, MASS_BANDS)
    if index is None:
        return None
    if fixture == "chuck" and isinstance(key, str) and key in HANDLING:
        position, values = HANDLING[key]
    elif fixture == "chuck_centre" and length and 0 < length <= 500:
        if not isinstance(key, str) or key not in WITH_CENTRE:
            return None
        position, values = WITH_CENTRE[key]
    else:
        return None
    return values[
        index
    ], f"карта 3, лист 1, поз. {position}, до {MASS_BANDS[index]} кг"


def transition_minutes(step):
    quality = step.get("turning_class")
    if not isinstance(quality, str) or quality not in TRANSITION:
        return None
    if step["method"] != "turning" or step.get("parallel"):
        return None
    diameter = column(positive(step.get("after")), SIZE_BANDS)
    length = column(positive(step.get("length")), LENGTH_BANDS)
    passes = positive(step.get("passes"))
    count = positive(step.get("count"))
    if diameter is None or length is None or not count or not passes:
        return None
    if not passes.is_integer() or not count.is_integer():
        return None
    position, values = TRANSITION[quality]
    value = values[diameter][length]
    if value is None:
        return None
    basis = (
        f"прил. 3, поз. {position}, D до {SIZE_BANDS[diameter]} мм, "
        f"L до {LENGTH_BANDS[length]} мм, {value:g} мин × {passes:g} × {count:g}"
    )
    return value * passes * count, basis


def apply_turning_tables(fields, conditions, stock):
    profile = fields.get("machine_table", {})
    if profile.get("model") not in {"1К625", "16К20"}:
        return
    if conditions.get("single_machine") is not True:
        return
    if conditions.get("single_tool_cut") is not True:
        return
    if not fields.get("conditions"):
        return
    fields["service_rest_percent"] = 8
    fields["time_basis"] = {
        "document": CITATION,
        "url": SOURCE,
        "method": "Поэлементная оценка · один станок, один инструмент в резании",
        "service_percent": 4,
        "rest_percent": 4,
        "conditions": {
            key: conditions.get(key)
            for key in (
                "fixture",
                "tool_count",
                "complexity",
                "change_fixture",
                "clamping",
                "single_tool_cut",
                "single_machine",
            )
        },
        "references": ["§ 1.7, табл. 1 · обслуживание 4%, отдых 4%"],
    }
    refs = fields["time_basis"]["references"]
    fields["piece_reference"] = CITATION + " · " + refs[0]
    if len(fields["setups"]) != 1:
        return
    setup = fields["setups"][0]
    package = setup_minutes(profile["limits"]["swing_mm"], conditions)
    if package:
        setup["setup_total"], reference = package
        setup["setup_reference"] = CITATION + " · " + reference
        refs.append(
            f"{reference} · Тпз {setup['setup_total']} мин/партию за весь комплекс"
        )
    if not stock or not stock.get("round_mass"):
        return
    handling = handling_minutes(
        stock["round_mass"]["kg"], conditions, stock.get("length")
    )
    if not handling:
        return
    gross, basis = handling
    fields["time_basis"]["handling"] = {
        "gross": gross,
        "net": gross / 1.08,
        "reference": basis,
    }
    refs.append(f"{basis} · {gross:g} мин с добавками, делим на 1,08 один раз")
    times = [gross / 1.08]
    complete = True
    for index, step in enumerate(setup["transitions"], 1):
        item = transition_minutes(step)
        if item:
            minutes, source = item
            times.append(minutes)
            refs.append(f"Переход {index} · {source}")
        else:
            complete = False
    if complete and setup["transitions"]:
        fields["auxiliary"] = math.fsum(times)
