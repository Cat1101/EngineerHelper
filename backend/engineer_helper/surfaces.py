"""Source references and validation for Qwen's surface map."""

from .drawing_variants import overlaps
from .plant_resources import check_text

REFERENCE_FIELDS = (
    "dimension_refs",
    "tolerance_refs",
    "roughness_refs",
    "requirement_refs",
)


def add_surface_evidence(evidence, labels, scale):
    """Expose visible PDF text runs that have no dimension record."""
    existing = {}
    for item in evidence.values():
        if item.get("box"):
            existing.setdefault(item["label"], []).append(item["box"])
    for index, label in enumerate(labels, 1):
        box = [round(edge * scale[i % 2]) for i, edge in enumerate(label.box)]
        if any(overlaps(box, other) for other in existing.get(label.text, [])):
            continue
        evidence[f"text{index}"] = {
            "label": label.text,
            "box": box,
            "section": "annotation",
            "status": "extracted",
        }


def known_ids(values, allowed, limit=6):
    if not isinstance(values, list):
        return []
    return list(
        dict.fromkeys(
            key
            for key in values[:limit]
            if isinstance(key, str) and key in allowed
        )
    )


def surface_map(answer, evidence, variant):
    raw = answer.get("surfaces")
    if not isinstance(raw, list):
        return []
    surfaces = []
    for row in raw[:100]:
        if not isinstance(row, dict):
            continue
        name = check_text(row.get("name"), 140)
        if not name or (variant and variant.conflicts(name)):
            continue
        refs = {
            field: known_ids(row.get(field), evidence, limit=16)
            for field in REFERENCE_FIELDS
        }
        if not refs["dimension_refs"]:
            continue
        surfaces.append(
            {
                "id": f"S{len(surfaces) + 1:02}",
                "name": name,
                "status": "needs_review",
                **refs,
            }
        )
    return surfaces


def link_operations(surfaces, operations, plan):
    by_id = {surface["id"]: surface for surface in surfaces}
    for surface in surfaces:
        surface["operation_numbers"] = []
    for operation in operations:
        operation["surface_ids"] = []
    for operation, row in zip(operations, plan["operations"]):
        ids = known_ids(row.get("surface_ids"), by_id, limit=len(surfaces))
        operation["surface_ids"] = ids
        for key in ids:
            by_id[key]["operation_numbers"].append(operation["number"])
