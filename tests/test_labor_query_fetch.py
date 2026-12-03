"""Labor warning transport and parsing tests."""

import pytest

from cumt_jwxt_cli.errors import ParseError, SessionExpiredError
from cumt_jwxt_cli.labor.query_fetch import (
    LABOR_WARNING_PATH,
    parse_labor_warning,
    query_labor_warning,
)


class FakeResponse:
    def __init__(
        self,
        *,
        payload: object = None,
        status_code: int = 200,
        content_type: str = "application/json",
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers = {"content-type": content_type}

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("no json body")
        return self._payload


class FakeClient:
    def __init__(self, response: object) -> None:
        self._response = response
        self.calls: list[tuple[str, dict[str, str] | None]] = []

    def get(self, path: str, **kwargs: object) -> object:
        params = kwargs.get("params")
        assert params is None or isinstance(params, dict)
        self.calls.append((path, params))
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _payload(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "dateDigit": "2026年12月3日",
        "llyqxs": "6",
        "llyhxs": "6",
        "llwhxs": "0",
        "sjyqxs": "26",
        "sjyhxs": "24",
        "sjwhxs": "2",
        "yjzt": "0",
    }
    row.update(overrides)
    return {"items": [row], "totalCount": 1}


def test_query_labor_warning_parses_hours_and_status() -> None:
    client = FakeClient(FakeResponse(payload=_payload()))

    result = query_labor_warning(None, client)

    assert client.calls == [(LABOR_WARNING_PATH, {"doType": "query"})]
    assert result.snapshot_at == "2026年12月3日"
    assert result.meets_requirement is False
    assert [stat.name for stat in result.stats] == ["劳育理论", "劳育实践"]
    theory, practice = result.stats
    assert (
        theory.required_hours,
        theory.earned_hours,
        theory.remaining_hours,
    ) == ("6", "6", "0")
    assert (
        practice.required_hours,
        practice.earned_hours,
        practice.remaining_hours,
    ) == ("26", "24", "2")


def test_query_labor_warning_treats_missing_values_as_none() -> None:
    client = FakeClient(
        FakeResponse(payload=_payload(sjyhxs="--", sjwhxs="", yjzt="1"))
    )

    result = query_labor_warning(None, client)

    practice = result.stats[1]
    assert practice.earned_hours is None
    assert practice.remaining_hours is None
    assert result.meets_requirement is True


def test_query_labor_warning_without_items_returns_empty_result() -> None:
    client = FakeClient(FakeResponse(payload={"items": []}))

    result = query_labor_warning(None, client)

    assert result.stats == ()
    assert result.snapshot_at is None
    assert result.meets_requirement is None


@pytest.mark.parametrize("payload", [[], {}, {"items": "bad"}, {"items": [1]}])
def test_parse_labor_warning_rejects_invalid_payload(payload: object) -> None:
    with pytest.raises(ParseError):
        parse_labor_warning(payload)


def test_query_labor_warning_rejects_non_json_body() -> None:
    with pytest.raises(ParseError):
        query_labor_warning(None, FakeClient(FakeResponse()))


@pytest.mark.parametrize("status_code", [302, 901])
def test_query_labor_warning_propagates_session_expiry(status_code: int) -> None:
    with pytest.raises(SessionExpiredError):
        query_labor_warning(None, FakeClient(FakeResponse(status_code=status_code)))
