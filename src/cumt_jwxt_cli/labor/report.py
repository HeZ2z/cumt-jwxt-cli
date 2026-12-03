"""Pure labor-education warning text report generation."""

from __future__ import annotations

from cumt_jwxt_cli.models import LaborWarningResult

_MISSING = "--"


def build_labor_text_summary(result: LaborWarningResult) -> str:
    """Build a concise terminal summary of labor-education hour requirements."""

    lines = [f"CUMT 劳育预警（统计日期：{result.snapshot_at or _MISSING}）"]
    if not result.stats:
        lines.append("（无数据）")
        return "\n".join(lines)

    for stat in result.stats:
        lines.append(
            f"- {stat.name}：要求 {_hours(stat.required_hours)} 学时，"
            f"已获 {_hours(stat.earned_hours)}，"
            f"相差 {_hours(stat.remaining_hours)}"
        )
    lines.append(f"预警状态：{_status(result.meets_requirement)}")
    return "\n".join(lines)


def _hours(value: str | None) -> str:
    return value if value else _MISSING


def _status(value: bool | None) -> str:
    if value is True:
        return "已达到要求"
    if value is False:
        return "未达到要求"
    return _MISSING
