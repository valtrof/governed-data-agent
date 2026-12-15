"""Read-only, bounded execution. One Warehouse serves one scope for its whole life."""

import threading
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb

from governed.catalog import MONTH, Catalog, Metric
from governed.compiler import ClientScope, Request, Scope, check_access, compile_request, dimension_sql
from governed.errors import InvalidFilter, QueryTimeout

MAX_ROWS = 200
TIMEOUT_SECONDS = 5.0
MAX_DIMENSION_VALUES = 50


@dataclass(frozen=True)
class Result:
    query_id: str
    metric: str
    version: int
    unit: str
    as_of: date
    columns: list[str]
    rows: list[tuple]
    truncated: bool
    sql: str
    params: dict
    high_impact: bool


class Warehouse:
    """The scope is fixed here, by trusted startup code, and is never a query argument."""

    def __init__(
        self, path: str | Path, catalog: Catalog, scope: Scope,
        max_rows: int = MAX_ROWS, timeout: float = TIMEOUT_SECONDS,
    ):
        self._catalog = catalog
        self._scope = scope
        self._max_rows = max_rows
        self._timeout = timeout
        self._lock = threading.Lock()
        self._con = duckdb.connect(
            str(path), read_only=True,
            config={"enable_external_access": "false", "lock_configuration": "true"},
        )
        try:
            self.as_of: date = self._con.execute("SELECT as_of FROM snapshot").fetchone()[0]
            if isinstance(scope, ClientScope) and not self._con.execute(
                "SELECT 1 FROM clients WHERE client_id = ?", [scope.client_id]
            ).fetchone():
                raise ValueError("ClientScope refers to a client that does not exist")
        except BaseException:
            self._con.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self._con.close()

    def metrics(self) -> list[Metric]:
        """Metrics this scope may query."""
        if isinstance(self._scope, ClientScope):
            return [m for m in self._catalog if m.audience == "client"]
        return list(self._catalog)

    def describe(self, name: str) -> tuple[Metric, dict[str, list[str]]]:
        """A metric and the filter values this scope has data for, so callers need not guess them.

        Lists longer than MAX_DIMENSION_VALUES are cut to that length.
        """
        metric = self._catalog.get(name)
        check_access(metric, self._scope)
        values = {}
        for dimension in metric.dimensions:
            if dimension != MONTH:
                found = {v for c in metric.components for v in self._values(c, dimension)}
                values[dimension] = sorted(found)[:MAX_DIMENSION_VALUES]
        return metric, values

    def query(self, request: Request) -> Result:
        # One extra row tells us whether the cap cut anything off.
        compiled = compile_request(self._catalog, request, self._scope, self.as_of, self._max_rows + 1)
        metric = compiled.metric
        self._check_filter_values(metric, compiled.filters)
        columns, rows = self._execute(compiled.sql, compiled.params)
        return Result(
            query_id=uuid.uuid4().hex,
            metric=metric.name,
            version=metric.version,
            unit=metric.unit,
            as_of=self.as_of,
            columns=columns,
            rows=rows[:self._max_rows],
            truncated=len(rows) > self._max_rows,
            sql=compiled.sql,
            params=compiled.params,
            high_impact=metric.high_impact,
        )

    def _check_filter_values(self, metric: Metric, filters: dict[str, list[str]]) -> None:
        """Refuse a misspelled value instead of reporting a confident zero for it.

        The lookup is scoped, so another client's name fails exactly like a made-up one.
        """
        for name, values in filters.items():
            for value in values:
                if not any(self._value_exists(c, name, value) for c in metric.components):
                    raise InvalidFilter(f"no data found for {name} = {value!r}")

    def _value_exists(self, component: Metric, name: str, value: str) -> bool:
        where, params = self._scope_sql(component)
        sql = (
            f"SELECT 1 FROM {component.source.from_sql} "
            f"WHERE {where} AND {dimension_sql(component, name)} = $value LIMIT 1"
        )
        return bool(self._execute(sql, params | {"value": value})[1])

    def _values(self, component: Metric, name: str) -> list[str]:
        where, params = self._scope_sql(component)
        sql = (
            f"SELECT DISTINCT {dimension_sql(component, name)} FROM {component.source.from_sql} "
            f"WHERE {where} ORDER BY 1 LIMIT {MAX_DIMENSION_VALUES}"
        )
        return [value for (value,) in self._execute(sql, params)[1]]

    def _scope_sql(self, component: Metric) -> tuple[str, dict]:
        if isinstance(self._scope, ClientScope):
            return f"{component.source.client_column} = $client_id", {"client_id": self._scope.client_id}
        return "true", {}

    def _execute(self, sql: str, params: dict) -> tuple[list[str], list[tuple]]:
        # One query at a time: parallel callers would overwrite each other's pending
        # result on the shared connection, and a timeout would interrupt the wrong query.
        with self._lock:
            timer = threading.Timer(self._timeout, self._con.interrupt)
            timer.start()
            try:
                cursor = self._con.execute(sql, params)
                return [c[0] for c in cursor.description], cursor.fetchall()
            except duckdb.InterruptException:
                raise QueryTimeout(f"query exceeded {self._timeout}s") from None
            finally:
                timer.cancel()
