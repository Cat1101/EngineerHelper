"""Check explicitly stated finishing stock on external rough turning."""

import re

NUMBER = r"\d{1,5}(?:[.,]\d{1,6})?"
DECLARATION = re.compile(
    r"\bприпуск(?:ом)?\s+"
    r"(?:(?:на|под)\s+(?:чистовую обработку|отделку|шлифование)\s+)?"
    rf"(?P<low>{NUMBER})(?:\s*[-–—…]\s*(?P<high>{NUMBER}))?"
    r"\s*мм\s+на\s+(?P<basis>диаметр|сторону)"
    r"(?:\s+(?:под|на)\s+(?:чистовую обработку|отделку|шлифование))?"
    r"(?=\s*(?:[.!?]|$))",
    re.IGNORECASE,
)


def declared_allowance(action):
    """Keep ambiguous, local and axial allowances out of diameter checks."""
    if (
        not action
        or len(re.findall(r"\bприпуск\w*", action, re.IGNORECASE)) != 1
    ):
        return None
    match = DECLARATION.search(action)
    if not match:
        return None
    prefix = action[: match.start()]
    if not re.search(r"\bнаружн\w*", prefix, re.IGNORECASE) or re.search(
        r"\b(?:внутренн\w*|только|кроме|кромк\w*|торц\w*|локально|для)\b",
        prefix,
        re.IGNORECASE,
    ):
        return None
    low = float(match["low"].replace(",", "."))
    high = float((match["high"] or match["low"]).replace(",", "."))
    if not 0 < low <= high:
        return None
    factor = 2 if match["basis"].casefold() == "сторону" else 1
    return {
        "declaration": match[0],
        "min_diameter_mm": low * factor,
        "max_diameter_mm": high * factor,
    }


def allowance_issue(allowance, target, before, after, *, common=False):
    """The rough cut needs positive removal and stock for later finishing."""
    if not allowance or not target:
        return ""
    low = allowance["min_diameter_mm"]
    high = allowance["max_diameter_mm"]
    minimum = target[0] + low
    maximum = target[1] + high
    if before and before <= minimum + 1e-8:
        return (
            f"До точения Ø{before:g} мм, до нижней границы Ø{target[0]:g} "
            f"остаётся {before - target[0]:g} мм по диаметру. "
            f"Припуск на отделку от {low:g} мм не оставляет съёма "
            "для чернового прохода"
        )
    if after and after < minimum - 1e-8:
        return (
            f"После чернового прохода Ø{after:g} мм, для припуска "
            f"от {low:g} мм по диаметру нужен минимум Ø{minimum:g} мм"
        )
    # A preliminary common cut may precede further roughing of each zone.
    if after and not common and after > maximum + 1e-8:
        return (
            f"После чернового прохода Ø{after:g} мм, при припуске "
            f"до {high:g} мм по диаметру допустимо до Ø{maximum:g} мм"
        )
    return ""
