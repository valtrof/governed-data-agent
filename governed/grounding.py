"""Checks that every number in an answer came from a query result.

The model may round and may show a ratio as a percentage, but it may not invent,
total, average or otherwise derive a number. If an answer needs a total, the agent
queries the metric without a breakdown, so the total comes from approved SQL too.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

_SCALES = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}

# A number not glued to a letter, digit or dot on its left, so "C001", "Q3" and the
# "5" in "v1.5" are not read as figures. Thousands separators, decimals, an optional
# scale word and an optional percent sign are part of the number.
_NUMBER = re.compile(
    r"(?<![\w.])(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?P<frac>\.\d+)?"
    r"(?:\s?(?P<scale>k|thousand|m|million|bn|billion)\b)?"
    r"(?P<pct>\s?%|\s?percent\b)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Figure:
    text: str
    value: float
    tolerance: float  # half of the last written digit, so rounding is allowed
    percent: bool
    decimals: int


def figures(text: str) -> list[Figure]:
    found = []
    for match in _NUMBER.finditer(text):
        frac = match["frac"] or ""
        scale = _SCALES[match["scale"].lower()] if match["scale"] else 1.0
        value = float(match["int"].replace(",", "") + frac) * scale
        decimals = len(frac) - 1 if frac else 0
        found.append(Figure(match.group(0).strip(), value, 0.5 * 10**-decimals * scale + 1e-9, bool(match["pct"]), decimals))
    return found


def _numbers_in(value) -> list[float]:
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    return [f.value for f in figures(str(value))]


def _matches(figure: Figure, number: float, kind: str) -> bool:
    """kind: "quoted" text such as a date or the question, where "80%" stays 80;
    "ratio", shown as a percentage or a decimal, never as a whole number (0.94 is not "1");
    or "amount", a count or sum, which cannot become a percentage (31 is not "31%").
    """
    if kind == "quoted":
        return abs(figure.value - number) <= figure.tolerance
    if figure.percent:
        return kind == "ratio" and abs(figure.value - number * 100) <= figure.tolerance
    if kind == "ratio" and figure.decimals == 0:
        return False
    return abs(figure.value - number) <= figure.tolerance


def ungrounded(text: str, results: Iterable[dict], context: Iterable[str] = ()) -> list[str]:
    """Figures in `text` that match nothing in the query results or the context.

    results: query_metric payloads. Their values, row counts, dimension values such as
        "2026-03", and as_of dates are all allowed.
    context: other text the answer may repeat, such as the question and the dates the
        agent asked for.
    """
    allowed: list[tuple[float, str]] = []
    for result in results:
        kind = "ratio" if result.get("unit") == "ratio" else "amount"
        rows = result.get("rows", [])
        allowed.append((float(len(rows)), "quoted"))
        allowed += [(n, "quoted") for n in _numbers_in(result.get("as_of"))]
        for row in rows:
            for value in row.values():
                # Metric values are numbers; dimension values such as "2026-03" are text.
                is_metric = isinstance(value, (int, float)) and not isinstance(value, bool)
                allowed += [(n, kind if is_metric else "quoted") for n in _numbers_in(value)]
    for item in context:
        allowed += [(n, "quoted") for n in _numbers_in(item)]
    return [f.text for f in figures(text) if not any(_matches(f, n, kind) for n, kind in allowed)]
