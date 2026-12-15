"""Does the number check accept rounding and formatting, and reject everything else?"""

import pytest

from governed.grounding import figures, ungrounded

RESULT = {
    "unit": "ratio",
    "as_of": "2026-06-30",
    "rows": [
        {"course": "Food Handler", "value": 0.7333},
        {"course": "Construction Safety", "value": 0.9412},
    ],
}
SPEND = {"unit": "USD", "as_of": "2026-06-30", "rows": [{"month": "2026-03", "value": 26412.5}, {"month": "2026-04", "value": 1056.0}]}


@pytest.mark.parametrize("text", [
    "Food Handler is at 73% and Construction Safety at 94%.",
    "Food Handler is at 73.3% and Construction Safety at 94.1 percent.",
    "Completion is 0.73 for Food Handler.",
    "Spend was $26,412.50 in 2026-03 and $1,056 in April.",
    "Spend was $26.4K in March 2026.",
    "Spend was about $26 thousand in March.",
    "Both courses are listed. Data as of June 30, 2026.",
    "Client C001 had 2 courses in Q3.",
])
def test_grounded_text_passes(text):
    assert ungrounded(text, [RESULT, SPEND]) == []


@pytest.mark.parametrize("text, loose", [
    ("Food Handler is at 75%.", ["75%"]),  # wrong
    ("Food Handler is at 73.4%.", ["73.4%"]),  # more precise than rounding allows
    ("Together they average 84%.", ["84%"]),  # derived: an average
    ("Spend was $27,469 across both months.", ["27,469"]),  # derived: a total
    ("Spend was $26K.", []),  # rounded to the thousand: allowed
    ("Spend was $25K.", ["25K"]),
    ("1056 learners completed 1056% of courses.", ["1056%"]),  # an amount is not a ratio
    ("Food Handler is at 1.", ["1"]),  # a ratio rounded to a whole number says nothing
])
def test_ungrounded_numbers_are_named(text, loose):
    assert ungrounded(text, [RESULT, SPEND]) == loose


def test_context_numbers_may_be_repeated_as_written():
    question = "Is our completion rate above 80% since 2026-01-15?"
    text = "No: since 2026-01-15 it is 73%, below 80%."
    assert ungrounded(text, [RESULT], [question]) == []
    assert ungrounded(text, [RESULT]) == ["01", "15", "80%"]


def test_figures_parse_separators_scales_and_percent():
    parsed = {f.text: (f.value, f.percent) for f in figures("1,056 and 2.5k and 3 million and 12 %")}
    assert parsed == {"1,056": (1056.0, False), "2.5k": (2500.0, False), "3 million": (3e6, False), "12 %": (12.0, True)}
