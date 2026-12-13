import re
import unicodedata

THREAD = r"m(?P<diameter>[1-9]\d{0,2})(?:\s*x\s*(?P<pitch>\d+(?:\.\d+)?))?"
CALLOUT = re.compile(
    rf"(?:(?P<count>[1-9]\d{{0,3}})\s*(?:отв\.?|x)\s*)?{THREAD}"
    r"(?:\s*[- ]\s*(?P<tolerance>\d{1,2}h))?"
    r"(?:\s*[-.]?\s*(?P<suffix_count>[1-9]\d{0,3})\s*отв\.?)?"
)


def normalize_thread_text(text):
    return (
        unicodedata.normalize("NFKC", text)
        .casefold()
        .translate(str.maketrans("мхн×,−–—", "mxhx.---"))
    )


def external_thread_callout(raw):
    """Keep external tolerances distinct from internal tap searches."""
    text = unicodedata.normalize("NFKC", raw).strip()
    if not re.fullmatch(
        r"[MМ]\d+\s*(?:[xх×]\s*\d+(?:[.,]\d+)?)?\s*[-−–—]\s*\d{1,2}[gh]", text
    ):
        return None
    designation, tolerance = re.split(r"\s*[-−–—]\s*", text)
    thread = thread_callout(designation)
    if not thread:
        return None
    return {**thread, "tolerance": tolerance}


def thread_callout(raw):
    text = unicodedata.normalize("NFKC", raw)
    if not re.search(r"[MМ]\d", text) or re.search(r"\d[hн]\b", text):
        return None
    match = CALLOUT.fullmatch(normalize_thread_text(text).strip())
    if not match or (match["count"] and match["suffix_count"]):
        return None
    count = match["count"] or match["suffix_count"]
    tolerance = match["tolerance"]
    return {
        "diameter_mm": int(match["diameter"]),
        "pitch_mm": float(match["pitch"]) if match["pitch"] else None,
        "tolerance": tolerance.upper() if tolerance else None,
        "count": int(count) if count else None,
    }
