"""Evaluate a separate batch setup for each verified single-insert position."""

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
        if not package:
            return False
        packages.append(package)
    basis["batch_setups"] = positions
    basis["references"].append(
        "Допущение раздельной наладки партий · " + reason
    )
    for index, (setup, package, position) in enumerate(
        zip(fields["setups"], packages, positions, strict=True), 1
    ):
        minutes, reference = package
        setup["setup_id"] = f"batch-{index}"
        setup["setup_total"] = minutes
        setup["setup_reference"] = CITATION + " · " + reference
        basis["references"].append(
            f"Установ {index} · {position['insert']} · {reference} · "
            f"{minutes} мин на партию · {position['reason']}"
        )
    return True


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
        if (
            not package
            or group.get("setup_total") != package[0]
            or group.get("setup_reference") != CITATION + " · " + package[1]
        ):
            raise ValueError(error)
