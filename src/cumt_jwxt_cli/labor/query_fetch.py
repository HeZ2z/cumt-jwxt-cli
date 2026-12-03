"""Transport and parsing helpers for labor-education warning queries."""

from __future__ import annotations

from cumt_jwxt_cli.client.http import ensure_authenticated_response
from cumt_jwxt_cli.errors import ParseError, QueryError, SessionExpiredError
from cumt_jwxt_cli.models import (
    AppConfig,
    LaborRequirementStat,
    LaborWarningResult,
)

LABOR_WARNING_PATH = "/xssxgl/lyyjcx_cxLyyjcxIndex.html"
# The jqGrid backing the page calls the index path with doType=query; the
# N545030 menu code is not required for the data endpoint.
LABOR_WARNING_PARAMS = {"doType": "query"}

_STAT_FIELDS = (
    ("劳育理论", "llyqxs", "llyhxs", "llwhxs"),
    ("劳育实践", "sjyqxs", "sjyhxs", "sjwhxs"),
)


def query_labor_warning(config: AppConfig, client: object) -> LaborWarningResult:
    """Fetch the cumulative labor-education warning summary."""

    response = client.get(LABOR_WARNING_PATH, params=dict(LABOR_WARNING_PARAMS))
    ensure_authenticated_response(response, "labor warning")
    try:
        payload = response.json()
    except ValueError as exc:
        raise ParseError("JWXT labor warning response is not valid JSON.") from exc
    return parse_labor_warning(payload)


def parse_labor_warning(payload: object) -> LaborWarningResult:
    """Parse the jqGrid payload into the warning summary.

    The page returns one row per student carrying aggregate theory and practice
    hours. Some deployments expose per-type columns instead; those are ignored
    because the cumulative summary is the stable part of the response.
    """

    if not isinstance(payload, dict):
        raise ParseError("Labor warning payload must be an object.")
    items = payload.get("items")
    if not isinstance(items, list):
        raise ParseError("Labor warning payload must contain items.")
    if not items:
        return LaborWarningResult(snapshot_at=None, stats=(), meets_requirement=None)
    row = items[0]
    if not isinstance(row, dict):
        raise ParseError("Labor warning item must be an object.")

    stats = tuple(
        LaborRequirementStat(
            name=name,
            required_hours=_text(row, required_key),
            earned_hours=_text(row, earned_key),
            remaining_hours=_text(row, remaining_key),
        )
        for name, required_key, earned_key, remaining_key in _STAT_FIELDS
    )
    return LaborWarningResult(
        snapshot_at=_text(row, "dateDigit") or _text(row, "date"),
        stats=stats,
        meets_requirement=_passed(row.get("yjzt")),
    )


def is_labor_session_query_failure(exc: QueryError) -> bool:
    """Return whether a query failure likely indicates an expired session."""

    return isinstance(exc, SessionExpiredError)


def _text(row: dict[object, object], key: str) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    text = str(value).strip()
    if text in {"", "--", "None", "null"}:
        return None
    return text


def _passed(value: object) -> bool | None:
    text = "" if value is None else str(value).strip()
    if text == "1":
        return True
    if text == "0":
        return False
    return None
