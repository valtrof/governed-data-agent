"""MCP server: three read-only tools over one Warehouse. None of them accepts SQL.

    python -m governed.server --client C001
    python -m governed.server --internal

Whose data is visible is decided here, at startup. No tool argument can change it.
"""

import argparse
import json
import logging
import sys
from decimal import Decimal
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import ValidationError

from governed import seed
from governed.catalog import Metric, load_catalog
from governed.compiler import ClientScope, InternalScope, Request
from governed.errors import GovernanceError, InvalidArgument
from governed.warehouse import Warehouse

audit = logging.getLogger("governed.audit")

INSTRUCTIONS = """\
Answers business questions from approved metric definitions only.
Call list_metrics first. If no metric means what the user asked for, say it is not defined \
and stop. Never answer with a similar metric in its place.\
"""
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


class StrictMCPServer(MCPServer):
    """Gives every bad argument a refusal code and an audit line, including unknown ones,
    which the SDK would silently drop.

    Dropping a misnamed date filter, or an attempted client_id, would return a confident
    answer to a different question from the one that was asked.
    """

    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.input_schema = {**tool.input_schema, "additionalProperties": False}
        return tools

    async def call_tool(self, name, arguments, context=None):
        for tool in await self.list_tools():
            if tool.name == name and (unknown := set(arguments) - set(tool.input_schema["properties"])):
                return self._refuse(name, arguments, f"{name} does not accept: {', '.join(sorted(unknown))}")
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as error:
            if isinstance(error.__cause__, ValidationError):
                return self._refuse(name, arguments, str(error))
            raise

    @staticmethod
    def _refuse(name: str, arguments: dict, message: str) -> CallToolResult:
        error = InvalidArgument(message)
        _audit(tool=name, outcome=error.code, arguments=arguments)
        return _refusal(error)


def _result(payload: dict, is_error: bool = False) -> CallToolResult:
    text = TextContent(type="text", text=json.dumps(payload))
    return CallToolResult(content=[text], structured_content=payload, is_error=is_error)


def _refusal(error: GovernanceError) -> CallToolResult:
    return _result({"code": error.code, "message": str(error)}, is_error=True)


def _audit(**record) -> None:
    audit.info(json.dumps(record, default=str))


def _summary(metric: Metric) -> dict:
    return {
        "name": metric.name,
        "description": metric.description,
        "unit": metric.unit,
        "dimensions": list(metric.dimensions),
        "accepts_dates": metric.supports_dates,
        "high_impact": metric.high_impact,
    }


def create_server(warehouse: Warehouse) -> MCPServer:
    server = StrictMCPServer("governed-metrics", instructions=INSTRUCTIONS)

    @server.tool(annotations=READ_ONLY)
    def list_metrics() -> CallToolResult:
        """List every approved metric you may query, with its exact definition.

        If none of them means what the user asked for, the answer is that the metric is not
        defined. Do not use the closest one instead.
        """
        metrics = [_summary(m) for m in warehouse.metrics()]
        return _result({"as_of": warehouse.as_of.isoformat(), "metrics": metrics})

    @server.tool(annotations=READ_ONLY)
    def describe_metric(metric: str) -> CallToolResult:
        """Show one metric's definition, owner, version and valid filter values.

        Call this before filtering, because filter values must match exactly.
        """
        try:
            found, values = warehouse.describe(metric)
        except GovernanceError as error:
            return _refusal(error)
        return _result(
            _summary(found) | {"owner": found.owner, "version": found.version, "filter_values": values}
        )

    @server.tool(annotations=READ_ONLY)
    def query_metric(
        metric: str,
        dimensions: list[str] | None = None,
        filters: dict[str, str | list[str]] | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> CallToolResult:
        """Calculate one approved metric.

        dimensions: names to break the result down by, such as ["course"].
        filters: exact values per dimension, such as {"region": ["West", "South"]}.
        start, end: dates like 2026-03-31, both included. Omit both for all time.
            Metrics with accepts_dates false describe the as_of date and take neither.

        A null value means the metric is undefined for that group, not zero. If truncated is
        true, some rows are missing, so do not total them.
        """
        request = Request(metric, dimensions or (), filters or {}, start, end)
        try:
            result = warehouse.query(request)
        except GovernanceError as error:
            _audit(tool="query_metric", outcome=error.code, request=vars(request))
            return _refusal(error)
        _audit(
            tool="query_metric", outcome="ok", query_id=result.query_id, metric=result.metric,
            version=result.version, rows=len(result.rows), sql=result.sql, params=result.params,
        )
        rows = [
            {c: float(v) if isinstance(v, Decimal) else v for c, v in zip(result.columns, row)}
            for row in result.rows
        ]
        return _result({
            "query_id": result.query_id,
            "metric": result.metric,
            "version": result.version,
            "unit": result.unit,
            "as_of": result.as_of.isoformat(),
            "rows": rows,
            "truncated": result.truncated,
            "sql": result.sql,
            "high_impact": result.high_impact,
        })

    return server


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m governed.server")
    parser.add_argument("--db", type=Path, default=seed.DEFAULT_PATH)
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--client", metavar="ID", help="serve only this client's data")
    who.add_argument("--internal", action="store_true", help="serve all data and internal metrics")
    args = parser.parse_args()
    if not args.db.exists():
        parser.error(f"{args.db} not found; build it with: python -m governed.seed")

    # stdout carries the MCP protocol, so logs must go to stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    try:
        scope = InternalScope() if args.internal else ClientScope(args.client)
        warehouse = Warehouse(args.db, load_catalog(), scope)
    except ValueError as error:
        parser.error(str(error))
    with warehouse:
        create_server(warehouse).run("stdio")


if __name__ == "__main__":
    main()
