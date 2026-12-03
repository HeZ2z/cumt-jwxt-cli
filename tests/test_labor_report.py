"""Labor warning text report tests."""

from cumt_jwxt_cli.labor.report import build_labor_text_summary
from cumt_jwxt_cli.models import LaborRequirementStat, LaborWarningResult


def test_build_labor_text_summary_formats_hours_and_status() -> None:
    result = LaborWarningResult(
        snapshot_at="2026年12月3日",
        stats=(
            LaborRequirementStat("劳育理论", "6", "6", "0"),
            LaborRequirementStat("劳育实践", "26", "24", "2"),
        ),
        meets_requirement=False,
    )

    text = build_labor_text_summary(result)

    assert "CUMT 劳育预警（统计日期：2026年12月3日）" in text
    assert "劳育理论：要求 6 学时，已获 6，相差 0" in text
    assert "劳育实践：要求 26 学时，已获 24，相差 2" in text
    assert "预警状态：未达到要求" in text


def test_build_labor_text_summary_shows_missing_values() -> None:
    result = LaborWarningResult(
        snapshot_at=None,
        stats=(LaborRequirementStat("劳育理论", None, None, None),),
        meets_requirement=None,
    )

    text = build_labor_text_summary(result)

    assert "统计日期：--" in text
    assert "劳育理论：要求 -- 学时，已获 --，相差 --" in text
    assert "预警状态：--" in text


def test_build_labor_text_summary_without_data() -> None:
    result = LaborWarningResult(
        snapshot_at="2026年12月3日",
        stats=(),
        meets_requirement=None,
    )

    text = build_labor_text_summary(result)

    assert "（无数据）" in text
    assert "预警状态" not in text


def test_build_labor_text_summary_marks_met_requirement() -> None:
    result = LaborWarningResult(
        snapshot_at="2026年12月3日",
        stats=(LaborRequirementStat("劳育理论", "6", "6", "0"),),
        meets_requirement=True,
    )

    assert "预警状态：已达到要求" in build_labor_text_summary(result)
