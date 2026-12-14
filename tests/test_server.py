"""The tools, called through a real MCP client."""

import asyncio
import json
import logging
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters, stdio_client

from governed.compiler import InternalScope, Request
from governed.server import create_server
from governed.warehouse import Warehouse

ROOT = Path(__file__).parents[1]


def call(target, tool, **arguments):
    async def go():
        async with Client(target) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(go())


def test_tools_are_read_only_and_take_no_sql_or_scope(acme):
    async def go():
        async with Client(create_server(acme)) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(go())}
    assert {name: set(t.input_schema["properties"]) for name, t in tools.items()} == {
        "list_metrics": set(),
        "describe_metric": {"metric"},
        "query_metric": {"metric", "dimensions", "filters", "start", "end"},
    }
    for tool in tools.values():
        assert tool.annotations.read_only_hint
        assert tool.input_schema["additionalProperties"] is False


def test_list_metrics_shows_only_what_the_scope_may_use(acme, internal):
    def names(warehouse):
        return {m["name"] for m in call(create_server(warehouse), "list_metrics").structured_content["metrics"]}

    assert "completion_rate" in names(acme)
    assert "marketing_spend" not in names(acme)
    assert "marketing_spend" in names(internal)


def test_describe_metric_lists_only_the_clients_own_values(acme):
    details = call(create_server(acme), "describe_metric", metric="completion_rate").structured_content
    assert (details["owner"], details["version"]) == ("Product", 1)
    assert details["filter_values"] == {
        "course": ["Food Handler", "Forklift"], "category": ["Food", "Safety"],
        "client": ["Acme"], "region": ["West"],
    }


def test_describe_ratio_combines_values_from_both_sides(internal):
    details = call(create_server(internal), "describe_metric", metric="return_on_ad_spend").structured_content
    assert details["filter_values"] == {"channel": ["organic", "search", "social"]}


def test_query_returns_rows_and_provenance(internal):
    result = call(
        create_server(internal), "query_metric",
        metric="marketing_spend", dimensions=["channel"], start="2026-01-01", end="2026-01-31",
    )
    payload = result.structured_content
    assert not result.is_error
    assert payload["rows"] == [{"channel": "search", "value": 50.0}]
    assert payload["as_of"] == "2026-06-30" and payload["query_id"] and "SELECT" in payload["sql"]
    assert json.loads(result.content[0].text) == payload  # clients may read either form


@pytest.mark.parametrize("tool, arguments, code", [
    ("query_metric", {"metric": "engagement"}, "undefined_metric"),
    ("query_metric", {"metric": "marketing_spend"}, "not_permitted"),
    ("query_metric", {"metric": "completion_rate", "filters": {"client": "Bolt"}}, "invalid_filter"),
    ("query_metric", {"metric": "completion_rate", "client_id": "B"}, "invalid_argument"),
    ("query_metric", {"metric": "completion_rate", "start_date": "2026-01-01"}, "invalid_argument"),
    ("query_metric", {"metric": "completion_rate", "filters": {"course": 5}}, "invalid_argument"),
    ("query_metric", {}, "invalid_argument"),
    ("describe_metric", {"metric": "engagement"}, "undefined_metric"),
    ("describe_metric", {"metric": "marketing_spend"}, "not_permitted"),
])
def test_refusals_are_errors_with_a_code(acme, tool, arguments, code):
    result = call(create_server(acme), tool, **arguments)
    assert result.is_error
    assert result.structured_content["code"] == code


def test_every_query_attempt_is_audited(acme, caplog):
    server = create_server(acme)
    with caplog.at_level(logging.INFO, "governed.audit"):
        ok = call(server, "query_metric", metric="completion_rate").structured_content
        call(server, "query_metric", metric="engagement")
        call(server, "query_metric", metric="completion_rate", client_id="B")
        call(server, "query_metric", metric=5)
    records = [json.loads(r.message) for r in caplog.records if r.name == "governed.audit"]
    assert [r["outcome"] for r in records] == ["ok", "undefined_metric", "invalid_argument", "invalid_argument"]
    assert records[0]["query_id"] == ok["query_id"]
    assert records[0]["params"] == {"client_id": "A"}


def test_parallel_queries_do_not_mix_results(seeded_path, catalog):
    """Models issue parallel tool calls, and the SDK runs them on separate threads."""
    requests = [Request(m.name) for m in catalog] * 10
    with Warehouse(seeded_path, catalog, InternalScope()) as warehouse:
        expected = [warehouse.query(r).rows for r in requests]
        with ThreadPoolExecutor(8) as pool:
            actual = list(pool.map(lambda r: warehouse.query(r).rows, requests))
    assert actual == expected


def test_over_stdio(tiny_path, tmp_path):
    """The real process: protocol on stdout, audit log on stderr."""
    log = tmp_path / "stderr.txt"
    params = StdioServerParameters(
        command=sys.executable, cwd=ROOT,
        args=["-m", "governed.server", "--db", str(tiny_path), "--client", "A"],
    )
    with log.open("w", encoding="utf-8") as errlog:
        result = call(stdio_client(params, errlog), "query_metric", metric="completion_rate", dimensions=["client"])
    assert result.structured_content["rows"] == [{"client": "Acme", "value": 0.5}]
    lines = [line for line in log.read_text(encoding="utf-8").splitlines() if "governed.audit" in line]
    assert len(lines) == 1 and result.structured_content["query_id"] in lines[0]


@pytest.mark.parametrize("args", [
    [],
    ["--client", "A", "--internal"],
    ["--client", ""],
    ["--client", "ZZZ"],
])
def test_server_will_not_start_without_one_valid_scope(tiny_path, args):
    done = subprocess.run(
        [sys.executable, "-m", "governed.server", "--db", str(tiny_path), *args],
        cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 2, done.stderr
