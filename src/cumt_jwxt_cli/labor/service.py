"""Labor-education warning query business orchestration."""

from __future__ import annotations

from cumt_jwxt_cli.labor.query_fetch import query_labor_warning
from cumt_jwxt_cli.models import AppConfig, LaborWarningResult


def run_labor_query(config: AppConfig, client: object) -> LaborWarningResult:
    """Fetch the cumulative labor warning without touching state."""

    return query_labor_warning(config, client)
