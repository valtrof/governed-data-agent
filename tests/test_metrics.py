"""Are the numbers right? Checked by eye on tiny data, and against separate SQL on seeded data."""

import duckdb
import pytest

from governed.compiler import InternalScope, Request
from governed.warehouse import Warehouse


def value(warehouse, metric, **kwargs):
    [(result,)] = warehouse.query(Request(metric, **kwargs)).rows
    return None if result is None else float(result)


@pytest.mark.parametrize("metric, expected", [
    ("completion_rate", 2 / 5),
    ("overdue_learners", 1),
    ("learners_trained", 1),
    ("certifications_issued", 4),
    ("expiring_certifications", 2),
    ("marketing_spend", 90),
    ("new_customers", 2),
    ("attributed_revenue", 150),
    ("customer_acquisition_cost", 45),
    ("return_on_ad_spend", 150 / 90),
])
def test_totals(internal, metric, expected):
    assert value(internal, metric) == pytest.approx(expected)


def test_every_metric_is_covered(catalog):
    assert {m.name for m in catalog} == set(HAND_WRITTEN)


def test_dates_include_both_ends(internal):
    assert value(internal, "certifications_issued", start="2026-01-31", end="2026-02-20") == 2


def test_ratio_is_undefined_without_a_denominator(internal):
    assert value(internal, "completion_rate", start="2030-01-01") is None


def test_ratio_keeps_groups_found_on_only_one_side(internal):
    rows = internal.query(Request("customer_acquisition_cost", ["channel"])).rows
    assert [(c, None if v is None else float(v)) for c, v in rows] == [
        ("organic", 0.0),  # customers, no spend
        ("search", 50.0),
        ("social", None),  # spend, no customers
    ]


def test_breakdown_with_filter(internal):
    result = internal.query(Request("completion_rate", ["month", "course"], {"client": "Acme"}))
    assert result.columns == ["month", "course", "value"]
    assert [(m, c, float(v)) for m, c, v in result.rows] == [
        ("2026-01", "Food Handler", 1.0),
        ("2026-02", "Food Handler", 0.0),
        ("2026-02", "Forklift", 0.5),
    ]


# Written independently of the compiler, against the seeded data (snapshot 2026-11-30).
HAND_WRITTEN = {
    "completion_rate": "SELECT avg(CASE WHEN status = 'completed' THEN 1.0 ELSE 0 END) FROM enrollments WHERE status != 'cancelled'",
    "overdue_learners": "SELECT count(*) FROM learners l WHERE EXISTS (SELECT 1 FROM enrollments e WHERE e.learner_id = l.learner_id AND completed_at IS NULL AND status != 'cancelled' AND due_at < DATE '2026-11-30')",
    "learners_trained": "SELECT count(*) FROM learners WHERE learner_id IN (SELECT learner_id FROM enrollments WHERE completed_at IS NOT NULL)",
    "certifications_issued": "SELECT count(certification_id) FROM certifications",
    "expiring_certifications": "SELECT count(*) FROM certifications WHERE expires_at >= DATE '2026-11-30' AND expires_at <= DATE '2026-12-30'",
    "marketing_spend": "SELECT sum(amount) FROM marketing_spend",
    "new_customers": "SELECT count(*) FROM orders WHERE is_first_order AND status = 'paid'",
    "attributed_revenue": "SELECT sum(amount) FROM orders WHERE status = 'paid' AND channel IN ('search', 'social', 'affiliate')",
    "customer_acquisition_cost": "SELECT (SELECT sum(amount) FROM marketing_spend) / (SELECT count(*) FROM orders WHERE is_first_order AND status = 'paid')",
    "return_on_ad_spend": "SELECT (SELECT sum(amount) FROM orders WHERE status = 'paid' AND channel != 'organic') / (SELECT sum(amount) FROM marketing_spend)",
}


@pytest.mark.parametrize("metric", HAND_WRITTEN)
def test_matches_hand_written_sql(seeded_path, catalog, metric):
    with Warehouse(seeded_path, catalog, InternalScope()) as warehouse:
        actual = value(warehouse, metric)
    with duckdb.connect(str(seeded_path), read_only=True) as con:
        expected = float(con.execute(HAND_WRITTEN[metric]).fetchone()[0])
    assert expected > 0
    assert actual == pytest.approx(expected)
