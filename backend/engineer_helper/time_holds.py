"""Scope a hold only when every disputed feature can be located."""


def diameter_scope(operation, evidence, unresolved, pattern):
    wanted = {value.replace(",", ".") for value in unresolved}
    matches = {}
    for ref, row in evidence.items():
        for number in pattern.findall(row.get("label", "")):
            value = number.replace(",", ".")
            if value in wanted:
                matches.setdefault(value, []).append(ref)
    if wanted == matches.keys():
        operation["hold_scope"] = {
            "reason": operation["hold"],
            "refs": sorted(
                {ref for values in matches.values() for ref in values}
            ),
            "groups": list(matches.values()),
        }


def held(operation, step):
    for zone in step.get("zones") or [step]:
        surface = zone.get("surface_id")
        ref = zone.get("drawing_ref")
        dependency = (
            operation.get("dependent_holds", {}).get(surface, {}).get(ref)
        )
        if dependency:
            return dependency
    reason = operation.get("hold")
    if not reason:
        return None
    scope = operation.get("hold_scope", {})
    if reason != scope.get("reason"):
        return reason
    refs = set(scope.get("refs", []))
    surfaces = set(scope.get("surfaces", []))
    if not refs and not surfaces:
        return reason
    work = [
        zone
        for group in operation.get("work", [])
        for item in group
        for zone in item.get("zones") or [item]
    ]
    known = {item.get("drawing_ref") for item in work}
    if any(not known.intersection(group) for group in scope.get("groups", [])):
        return reason
    if surfaces and not surfaces.issubset(
        {item.get("surface_id") for item in work}
    ):
        return reason
    for zone in step.get("zones") or [step]:
        ref = zone.get("drawing_ref")
        surface = zone.get("surface_id")
        if not ref or not surface or ref in refs or surface in surfaces:
            return reason
    return None


def dependency_holds(operations):
    """Propagate a blocked cut only along its actual surface and callout."""
    blocked = {}
    for operation in operations:
        operation.pop("dependent_holds", None)
        for group in operation.get("work", []):
            for item in group:
                keys = [
                    (z.get("surface_id"), z.get("drawing_ref"))
                    for z in item.get("zones") or [item]
                ]
                keys = [key for key in keys if all(key)]
                cause = next(
                    (blocked[key] for key in keys if key in blocked), None
                )
                if cause:
                    for surface, ref in keys:
                        operation.setdefault("dependent_holds", {}).setdefault(
                            surface, {}
                        )[ref] = cause
                if held(operation, item) or cause:
                    for key in keys:
                        blocked[key] = (
                            cause
                            or f"Сначала согласовать операцию {operation['number']}"
                        )
