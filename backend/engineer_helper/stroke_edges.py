"""Identify touching shoulders using the common drawing axis, never pixel lengths."""

from .route_plan import positive


def interval(step):
    source = step.get("length_source", {})
    ends = source.get("ends")
    if (
        step.get("method") != "turning"
        or not step.get("cut")
        or step.get("internal")
    ):
        return None
    if not ends or not source.get("axis") or not positive(step.get("after")):
        return None
    return source["axis"], min(ends), max(ends)


def adjacent_edges(steps, step):
    bounds = interval(step)
    if not bounds:
        return {}
    axis, left, right = bounds
    neighbors = {}
    for other in steps:
        if step is other:
            continue
        limits = interval(other)
        if not limits or axis != limits[0]:
            continue
        if abs(left - limits[2]) <= 2:
            edge = "start"
        elif abs(right - limits[1]) <= 2:
            edge = "end"
        else:
            continue
        neighbors[edge] = {
            "surface_id": other.get("surface_id"),
            "drawing_ref": other.get("drawing_ref"),
            "after_mm": positive(other["after"]),
            "higher_shoulder": positive(other["after"])
            > positive(step["after"]),
        }
    return neighbors


def verify_exit(proposal, neighbors):
    if not neighbors or not isinstance(proposal, dict):
        return
    if not positive(proposal.get("value")):
        return
    edge = proposal.get("edge")
    if edge not in ("start", "end"):
        raise ValueError(
            "Для ненулевого перебега выберите край edge=start или end"
        )
    if neighbors.get(edge, {}).get("higher_shoulder"):
        raise ValueError("Перебег пересекает соседний уступ большего диаметра")


def check_proposed_exits(steps):
    for step in steps:
        assumptions = step.get("assumptions", {})
        if "overrun" not in assumptions:
            continue
        neighbors = adjacent_edges(steps, step)
        try:
            verify_exit(assumptions["overrun"], neighbors)
        except ValueError as error:
            step.setdefault("rejected_inputs", {})["overrun"] = str(error)
            assumptions.pop("overrun")
            step["overrun"] = None
