"""Fingerprint the calculation code and instructions used for a route."""

from functools import lru_cache
from pathlib import Path

from .knowledge_store import canonical, digest

FORMULA_MODULES = (
    "axial_lengths",
    "batch_setups",
    "diameter_review",
    "finishing_allowance",
    "machining_time",
    "metric_parameters",
    "nii_links",
    "nii_tables",
    "norm_sources",
    "parameters",
    "parameter_details",
    "route_estimates",
    "route_plan",
    "route_totals",
    "time_actions",
    "time_coverage",
    "time_parameters",
    "time_readiness",
    "time_supplements",
    "turning_modes",
    "turning_norms",
    "turning_schedule",
    "turning_scope",
)


@lru_cache(maxsize=1)
def formula_version():
    root = Path(__file__).parent
    modules = {}
    for name in FORMULA_MODULES:
        code = (root / f"{name}.py").read_text(encoding="utf-8")
        modules[name] = digest(code.encode())
    return digest(canonical(modules).encode())


def calculation_versions(instructions, norms):
    return {
        "instructions": digest(instructions.encode()),
        "formulas": formula_version(),
        "norms": digest(canonical(norms or {}).encode()),
    }
