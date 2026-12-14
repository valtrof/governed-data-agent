"""Turns a metric request into SQL.

Names (metrics, dimensions) are looked up in the catalog; values are always bound
parameters. No caller-supplied text ever becomes SQL.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from governed.catalog import MONTH, Catalog, Metric
from governed.errors import InvalidDateRange, InvalidFilter, NotPermitted, UnsupportedDimension


@dataclass(frozen=True)
class ClientScope:
    """A client administrator, who may only ever see their own organization's rows."""

    client_id: str

    def __post_init__(self):
        if not isinstance(self.client_id, str) or not self.client_id.strip():
            raise ValueError("ClientScope needs a client_id")


@dataclass(frozen=True)
class InternalScope:
    """An employee. A separate type, so a missing client_id can never mean "see everything"."""


Scope = ClientScope | InternalScope


@dataclass(frozen=True)
class Request:
    metric: str
    dimensions: Sequence[str] = ()
    filters: Mapping[str, str | Sequence[str]] = field(default_factory=dict)
    start: date | str | None = None  # inclusive
    end: date | str | None = None  # inclusive


@dataclass(frozen=True)
class Compiled:
    metric: Metric
    filters: dict[str, list[str]]
    sql: str
    params: dict


def dimension_sql(component: Metric, name: str) -> str:
    if name == MONTH:
        return f"strftime({component.time_column}, '%Y-%m')"
    return component.source.dimensions[name]


def check_access(metric: Metric, scope: Scope) -> None:
    if not isinstance(scope, (ClientScope, InternalScope)):
        raise TypeError(f"unknown scope {scope!r}")
    if isinstance(scope, ClientScope) and metric.audience != "client":
        raise NotPermitted(f"metric {metric.name!r} is not available to client users")


def _check_dimension(metric: Metric, name: str) -> None:
    if name not in metric.dimensions:
        raise UnsupportedDimension(
            f"{metric.name} cannot be broken down or filtered by {name!r}; "
            f"supported: {', '.join(metric.dimensions)}"
        )


def _normalize_filters(metric: Metric, filters: Mapping) -> dict[str, list[str]]:
    result = {}
    for name, value in filters.items():
        _check_dimension(metric, name)
        values = [value] if isinstance(value, str) else value
        if not isinstance(values, (list, tuple)) or not values or not all(isinstance(v, str) for v in values):
            raise InvalidFilter(f"filter {name!r} must be a string or a non-empty list of strings")
        result[name] = list(values)
    return result


def _parse_date(label: str, value: date | str | None) -> date | None:
    if value is None or type(value) is date:
        return value
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise InvalidDateRange(f"{label} must be a date like 2026-03-31, got {value!r}") from None


def _component_sql(
    component: Metric, dimensions: list[str], filters: dict, start: date | None, end: date | None, scope: Scope,
) -> str:
    where = []
    if isinstance(scope, ClientScope):
        where.append(f"{component.source.client_column} = $client_id")
    if component.base_filter:
        where.append(f"({component.base_filter})")
    for name, values in filters.items():
        marks = ", ".join(f"$f_{name}_{i}" for i in range(len(values)))
        where.append(f"{dimension_sql(component, name)} IN ({marks})")
    if start:
        where.append(f"{component.time_column} >= $start_date")
    if end:
        where.append(f"{component.time_column} <= $end_date")

    select = [f"{dimension_sql(component, d)} AS {d}" for d in dimensions]
    select.append(f"{component.sql} AS value")
    sql = f"SELECT {', '.join(select)}\nFROM {component.source.from_sql}"
    if where:
        sql += "\nWHERE " + "\n  AND ".join(where)
    if dimensions:
        sql += "\nGROUP BY " + _ordinals(dimensions)
    return sql


def _ordinals(dimensions: list[str]) -> str:
    return ", ".join(str(i + 1) for i in range(len(dimensions)))


def compile_request(catalog: Catalog, request: Request, scope: Scope, as_of: date, limit: int) -> Compiled:
    metric = catalog.get(request.metric)
    check_access(metric, scope)

    if isinstance(request.dimensions, str):
        raise UnsupportedDimension("dimensions must be a list of names")
    dimensions = list(dict.fromkeys(request.dimensions))
    for name in dimensions:
        _check_dimension(metric, name)
    filters = _normalize_filters(metric, request.filters)

    start, end = _parse_date("start", request.start), _parse_date("end", request.end)
    if (start or end) and not metric.supports_dates:
        raise InvalidDateRange(f"{metric.name} is a current-state metric and takes no date range")
    if start and end and start > end:
        raise InvalidDateRange(f"start {start} is after end {end}")

    parts = [_component_sql(c, dimensions, filters, start, end, scope) for c in metric.components]
    if metric.is_ratio:
        # Aggregate each side before joining: joining raw orders to raw spend would
        # multiply rows and inflate both totals. FULL JOIN keeps groups found on one side.
        join = f"FULL JOIN den USING ({', '.join(dimensions)})" if dimensions else "CROSS JOIN den"
        columns = [*dimensions, "coalesce(num.value, 0) * 1.0 / nullif(den.value, 0) AS value"]
        sql = (
            f"WITH num AS (\n{parts[0]}\n), den AS (\n{parts[1]}\n)\n"
            f"SELECT {', '.join(columns)}\nFROM num {join}"
        )
    else:
        sql = parts[0]
    if dimensions:
        sql += "\nORDER BY " + _ordinals(dimensions)
    sql += f"\nLIMIT {int(limit)}"

    params = {f"f_{name}_{i}": v for name, values in filters.items() for i, v in enumerate(values)}
    if isinstance(scope, ClientScope):
        params["client_id"] = scope.client_id
    if start:
        params["start_date"] = start
    if end:
        params["end_date"] = end
    if "$as_of" in sql:  # DuckDB rejects parameters the statement doesn't use
        params["as_of"] = as_of
    return Compiled(metric, filters, sql, params)
