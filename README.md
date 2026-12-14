# Governed Data Agent

Answers business questions using only approved metric definitions, and refuses when a metric isn't defined.

**Status:** the governed metrics layer and the MCP server work and are tested. The agent and the evaluation suite are not built yet.

## How it works

Callers never write SQL. They name a metric, dimensions, filters and dates, and the compiler builds the query from [metrics.yaml](governed/metrics.yaml). "Approved definitions only" is therefore enforced by code, not by a prompt.

```
MCP tool call -> catalog lookup -> compiler -> read-only DuckDB -> rows + SQL + metric version
                       |
                       +-> refusal with a stable code (undefined_metric, not_permitted, ...)
```

| Guarantee | How it is enforced |
|---|---|
| Only approved metrics | Names are looked up in the catalog; unknown ones are refused, with no suggested substitute |
| No SQL injection | Values are bound parameters; names must match the catalog |
| Client isolation | Scope is fixed when the server starts, and is never a tool argument |
| No ignored arguments | A tool call with an unknown argument is refused, not answered without it |
| Read-only | Read-only connection, with external file access off and settings locked |
| Bounded cost | Row cap (reported when hit) and query timeout |
| No confident zeros | A filter value that matches no data is refused |

Ratio metrics such as return on ad spend aggregate each side before joining, so rows are not double-counted.

## MCP tools

| Tool | Returns |
|---|---|
| `list_metrics` | The metrics this user may query, with definitions and dimensions |
| `describe_metric` | One metric's owner, version and valid filter values |
| `query_metric` | Rows, with the query ID, metric version, snapshot date and SQL |

Refusals come back as tool errors with a stable `code`. Every call to `query_metric` writes one JSON audit line to stderr, refusals included.

## Run it

Use a virtual environment: the server needs version 2 of the `mcp` package.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m governed.seed          # builds warehouse.duckdb
python -m pytest
```

Start the server for one client, or for an employee. It will not start without one of the two:

```bash
python -m governed.server --client C001
python -m governed.server --internal
```

To use it from Claude Code, run this from the project folder (on Windows, use `.venv/Scripts/python.exe`):

```bash
claude mcp add governed-metrics -e PYTHONPATH="$PWD" -- "$PWD/.venv/bin/python" -m governed.server --db "$PWD/warehouse.duckdb" --client C001
```

Over stdio, whoever starts the server chooses the scope, so the launcher must be trusted. A shared deployment would run over HTTP and take the client ID from a verified access token.

### From Python

```python
from governed.catalog import load_catalog
from governed.compiler import ClientScope, Request
from governed.warehouse import Warehouse

with Warehouse("warehouse.duckdb", load_catalog(), ClientScope("C001")) as warehouse:
    result = warehouse.query(Request("completion_rate", dimensions=["course"]))
    print(result.rows)
    print(result.sql)
```

All data is synthetic. Every company name and number is invented.
