"""Loads metrics.yaml and rejects a malformed catalog at startup, not at query time."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from governed.errors import CatalogError, UndefinedMetric

DEFAULT_PATH = Path(__file__).with_name("metrics.yaml")
AUDIENCES = ("client", "internal")
MONTH = "month"  # derived from a metric's time_column, so sources don't define it

_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")
_SOURCE_KEYS = {"from", "client_column", "dimensions"}
_COMMON_KEYS = {"version", "owner", "audience", "unit", "description", "dimensions"}
_OPTIONAL_KEYS = {"high_impact"}
_SIMPLE_KEYS = _COMMON_KEYS | _OPTIONAL_KEYS | {"source", "sql", "base_filter", "time_column"}
_RATIO_KEYS = _COMMON_KEYS | _OPTIONAL_KEYS | {"numerator", "denominator"}


@dataclass(frozen=True)
class Source:
    name: str
    from_sql: str
    dimensions: dict[str, str]
    client_column: str | None = None


@dataclass(frozen=True)
class Metric:
    """Either simple (source + sql) or a ratio of two simple metrics."""

    name: str
    version: int
    owner: str
    audience: str
    unit: str
    description: str
    dimensions: tuple[str, ...]
    source: Source | None = None
    sql: str | None = None
    base_filter: str | None = None
    time_column: str | None = None
    numerator: "Metric | None" = None
    denominator: "Metric | None" = None
    high_impact: bool = False

    @property
    def is_ratio(self) -> bool:
        return self.numerator is not None

    @property
    def components(self) -> tuple["Metric", ...]:
        """The simple metrics that are actually queried."""
        return (self.numerator, self.denominator) if self.is_ratio else (self,)

    @property
    def supports_dates(self) -> bool:
        return all(c.time_column for c in self.components)


class Catalog:
    def __init__(self, metrics: dict[str, Metric]):
        self._metrics = metrics

    def __iter__(self):
        return iter(self._metrics.values())

    def get(self, name: str) -> Metric:
        # Deliberately no "did you mean": a suggested near-match invites the model to
        # answer a different question from the one that was asked.
        if not isinstance(name, str) or name not in self._metrics:
            raise UndefinedMetric(f"metric {name!r} has no approved definition")
        return self._metrics[name]


def _check_keys(what: str, spec: dict, allowed: set, required: set) -> None:
    if not isinstance(spec, dict):
        raise CatalogError(f"{what}: expected a mapping")
    if unknown := set(spec) - allowed:
        raise CatalogError(f"{what}: unknown keys {sorted(unknown)}")
    if missing := required - set(spec):
        raise CatalogError(f"{what}: missing keys {sorted(missing)}")


def _check_identifier(what: str, name: str) -> None:
    if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
        raise CatalogError(f"{what}: {name!r} must be a lower_snake_case identifier")


def _load_source(name: str, spec: dict) -> Source:
    _check_keys(f"source {name}", spec, _SOURCE_KEYS, {"from", "dimensions"})
    for dimension in spec["dimensions"]:
        _check_identifier(f"source {name}", dimension)
        if dimension == MONTH:
            raise CatalogError(f"source {name}: {MONTH!r} is derived and cannot be defined")
    return Source(name, spec["from"], dict(spec["dimensions"]), spec.get("client_column"))


def _common(name: str, spec: dict) -> dict:
    if spec["audience"] not in AUDIENCES:
        raise CatalogError(f"metric {name}: audience must be one of {AUDIENCES}")
    if not isinstance(spec.get("high_impact", False), bool):
        raise CatalogError(f"metric {name}: high_impact must be true or false")
    return {k: spec[k] for k in _COMMON_KEYS - {"dimensions"}} | {
        "name": name,
        "dimensions": tuple(spec["dimensions"]),
        "high_impact": spec.get("high_impact", False),
    }


def _load_simple(name: str, spec: dict, sources: dict[str, Source]) -> Metric:
    _check_keys(f"metric {name}", spec, _SIMPLE_KEYS, _COMMON_KEYS | {"source", "sql"})
    if spec["source"] not in sources:
        raise CatalogError(f"metric {name}: unknown source {spec['source']!r}")
    source = sources[spec["source"]]
    if spec["audience"] == "client" and not source.client_column:
        raise CatalogError(
            f"metric {name}: client-facing, but source {source.name} has no client_column to isolate on"
        )
    for dimension in spec["dimensions"]:
        if dimension == MONTH:
            if not spec.get("time_column"):
                raise CatalogError(f"metric {name}: {MONTH!r} needs a time_column")
        elif dimension not in source.dimensions:
            raise CatalogError(f"metric {name}: source {source.name} has no dimension {dimension!r}")
    return Metric(
        **_common(name, spec),
        source=source,
        sql=spec["sql"],
        base_filter=spec.get("base_filter"),
        time_column=spec.get("time_column"),
    )


def _load_ratio(name: str, spec: dict, simple: dict[str, Metric]) -> Metric:
    _check_keys(f"metric {name}", spec, _RATIO_KEYS, _RATIO_KEYS)
    parts = []
    for role in ("numerator", "denominator"):
        part = simple.get(spec[role])
        if part is None:
            raise CatalogError(f"metric {name}: {role} {spec[role]!r} is not a simple metric")
        if spec["audience"] == "client" and part.audience != "client":
            raise CatalogError(f"metric {name}: client-facing, but {part.name} is internal")
        if unshared := set(spec["dimensions"]) - set(part.dimensions):
            raise CatalogError(f"metric {name}: {part.name} lacks dimensions {sorted(unshared)}")
        parts.append(part)
    return Metric(**_common(name, spec), numerator=parts[0], denominator=parts[1])


def load_catalog(path: str | Path = DEFAULT_PATH) -> Catalog:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    _check_keys("catalog", raw, {"sources", "metrics"}, {"sources", "metrics"})
    for name in raw["metrics"]:
        _check_identifier("metric", name)

    sources = {name: _load_source(name, spec) for name, spec in raw["sources"].items()}
    ratios = {n for n, spec in raw["metrics"].items() if isinstance(spec, dict) and "numerator" in spec}
    simple = {n: _load_simple(n, s, sources) for n, s in raw["metrics"].items() if n not in ratios}
    return Catalog({
        n: _load_ratio(n, s, simple) if n in ratios else simple[n]
        for n, s in raw["metrics"].items()
    })
