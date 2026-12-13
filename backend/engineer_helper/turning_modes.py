"""Conditional external turning examples from Kennametal, metric tables."""

from .machining_time import calculate_operation
from .time_coverage import CUTTING
from .turning_norms import apply_turning_tables
from .turning_schedule import OPTIONS, select_mode


def apply_mode(step, limits, allowed):
    if step.get("method") != "turning" or step.get("internal"):
        return
    step.setdefault("issues", [])
    resource = step.get("resource", {})
    if resource.get("status") != "purchase":
        return
    if step.get("cut") not in OPTIONS or not step.get("mode_reference"):
        return
    mode = select_mode(step, limits)
    if not mode:
        step["issues"].append(
            "В карте P3 нет подходящей разбивки проходов или не задан съём"
        )
        return
    count = len(mode["passes"])
    if (
        not allowed
        or step.get("issues")
        or (
            count != mode["requested"]
            and step.get("turning_class") != "rz80_it12_14"
            and step.get("turning_phase") != "rough"
        )
    ):
        step["mode_candidate"] = mode
        step["issues"].append(
            f"Условный подбор P3 · {mode['insert']}, минимум {mode['minimum']} проходов "
            f"по глубине. Подтвердить состояние материала, разбивку черновых и чистовых "
            "переходов и условия резания. Время не начислено."
        )
        return
    step["mode_table"] = {**mode, "trace_version": 2}
    step["passes"] = count
    step["diameter"] = step["before"]
    step["speed"] = mode["speed_range"][1]
    step["feed"] = mode["feed"]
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
    first_cut = True
    for operation in operations:
        if operation["kind"] == "heat_treatment":
            break
        initial = stock if first_cut else None
        if operation["kind"] in CUTTING:
            first_cut = False
        if operation["kind"] != "turning" or not operation.get("calculation"):
            continue
        fields = operation["calculation"]["fields"]
        if fields.get("machine_table", {}).get("model") != "1К625":
            continue
        for setup in fields["setups"]:
            for step in setup["transitions"]:
                apply_mode(step, fields["limits"], fields.get("assume_p3"))
        if basis := fields.get("time_basis"):
            fields.pop("auxiliary", None)
            apply_turning_tables(fields, basis["conditions"], initial)
        operation["calculation"] = calculate_operation(fields)
