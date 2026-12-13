"""Source references and validation for Qwen's surface map."""

import re

from .drawing_variants import overlaps
from .pdf_dimensions import NUMBER, SPLINE
from .pdf_requirements import line_key, requirement_groups
from .plant_resources import check_text
from .thread_labels import thread_callout

EXTERNAL_THREAD = re.compile(rf"[MМ]\d+(?:[×хx]{NUMBER})?[-–]\d+[gh]")
FIT_CALLOUT = re.compile(rf"[⌀Ø∅]\s*{NUMBER}\s*[A-Za-zНнКк]{{1,2}}\d{{1,2}}\b")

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
    replacements = {}
    for group in requirement_groups(labels, scale):
        for index, source in enumerate(group["lines"]):
            replacements[line_key(source)] = group if index == 0 else None

    texts = []
    for index, label in enumerate(labels, 1):
        box = [round(edge * scale[i % 2]) for i, edge in enumerate(label.box)]
        key = label.text, tuple(box)
        if key in replacements:
            group = replacements[key]
            if group is None:
                continue
            texts.append(group["label"])
            evidence[f"text{index}"] = {
                **group,
                "section": "annotation",
                "status": "extracted",
            }
            continue
        texts.append(label.text)
        if any(overlaps(box, other) for other in existing.get(label.text, [])):
            continue
        evidence[f"text{index}"] = {
            "label": label.text,
            "box": box,
            "section": "annotation",
            "status": "extracted",
        }
    return texts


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


def callout_type(item):
    if item["status"] != "extracted":
        return None
    label = item["label"]
    section = item.get("section", "dimensions")
    if section == "annotation" and EXTERNAL_THREAD.fullmatch(label):
        return "Наружная резьба"
    if section != "dimensions":
        return None
    if thread_callout(label) or EXTERNAL_THREAD.fullmatch(label):
        return "Резьба"
    if SPLINE.fullmatch(label):
        return "Шлицы"
    if FIT_CALLOUT.match(label):
        return "Поверхность с допуском"
    if item.get("kind") in {"external_diameter", "hole_diameter"}:
        return item.get("feature") or "Диаметр по правке инженера"
    return None


def has_tolerance(item):
    label = item["label"]
    thread = thread_callout(label)
    return bool(
        item.get("deviations")
        or FIT_CALLOUT.match(label)
        or EXTERNAL_THREAD.fullmatch(label)
        or (thread and thread["tolerance"])
    )


def surface_map(answer, evidence, variant):
    raw = answer.get("surfaces")
    if not isinstance(raw, list):
        raw = []
    surfaces = []
    seen = set()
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
        signature = tuple(sorted(refs["dimension_refs"]))
        if signature in seen:
            original = next(
                item
                for item in surfaces
                if tuple(sorted(item["dimension_refs"])) == signature
            )
            for field, keys in refs.items():
                original[field] = list(dict.fromkeys(original[field] + keys))
            nitriding = known_ids(
                row.get("nitriding_refs"), refs["requirement_refs"]
            )
            original["nitriding_refs"] = list(
                dict.fromkeys(original["nitriding_refs"] + nitriding)
            )
            continue
        seen.add(signature)
        for key in refs["dimension_refs"]:
            if (
                has_tolerance(evidence[key])
                and key not in refs["tolerance_refs"]
            ):
                refs["tolerance_refs"].append(key)
        nitriding = known_ids(
            row.get("nitriding_refs"), refs["requirement_refs"]
        )
        surfaces.append(
            {
                "id": f"S{len(surfaces) + 1:02}",
                "name": name,
                "source": "qwen",
                "exclusion": check_text(row.get("exclusion"), 240),
                "nitriding_refs": nitriding,
                "status": "needs_review",
                **refs,
            }
        )
    covered = {ref for row in surfaces for ref in row["dimension_refs"]}
    for key, item in evidence.items():
        name = callout_type(item)
        if not name or key in covered:
            continue
        surfaces.append(
            {
                "id": f"S{len(surfaces) + 1:02}",
                "name": name,
                "source": "callout",
                "dimension_refs": [key],
                "tolerance_refs": [key] if has_tolerance(item) else [],
                "nitriding_refs": [],
                "roughness_refs": [],
                "requirement_refs": [],
                "status": "needs_review",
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
