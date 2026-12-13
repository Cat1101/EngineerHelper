"""Evaluate a separate batch setup for each verified single-insert position."""

from math import fsum

from .plant_resources import check_text
from .turning_norms import CITATION, setup_minutes, transition_minutes
from .turning_schedule import verified_passes


def single_insert(setup):
    rows = []
    inserts = set()
    for step in setup["transitions"]:
        if (
            not step.get("mode_table")
            or not verified_passes(step)
            or step.get("issues")
            or step.get("parallel")
            or transition_minutes(step)
            or step.get("count") != 1
        ):
            return None
        inserts.add(step["mode_table"]["insert"])
        rows.append(
            {
                "surface": step["surface_id"],
                "before_mm": step["before"],
                "after_mm": step["after"],
                "passes": step["passes"],
            }
        )
    if len(inserts) != 1:
        return None
    return {"insert": inserts.pop(), "cuts": rows}


def batch_option(fields, contacts):
    """Offer the model a schedule only when the exact pass lists survive replay."""
    basis = fields["time_basis"]
    groups = fields["setups"]
    if (
        len(groups) < 2
        or len(groups) != len(contacts)
        or basis["conditions"].get("fixture") != "chuck"
        or basis.get("handling")
        or fields.get("auxiliary") is not None
        or fields.get("machine_table", {}).get("model") != "1К625"
    ):
        return []
    positions = []
    for group, contact in zip(groups, contacts, strict=True):
        if contact["fixture"] not in ("chuck", "soft_jaws"):
            return []
        if any(
            group.get(key) is not None
            for key in ("setup_id", "setup_total", "prepare", "finish")
        ):
            return []
        selection = single_insert(group)
        if not selection:
            return []
        positions.append(selection)
    return positions


def batch_selection(option, proposal):
    """One tool per position is a proposed scenario, never inferred from insert type alone."""
    if (
        not isinstance(proposal, dict)
        or proposal.get("strategy") != "per_setup"
    ):
        return None
    choices = proposal.get("positions")
    if (
        proposal.get("shared") is not False
        or proposal.get("one_tool_per_setup") is not True
        or not check_text(proposal.get("reason"), 1200)
        or not option
        or not isinstance(choices, list)
        or len(choices) != len(option)
    ):
        return None
    positions = []
    for offered, choice in zip(option, choices, strict=True):
        if not isinstance(choice, dict):
            return None
        reason = check_text(choice.get("reason"), 500)
        if (
            set(choice) != {"insert", "complexity", "change_fixture", "reason"}
            or choice["insert"] != offered["insert"]
            or not isinstance(choice["change_fixture"], bool)
            or choice["complexity"] not in ("simple", "medium", "complex")
            or not reason
        ):
            return None
        positions.append({**choice, "tool_count": 1})
    return positions


def apply_batch_setups(fields, positions, reason):
    basis = fields["time_basis"]
    swing = fields["machine_table"]["limits"]["swing_mm"]
    packages = []
    for position in positions:
        conditions = {**basis["conditions"], **position}
        package = setup_minutes(swing, conditions)
        packages.append(package)
    basis["batch_setups"] = positions
    basis["references"].append(
        "Допущение раздельной наладки партий · " + reason
    )
    for index, (setup, package, position) in enumerate(
        zip(fields["setups"], packages, positions, strict=True), 1
    ):
        setup["setup_id"] = f"batch-{index}"
        if not package:
            basis["references"].append(
                f"Установ {index} · {position['insert']} · в карте 2 нет строки "
                "для этой сложности с одним инструментом. Нужна оценка действий "
                f"по наладке · {position['reason']}"
            )
            continue
        minutes, reference = package
        setup["setup_total"] = minutes
        setup["setup_reference"] = CITATION + " · " + reference
        basis["references"].append(
            f"Установ {index} · {position['insert']} · {reference} · "
            f"{minutes} мин на партию · {position['reason']}"
        )


def batch_checks(fields):
    """Keep process assumptions distinct from claims in the model's narrative."""
    if not fields.get("time_basis", {}).get("batch_setups"):
        return []
    actions = {row["action"]: row for row in fields.get("actions", [])}
    checks = [
        "Проверить оснастку и возможность обработки всей партии одним резцом на каждом установе"
    ]
    if "remove" in actions or "mount" in actions:
        checks.append(
            "Для каждого крепления проверить массу полуфабриката и способ перемещения. "
            "Масса готовой детали не подтверждает массу между установами"
        )
    if "measure" in actions:
        targets = [
            f"{step['surface_id']} Ø{step['after']:g}"
            for setup in fields["setups"]
            for step in setup["transitions"]
        ]
        checks.append(
            "Сверить замеры с размерами после этой операции, мм · "
            + ", ".join(targets)
            + ". Конечные допуски из пояснения модели не задают межоперационный контроль"
        )
    if any(key.startswith("adjust_") for key in actions):
        checks.append(
            "Проверить хронометражом, что пробная установка при наладке "
            "не дублирует закрепление первой детали партии"
        )
    return checks


def manual_setup_valid(fields, setup, index):
    if setup.get("setup_total") is not None:
        return False
    keys = [f"{name}_{index}" for name in ("prepare", "adjust", "finish")]
    records = {}
    for row in fields.get("actions", []):
        if row.get("setup_index") != index:
            continue
        key = row["action"]
        if (
            key not in keys
            or key in records
            or row["scope"] != "batch"
            or row["count"] != 1
            or row["seconds"] <= 0
            or row["seconds"] / 60 != row["minutes"]
        ):
            return False
        records[key] = row["minutes"]
    if not all(key in records for key in keys):
        return setup.get("prepare") is None and setup.get("finish") is None
    prepare, adjust, finish = (records[key] for key in keys)
    return (
        setup.get("prepare") == prepare + adjust
        and setup.get("finish") == finish
    )


def piece_actions_valid(fields):
    groups = fields["setups"]
    steps = [step for group in groups for step in group["transitions"]]
    counts = {
        "mount": len(groups),
        "remove": len(groups),
        "measure": len(steps),
        "position": sum(step["passes"] for step in steps),
    }
    minutes = []
    for action in fields.get("actions", []):
        if action["scope"] == "batch":
            index = action.get("setup_index")
            if not isinstance(index, int) or not 1 <= index <= len(groups):
                return False
            continue
        count = counts.pop(action["action"], None)
        if (
            count is None
            or action["scope"] != "piece"
            or action["count"] != count
            or action["seconds"] <= 0
            or action["minutes"] != action["seconds"] * count / 60
        ):
            return False
        minutes.append(action["minutes"])
    expected = None if counts else fsum(minutes)
    return fields.get("auxiliary") == expected


def verify_batch_setups(fields):
    """Recheck the stored setup prices and tool assignments on every replay."""
    basis = fields.get("time_basis", {})
    if "batch_setups" not in basis:
        return
    positions = basis["batch_setups"]
    groups = fields["setups"]
    error = "Раздельная наладка не соответствует переходам или карте 2."
    machine = fields.get("machine_table", {})
    if (
        not isinstance(positions, list)
        or len(positions) != len(groups)
        or len(groups) < 2
        or basis.get("shared_setup")
        or machine.get("model") != "1К625"
        or basis["conditions"].get("fixture") != "chuck"
        or any(
            item["action"] in {"change", "prepare", "adjust", "finish"}
            for item in fields.get("actions", [])
        )
    ):
        raise ValueError(error)
    for index, (group, position) in enumerate(
        zip(groups, positions, strict=True), 1
    ):
        selected = single_insert(group)
        if (
            not selected
            or not isinstance(position, dict)
            or position.get("insert") != selected["insert"]
            or position.get("tool_count") != 1
            or not isinstance(position.get("change_fixture"), bool)
            or position.get("complexity")
            not in ("simple", "medium", "complex")
            or group.get("setup_id") != f"batch-{index}"
            or not check_text(position.get("reason"), 500)
        ):
            raise ValueError(error)
        conditions = {
            "fixture": "chuck",
            "complexity": position.get("complexity"),
            "change_fixture": position.get("change_fixture"),
            "tool_count": 1,
        }
        package = setup_minutes(machine["limits"]["swing_mm"], conditions)
        if not package:
            if not manual_setup_valid(fields, group, index):
                raise ValueError(error)
            continue
        if (
            group.get("setup_total") != package[0]
            or group.get("setup_reference") != CITATION + " · " + package[1]
            or any(
                row.get("setup_index") == index
                for row in fields.get("actions", [])
            )
        ):
            raise ValueError(error)
    if not piece_actions_valid(fields):
        raise ValueError(
            "Вспомогательные действия не соответствуют переходам."
        )
