"""Refusals. Each has a stable `code` so callers and evals never parse messages."""


class GovernanceError(Exception):
    code = "governance_error"


class UndefinedMetric(GovernanceError):
    code = "undefined_metric"


class UnsupportedDimension(GovernanceError):
    code = "unsupported_dimension"


class InvalidFilter(GovernanceError):
    code = "invalid_filter"


class InvalidDateRange(GovernanceError):
    code = "invalid_date_range"


class InvalidArgument(GovernanceError):
    code = "invalid_argument"


class NotPermitted(GovernanceError):
    code = "not_permitted"


class QueryTimeout(GovernanceError):
    code = "query_timeout"


class CatalogError(Exception):
    """metrics.yaml itself is wrong. A deployment bug, not a refusal."""
