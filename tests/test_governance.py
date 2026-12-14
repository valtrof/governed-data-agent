"""Are the limits enforced in code, whatever the caller asks for?"""

import duckdb
import pytest

from governed import errors
from governed.compiler import ClientScope, InternalScope, Request
from governed.warehouse import Warehouse


@pytest.mark.parametrize("request_, error", [
    (Request("engagement"), errors.UndefinedMetric),
    (Request("completion rate"), errors.UndefinedMetric),
    (Request("completion_rate; DROP TABLE clients"), errors.UndefinedMetric),
    (Request(["completion_rate"]), errors.UndefinedMetric),
    (Request("completion_rate", ["learner_id"]), errors.UnsupportedDimension),
    (Request("completion_rate", ["1; DROP TABLE clients"]), errors.UnsupportedDimension),
    (Request("completion_rate", "course"), errors.UnsupportedDimension),
    (Request("overdue_learners", ["month"]), errors.UnsupportedDimension),
    (Request("completion_rate", filters={"1=1 OR course": "x"}), errors.UnsupportedDimension),
    (Request("completion_rate", filters={"course": []}), errors.InvalidFilter),
    (Request("completion_rate", filters={"course": 5}), errors.InvalidFilter),
    (Request("completion_rate", filters={"course": "Food Handlr"}), errors.InvalidFilter),
    (Request("completion_rate", filters={"course": "' OR 1=1 --"}), errors.InvalidFilter),
    (Request("completion_rate", filters={"course": ["Forklift", "Nope"]}), errors.InvalidFilter),
    (Request("completion_rate", start="last month"), errors.InvalidDateRange),
    (Request("completion_rate", start="2026-02-01", end="2026-01-01"), errors.InvalidDateRange),
    (Request("overdue_learners", start="2026-01-01"), errors.InvalidDateRange),
])
def test_refusals(internal, request_, error):
    with pytest.raises(error):
        internal.query(request_)


def test_undefined_metric_does_not_suggest_a_substitute(internal):
    with pytest.raises(errors.UndefinedMetric) as caught:
        internal.query(Request("completion"))
    assert "completion_rate" not in str(caught.value)


def test_client_sees_only_their_own_rows(acme):
    assert [r[0] for r in acme.query(Request("completion_rate", ["client"])).rows] == ["Acme"]
    assert acme.query(Request("certifications_issued")).rows == [(2,)]


def test_every_client_metric_is_isolated(tiny_path, catalog):
    """A new client-facing metric is covered by this without anyone adding a test."""
    with Warehouse(tiny_path, catalog, ClientScope("B")) as bolt:
        for metric in bolt.metrics():
            result = bolt.query(Request(metric.name, ["client"]))
            assert {row[0] for row in result.rows} <= {"Bolt"}, metric.name
            assert result.params["client_id"] == "B"


def test_another_clients_name_looks_like_a_made_up_one(acme):
    messages = []
    for name in ("Bolt", "Nobody"):
        with pytest.raises(errors.InvalidFilter) as caught:
            acme.query(Request("completion_rate", filters={"client": name}))
        messages.append(str(caught.value).replace(name, "X"))
    assert messages[0] == messages[1]


def test_client_cannot_use_internal_metrics(acme, catalog):
    visible = {m.name for m in acme.metrics()}
    hidden = [m.name for m in catalog if m.name not in visible]
    assert "customer_acquisition_cost" in hidden
    for name in hidden:
        with pytest.raises(errors.NotPermitted):
            acme.query(Request(name))


@pytest.mark.parametrize("client_id", [None, "", "  "])
def test_missing_client_id_never_means_full_access(client_id):
    with pytest.raises(ValueError):
        ClientScope(client_id)


def test_unknown_client_and_unknown_scope_fail_closed(tiny_path, catalog):
    with pytest.raises(ValueError):
        Warehouse(tiny_path, catalog, ClientScope("ZZZ"))
    with Warehouse(tiny_path, catalog, None) as warehouse, pytest.raises(TypeError):
        warehouse.query(Request("completion_rate"))


def test_values_are_bound_not_inlined(internal):
    result = internal.query(Request("completion_rate", filters={"course": "Forklift"}, start="2026-01-01"))
    assert "Forklift" not in result.sql and "2026-01-01" not in result.sql
    assert "Forklift" in result.params.values()


@pytest.mark.parametrize("sql", [
    "DELETE FROM clients",
    "CREATE TABLE x (i INT)",
    "SELECT * FROM read_csv('requirements.txt')",
    "COPY clients TO 'leak.csv'",
    "SET enable_external_access = true",
])
def test_connection_is_locked_down(internal, sql):
    """Second line of defence: holds even if bad SQL somehow reached the database."""
    with pytest.raises(duckdb.Error):
        internal._con.execute(sql)


def test_row_cap_is_reported(tiny_path, catalog):
    request = Request("certifications_issued", ["client"])
    with Warehouse(tiny_path, catalog, InternalScope(), max_rows=1) as warehouse:
        result = warehouse.query(request)
        assert len(result.rows) == 1 and result.truncated
    with Warehouse(tiny_path, catalog, InternalScope(), max_rows=2) as warehouse:
        assert not warehouse.query(request).truncated


def test_slow_query_is_stopped_and_connection_survives(tiny_path, catalog):
    with Warehouse(tiny_path, catalog, InternalScope(), timeout=0.2) as warehouse:
        with pytest.raises(errors.QueryTimeout):
            warehouse._execute("SELECT sum(a.range * b.range) FROM range(10000000) a, range(1000000) b", {})
        assert warehouse.query(Request("certifications_issued")).rows == [(4,)]


def test_result_can_be_audited(internal):
    first, second = (internal.query(Request("completion_rate")) for _ in range(2))
    assert first.query_id != second.query_id
    assert (first.metric, first.version, str(first.as_of)) == ("completion_rate", 1, "2026-06-30")
