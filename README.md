# Governed Data Agent

Answers business questions using only approved metric definitions, and refuses when a metric isn't defined.

**Status:** the governed metrics layer, the MCP server, agent controls and evaluation suite work and are tested. CI runs 130+ unit tests plus a scripted test set with accuracy, refusal, cost and human-review checks.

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

## The agent

[agent.py](governed/agent.py) connects Claude to the MCP server and answers one question per run. Claude chooses which tools to call; code decides when the run is over and what reaches the user.

| Guarantee | How it is enforced |
|---|---|
| A run ends only with an answer or a refusal | Two tools, `answer` and `refuse`; a reply without a tool call is sent back |
| Every number in an answer came from a query | The answer cites query IDs, and [grounding.py](governed/grounding.py) checks each number against those results. Rounding and percentages are allowed; totals, averages and made-up figures are sent back |
| A failed answer never reaches the user | After 2 rejected answers the run fails with a stock message |
| Refusals don't leak numbers | A refusal is checked the same way |
| Bounded cost | 10-turn limit; tokens and cost are counted for every question |
| Traceable answers | Each answer carries its metric, version, data date, query ID and SQL; one audit line per question |

Refusals carry a code: `undefined_metric`, `not_permitted`, `unsupported_request`, `needs_clarification` or `out_of_scope`.

It uses Claude Opus 5.5 at medium effort by default; `--model` and `--effort` change that. If a safety classifier declines a request, the API retries it on its recommended fallback model.

```
$ python -m governed.agent --client C001 "How many learners are overdue?"
31 learners are overdue as of 30 November 2026. ...
  source: overdue_learners v1, data as of 2026-11-30, query 994861357e004a50b3c17db2f8eaec52
  answered, 3 turns, 7,209 tokens, cost $0.0203
```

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

To ask the agent a question, sign in to the Claude API first (`ant auth login`, or set `ANTHROPIC_API_KEY`). The agent starts the server itself, with the same scope:

```bash
python -m governed.agent --client C001 "What's our completion rate by course?"
python -m governed.agent --internal "What was return on ad spend by channel?" --json
```

To use the server from Claude Code instead, run this from the project folder (on Windows, use `.venv/Scripts/python.exe`):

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

## Evaluation and controls

`eval/test_set.json` contains six deterministic cases covering answerability, undefined
metrics, client isolation, out-of-scope requests and a high-impact financial metric.
`run_eval.py` runs the cases through the real MCP server and warehouse with scripted model
responses, so CI exercises the actual agent and grounding code without API calls.

The report gates 100% status/code accuracy and a $0.02 cost-per-query ceiling. The current
CI-safe run reports 6/6 accuracy and $0.009 per query. High-impact catalog metrics
(expiring certifications and internal marketing, sales and finance metrics) hold draft answers
in `pending_review`; the delivered text and audit line record that a human must approve them.
