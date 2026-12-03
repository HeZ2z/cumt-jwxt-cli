"""Session orchestrator boundary tests."""

from types import SimpleNamespace

import pytest

import cumt_jwxt_cli.app.session as app_module
from cumt_jwxt_cli.errors import QueryError, SessionExpiredError
from cumt_jwxt_cli.models import QueryConfig


def _config() -> SimpleNamespace:
    return SimpleNamespace(
        http=SimpleNamespace(
            timeout_seconds=30,
            retry_attempts=2,
            retry_backoff_seconds=1.5,
        ),
        captcha=SimpleNamespace(
            manual_timeout_seconds=60,
        ),
    )


def _runtime_state(**overrides: object) -> SimpleNamespace:
    values = {
        "schema_version": 4,
        "session_cookies": {},
        "session_updated_at": None,
        "grade_queries": {},
        "exam_queries": {},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _query_result() -> SimpleNamespace:
    return SimpleNamespace(
        grades=(),
        changes=(),
        state=SimpleNamespace(last_successful_query_at="2026-05-07T12:00:00+08:00"),
    )


def _exam_query_result() -> SimpleNamespace:
    return SimpleNamespace(
        exams=(),
        changes=(),
        state=SimpleNamespace(),
    )


def _schedule_query_result() -> SimpleNamespace:
    return SimpleNamespace(
        lessons=(),
        changes=(),
        state=SimpleNamespace(),
    )


def test_query_grades_with_session_reuse_reuses_saved_cookies_without_login(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    client_events: list[tuple[str, object]] = []
    login_calls = 0
    run_calls: list[dict[str, object]] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            client_events.append(("init", kwargs))

        def __enter__(self) -> "FakeClient":
            client_events.append(("enter", None))
            return self

        def __exit__(self, *args: object) -> None:
            client_events.append(("exit", None))

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            client_events.append(("load_cookies", cookies))

        def check_reachable(self) -> None:
            client_events.append(("check_reachable", None))

        def export_cookies(self) -> dict[str, str]:
            client_events.append(("export_cookies", None))
            return {"JSESSIONID": "saved"}

        def reset_session(self) -> None:
            client_events.append(("reset_session", None))

        def cookies(self) -> dict[str, str]:
            raise AssertionError("legacy cookies() should not be used")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda config: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(config, client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_grade_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        return _query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_grade_query", fake_run_grade_query)

    result = app_module.query_grades_with_session_reuse(
        _config(),
        force_email=False,
        trust_env=False,
    )

    assert result == _query_result()
    assert login_calls == 0
    assert run_calls == [
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "saved"},
            "session_updated_at": None,
            "force_email": False,
        }
    ]
    assert client_events == [
        (
            "init",
            {
                "timeout_seconds": 30,
                "retry_attempts": 2,
                "retry_backoff_seconds": 1.5,
                "trust_env": False,
            },
        ),
        ("enter", None),
        ("load_cookies", {"JSESSIONID": "saved"}),
        ("check_reachable", None),
        ("export_cookies", None),
        ("exit", None),
    ]


def test_query_grades_with_session_reuse_logs_in_when_no_saved_cookies(
    monkeypatch,
) -> None:
    previous_state = _runtime_state()
    login_calls = 0
    run_calls: list[dict[str, object]] = []
    session_updated_at = "2026-05-09T10:00:00+00:00"

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "new"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

        def cookies(self) -> dict[str, str]:
            raise AssertionError("legacy cookies() should not be used")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda config: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: session_updated_at)

    def fake_login(config, client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_grade_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        return SimpleNamespace(
            grades=(),
            changes=(),
            state=SimpleNamespace(last_successful_query_at=session_updated_at),
        )

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_grade_query", fake_run_grade_query)

    result = app_module.query_grades_with_session_reuse(
        _config(),
        force_email=True,
        trust_env=True,
    )

    assert result.state.last_successful_query_at == session_updated_at
    assert login_calls == 1
    assert run_calls == [
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "new"},
            "session_updated_at": session_updated_at,
            "force_email": True,
        }
    ]


def test_query_grades_with_session_reuse_retries_once_after_session_expiry(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls: list[dict[str, object]] = []
    reset_calls = 0

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "renewed"}

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

        def cookies(self) -> dict[str, str]:
            raise AssertionError("legacy cookies() should not be used")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda config: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(config, client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_grade_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        if len(run_calls) == 1:
            raise SessionExpiredError("JWXT grade list request failed with HTTP 901.")
        return _query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_grade_query", fake_run_grade_query)

    result = app_module.query_grades_with_session_reuse(
        _config(),
        force_email=False,
        trust_env=False,
    )

    assert result == _query_result()
    assert login_calls == 1
    assert reset_calls == 1
    assert run_calls == [
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "renewed"},
            "session_updated_at": None,
            "force_email": False,
        },
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "renewed"},
            "session_updated_at": "2026-05-09T10:00:00+00:00",
            "force_email": False,
        },
    ]


def test_query_grades_with_session_reuse_retries_once_after_redirect_response(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls: list[dict[str, object]] = []
    reset_calls = 0

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "renewed"}

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

        def cookies(self) -> dict[str, str]:
            raise AssertionError("legacy cookies() should not be used")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda config: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(config, client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_grade_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        if len(run_calls) == 1:
            raise SessionExpiredError(
                "JWXT grade list request was redirected with HTTP 302."
            )
        return _query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_grade_query", fake_run_grade_query)

    result = app_module.query_grades_with_session_reuse(
        _config(),
        force_email=False,
        trust_env=False,
    )

    assert result == _query_result()
    assert login_calls == 1
    assert reset_calls == 1
    assert run_calls == [
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "renewed"},
            "session_updated_at": None,
            "force_email": False,
        },
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "renewed"},
            "session_updated_at": "2026-05-09T10:00:00+00:00",
            "force_email": False,
        },
    ]


def test_query_grades_with_session_reuse_does_not_retry_non_session_error(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls = 0

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "saved"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be used")

        def cookies(self) -> dict[str, str]:
            raise AssertionError("legacy cookies() should not be used")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda config: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(config, client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_grade_query(*args: object, **kwargs: object) -> SimpleNamespace:
        nonlocal run_calls
        run_calls += 1
        raise QueryError("JWXT request failed after retry attempts.")

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_grade_query", fake_run_grade_query)

    with pytest.raises(QueryError, match="retry attempts"):
        app_module.query_grades_with_session_reuse(
            _config(),
            force_email=False,
            trust_env=True,
        )

    assert login_calls == 0
    assert run_calls == 1


def test_query_exams_with_session_reuse_logs_in_when_no_saved_cookies(
    monkeypatch,
) -> None:
    previous_state = _runtime_state()
    config = _config()
    login_calls = 0
    run_calls: list[dict[str, object]] = []
    session_updated_at = "2026-05-09T10:00:00+00:00"

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "new", "route": "node"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: session_updated_at)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_exam_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        return _exam_query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_exam_query", fake_run_exam_query)

    result = app_module.query_exams_with_session_reuse(
        config,
        force_email=False,
        trust_env=True,
    )

    assert result is not None
    assert login_calls == 1
    assert run_calls == [
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "new", "route": "node"},
            "session_updated_at": session_updated_at,
            "force_email": False,
        }
    ]


def test_query_exams_with_session_reuse_reuses_saved_cookies_without_login(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    config = _config()
    login_calls = 0
    run_calls: list[dict[str, object]] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "saved"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_exam_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        return _exam_query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_exam_query", fake_run_exam_query)

    result = app_module.query_exams_with_session_reuse(
        config,
        force_email=True,
        trust_env=False,
    )

    assert result is not None
    assert login_calls == 0
    assert run_calls == [
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "saved"},
            "session_updated_at": None,
            "force_email": True,
        }
    ]


def test_query_exams_with_session_reuse_retries_once_after_session_expiry(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    config = _config()
    login_calls = 0
    reset_calls = 0
    run_calls: list[dict[str, object]] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "renewed"}

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_exam_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        if len(run_calls) == 1:
            raise SessionExpiredError("JWXT exam list request failed with HTTP 901.")
        return _exam_query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_exam_query", fake_run_exam_query)

    result = app_module.query_exams_with_session_reuse(
        config,
        force_email=False,
        trust_env=False,
    )

    assert result is not None
    assert len(run_calls) == 2
    assert login_calls == 1
    assert reset_calls == 1
    assert run_calls[0]["session_updated_at"] is None
    assert run_calls[1]["session_updated_at"] == "2026-05-09T10:00:00+00:00"


def test_query_exams_with_session_reuse_does_not_retry_non_session_error(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    config = _config()
    login_calls = 0
    run_calls = 0

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "saved"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_exam_query(*args: object, **kwargs: object) -> SimpleNamespace:
        nonlocal run_calls
        run_calls += 1
        raise QueryError("JWXT request failed after retry attempts.")

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_exam_query", fake_run_exam_query)

    with pytest.raises(QueryError, match="retry attempts"):
        app_module.query_exams_with_session_reuse(
            config,
            force_email=False,
            trust_env=True,
        )

    assert login_calls == 0
    assert run_calls == 1


def test_query_schedule_with_session_reuse_logs_in_when_no_saved_cookies(
    monkeypatch,
) -> None:
    previous_state = _runtime_state()
    config = _config()
    login_calls = 0
    run_calls: list[dict[str, object]] = []
    session_updated_at = "2026-05-09T10:00:00+00:00"

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "new", "route": "node"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: session_updated_at)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_schedule_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        return _schedule_query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_schedule_query", fake_run_schedule_query)

    result = app_module.query_schedule_with_session_reuse(
        config,
        force_email=False,
        trust_env=True,
    )

    assert result is not None
    assert login_calls == 1
    assert run_calls == [
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "new", "route": "node"},
            "session_updated_at": session_updated_at,
            "force_email": False,
        }
    ]


def test_query_schedule_with_session_reuse_reuses_saved_cookies_without_login(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    config = _config()
    login_calls = 0
    run_calls: list[dict[str, object]] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "saved"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_schedule_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        return _schedule_query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_schedule_query", fake_run_schedule_query)

    result = app_module.query_schedule_with_session_reuse(
        config,
        force_email=True,
        trust_env=False,
    )

    assert result is not None
    assert login_calls == 0
    assert run_calls == [
        {
            "previous_state": previous_state,
            "session_cookies": {"JSESSIONID": "saved"},
            "session_updated_at": None,
            "force_email": True,
        }
    ]


def test_query_schedule_with_session_reuse_retries_once_after_session_expiry(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    config = _config()
    login_calls = 0
    reset_calls = 0
    run_calls: list[dict[str, object]] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "renewed"}

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_schedule_query(*args: object, **kwargs: object) -> SimpleNamespace:
        run_calls.append(kwargs)
        if len(run_calls) == 1:
            raise SessionExpiredError(
                "JWXT schedule list request failed with HTTP 901."
            )
        return _schedule_query_result()

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_schedule_query", fake_run_schedule_query)

    result = app_module.query_schedule_with_session_reuse(
        config,
        force_email=False,
        trust_env=False,
    )

    assert result is not None
    assert len(run_calls) == 2
    assert login_calls == 1
    assert reset_calls == 1
    assert run_calls[0]["session_updated_at"] is None
    assert run_calls[1]["session_updated_at"] == "2026-05-09T10:00:00+00:00"


def test_query_schedule_with_session_reuse_does_not_retry_non_session_error(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    config = _config()
    login_calls = 0
    run_calls = 0

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "saved"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_schedule_query(*args: object, **kwargs: object) -> SimpleNamespace:
        nonlocal run_calls
        run_calls += 1
        raise QueryError("JWXT request failed after retry attempts.")

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_schedule_query", fake_run_schedule_query)

    with pytest.raises(QueryError, match="retry attempts"):
        app_module.query_schedule_with_session_reuse(
            config,
            force_email=False,
            trust_env=True,
        )

    assert login_calls == 0
    assert run_calls == 1


@pytest.mark.parametrize(
    ("query_func", "run_name", "result_factory"),
    [
        (
            app_module.query_grades_with_session_reuse,
            "run_grade_query",
            _query_result,
        ),
        (
            app_module.query_exams_with_session_reuse,
            "run_exam_query",
            _exam_query_result,
        ),
        (
            app_module.query_schedule_with_session_reuse,
            "run_schedule_query",
            _schedule_query_result,
        ),
    ],
)
@pytest.mark.parametrize(
    ("allow_manual_captcha", "expected_timeout"),
    [(True, 60), (False, None)],
)
def test_manual_captcha_timeout_follows_allow_flag(
    monkeypatch,
    query_func,
    run_name: str,
    result_factory,
    allow_manual_captcha: bool,
    expected_timeout: int | None,
) -> None:
    previous_state = _runtime_state()
    recognize_callbacks: list[object] = []
    timeout_values: list[int | None] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "new"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(_cfg, _client, *, recognize_captcha) -> None:
        recognize_callbacks.append(recognize_captcha)

    def fake_recognize_captcha(_image, *, manual_timeout_seconds) -> str:
        timeout_values.append(manual_timeout_seconds)
        return "1234"

    monkeypatch.setattr(app_module, "login", fake_login)
    monkeypatch.setattr(app_module, "recognize_captcha", fake_recognize_captcha)
    monkeypatch.setattr(app_module, run_name, lambda *args, **kwargs: result_factory())

    result = query_func(
        _config(),
        force_email=False,
        trust_env=False,
        allow_manual_captcha=allow_manual_captcha,
    )

    assert result is not None
    assert len(recognize_callbacks) == 1
    assert recognize_callbacks[0](b"image", _config()) == "1234"
    assert timeout_values == [expected_timeout]


def test_query_classrooms_with_session_reuse_reuses_saved_cookies(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls: list[object] = []
    options = SimpleNamespace(date="2026-11-23", limit=5)

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "saved"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_classroom_query(*args: object, **kwargs: object) -> object:
        run_calls.append((args, kwargs))
        return SimpleNamespace(classrooms=(), total=0)

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_classroom_query", fake_run_classroom_query)

    result = app_module.query_classrooms_with_session_reuse(
        _config(),
        options=options,
        trust_env=False,
    )

    assert result is not None
    assert login_calls == 0
    assert len(run_calls) == 1


def test_query_classrooms_with_session_reuse_retries_once_after_expiry(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    reset_calls = 0
    run_calls = 0
    options = SimpleNamespace(date="2026-11-23", limit=5)

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "renewed"}

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_classroom_query(*args: object, **kwargs: object) -> object:
        nonlocal run_calls
        run_calls += 1
        if run_calls == 1:
            raise SessionExpiredError(
                "JWXT classroom list request failed with HTTP 901."
            )
        return SimpleNamespace(classrooms=(), total=0)

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_classroom_query", fake_run_classroom_query)

    result = app_module.query_classrooms_with_session_reuse(
        _config(),
        options=options,
        trust_env=False,
    )

    assert result is not None
    assert run_calls == 2
    assert login_calls == 1
    assert reset_calls == 1


def test_query_academic_with_session_reuse_reuses_saved_cookies(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls: list[tuple[object, object]] = []
    client_events: list[str] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            client_events.append("load_cookies")
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            client_events.append("check_reachable")

        def export_cookies(self) -> dict[str, str]:
            raise AssertionError("academic query should not export cookies")

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    expected = SimpleNamespace(overview=SimpleNamespace())

    monkeypatch.setattr(app_module, "load_runtime_state", lambda config: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(config, client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_academic(config: object, client: object) -> SimpleNamespace:
        run_calls.append((config, client))
        return expected

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_academic_query", fake_run_academic)

    result = app_module.query_academic_with_session_reuse(_config(), trust_env=False)

    assert result is expected
    assert login_calls == 0
    assert len(run_calls) == 1
    assert client_events == ["load_cookies", "check_reachable"]


def test_query_labor_with_session_reuse_reuses_saved_cookies(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls: list[tuple[object, object]] = []
    client_events: list[str] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            client_events.append("load_cookies")
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            client_events.append("check_reachable")

        def export_cookies(self) -> dict[str, str]:
            raise AssertionError("labor query should not export cookies")

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    expected = SimpleNamespace(stats=())

    monkeypatch.setattr(app_module, "load_runtime_state", lambda config: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(config, client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_labor(config: object, client: object) -> SimpleNamespace:
        run_calls.append((config, client))
        return expected

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_labor_query", fake_run_labor)

    result = app_module.query_labor_with_session_reuse(_config(), trust_env=False)

    assert result is expected
    assert login_calls == 0
    assert len(run_calls) == 1
    assert client_events == ["load_cookies", "check_reachable"]


def test_query_academic_with_session_reuse_retries_once_after_session_expiry(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls = 0
    reset_calls = 0

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            raise AssertionError("academic query should not export cookies")

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

    expected = SimpleNamespace(overview=SimpleNamespace())

    monkeypatch.setattr(app_module, "load_runtime_state", lambda config: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(config, client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_academic(config: object, client: object) -> SimpleNamespace:
        nonlocal run_calls
        run_calls += 1
        if run_calls == 1:
            raise SessionExpiredError(
                "JWXT academic status request failed with HTTP 901."
            )
        return expected

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_academic_query", fake_run_academic)

    result = app_module.query_academic_with_session_reuse(_config(), trust_env=False)

    assert result is expected
    assert run_calls == 2
    assert login_calls == 1
    assert reset_calls == 1


def test_query_courses_with_session_reuse_reuses_saved_cookies(monkeypatch) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls: list[tuple[object, object]] = []
    options = SimpleNamespace(teacher="张三", limit=5)

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            raise AssertionError("course query should not export cookies")

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    expected = SimpleNamespace(sessions=(), total=0)

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_course_query(config: object, client: object, opts: object):
        run_calls.append((client, opts))
        return expected

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_course_query", fake_run_course_query)

    result = app_module.query_courses_with_session_reuse(
        _config(),
        options=options,
        trust_env=False,
    )

    assert result is expected
    assert login_calls == 0
    assert len(run_calls) == 1
    assert run_calls[0][1] is options


def test_query_courses_with_session_reuse_retries_once_after_expiry(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    reset_calls = 0
    run_calls = 0
    options = SimpleNamespace(teacher="张三", limit=5)

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            raise AssertionError("course query should not export cookies")

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

    expected = SimpleNamespace(sessions=(), total=0)

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_course_query(config: object, client: object, opts: object):
        nonlocal run_calls
        run_calls += 1
        if run_calls == 1:
            raise SessionExpiredError("JWXT course list request failed with HTTP 901.")
        return expected

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_course_query", fake_run_course_query)

    result = app_module.query_courses_with_session_reuse(
        _config(),
        options=options,
        trust_env=False,
    )

    assert result is expected
    assert run_calls == 2
    assert login_calls == 1
    assert reset_calls == 1


# -- automatic term resolution --------------------------------------------


def _auto_config() -> SimpleNamespace:
    config = _config()
    config.query = QueryConfig("", "", auto=True)
    return config


def _saved_state() -> SimpleNamespace:
    return _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )


class _SavedSessionClient:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs

    def __enter__(self) -> "_SavedSessionClient":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def load_cookies(self, cookies: dict[str, str] | None) -> None:
        assert cookies == {"JSESSIONID": "saved"}

    def check_reachable(self) -> None:
        return None

    def export_cookies(self) -> dict[str, str]:
        return {"JSESSIONID": "saved"}

    def reset_session(self) -> None:
        return None


def _capture_grade_config(monkeypatch, config, previous_state, result):
    seen: list[SimpleNamespace] = []

    def fake_run_grade_query(resolved_config, client, **kwargs):
        seen.append(resolved_config)
        return result

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", _SavedSessionClient)
    monkeypatch.setattr(app_module, "run_grade_query", fake_run_grade_query)
    return seen


def test_auto_scope_passes_resolved_term_to_action(monkeypatch) -> None:
    config = _auto_config()
    previous_state = _saved_state()
    monkeypatch.setattr(
        app_module, "resolve_current_term", lambda _client: ("2026", "3")
    )
    seen = _capture_grade_config(monkeypatch, config, previous_state, _query_result())

    app_module.query_grades_with_session_reuse(
        config, force_email=False, trust_env=False
    )

    assert len(seen) == 1
    assert seen[0].query.year == "2026"
    assert seen[0].query.semester == "3"
    assert seen[0].query.auto is True


def test_auto_scope_falls_back_to_calendar_when_resolver_returns_none(
    monkeypatch, caplog
) -> None:
    config = _auto_config()
    previous_state = _saved_state()
    monkeypatch.setattr(app_module, "resolve_current_term", lambda _client: None)
    monkeypatch.setattr(app_module, "resolve_query_scope", lambda: ("2025", "12"))
    seen = _capture_grade_config(monkeypatch, config, previous_state, _query_result())

    with caplog.at_level("WARNING"):
        app_module.query_grades_with_session_reuse(
            config, force_email=False, trust_env=False
        )

    assert seen[0].query.year == "2025"
    assert seen[0].query.semester == "12"
    assert "calendar" in caplog.text


def test_auto_scope_falls_back_to_calendar_on_query_error(monkeypatch, caplog) -> None:
    config = _auto_config()
    previous_state = _saved_state()

    def fail_resolve(_client):
        raise QueryError("JWXT current term request failed.")

    monkeypatch.setattr(app_module, "resolve_current_term", fail_resolve)
    monkeypatch.setattr(app_module, "resolve_query_scope", lambda: ("2025", "12"))
    seen = _capture_grade_config(monkeypatch, config, previous_state, _query_result())

    with caplog.at_level("WARNING"):
        app_module.query_grades_with_session_reuse(
            config, force_email=False, trust_env=False
        )

    assert seen[0].query.year == "2025"
    assert seen[0].query.semester == "12"
    assert "Could not read the current JWXT term" in caplog.text


def test_auto_scope_relogs_and_retries_resolution_on_session_expiry(
    monkeypatch,
) -> None:
    config = _auto_config()
    previous_state = _saved_state()
    login_calls = 0
    resolver_calls = 0

    def resolve(_client):
        nonlocal resolver_calls
        resolver_calls += 1
        if resolver_calls == 1:
            raise SessionExpiredError("JWXT current term request was redirected.")
        return ("2026", "3")

    monkeypatch.setattr(app_module, "resolve_current_term", resolve)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    monkeypatch.setattr(app_module, "_login", fake_login)
    seen = _capture_grade_config(monkeypatch, config, previous_state, _query_result())

    app_module.query_grades_with_session_reuse(
        config, force_email=False, trust_env=False
    )

    assert resolver_calls == 2
    assert login_calls == 1
    assert seen[0].query.year == "2026"
    assert seen[0].query.semester == "3"


def test_explicit_scope_skips_term_resolution(monkeypatch) -> None:
    config = _config()
    config.query = QueryConfig("2024", "12", auto=True)
    previous_state = _saved_state()

    def fail_resolve(_client):
        raise AssertionError("resolver must not run for an explicit scope")

    monkeypatch.setattr(app_module, "resolve_current_term", fail_resolve)
    seen = _capture_grade_config(monkeypatch, config, previous_state, _query_result())

    app_module.query_grades_with_session_reuse(
        config, force_email=False, trust_env=False
    )

    assert seen[0] is config
    assert seen[0].query.year == "2024"


def test_query_class_schedule_with_session_reuse_reuses_saved_cookies(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls: list[object] = []

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "saved"}

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_class_schedule_query(*args: object, **kwargs: object) -> object:
        run_calls.append((args, kwargs))
        return SimpleNamespace(entry=None, lessons=())

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(
        app_module, "run_class_schedule_query", fake_run_class_schedule_query
    )

    result = app_module.query_class_schedule_with_session_reuse(
        _config(),
        filters=SimpleNamespace(week=None),
        trust_env=False,
    )

    assert result is not None
    assert login_calls == 0
    assert len(run_calls) == 1


def test_query_class_schedule_with_session_reuse_retries_once_after_expiry(
    monkeypatch,
) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    reset_calls = 0
    run_calls = 0

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            return {"JSESSIONID": "renewed"}

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_class_schedule_query(*args: object, **kwargs: object) -> object:
        nonlocal run_calls
        run_calls += 1
        if run_calls == 1:
            raise SessionExpiredError(
                "JWXT class schedule list request failed with HTTP 901."
            )
        return SimpleNamespace(entry=None, lessons=())

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(
        app_module, "run_class_schedule_query", fake_run_class_schedule_query
    )

    result = app_module.query_class_schedule_with_session_reuse(
        _config(),
        filters=SimpleNamespace(week=None),
        trust_env=False,
    )

    assert result is not None
    assert run_calls == 2
    assert login_calls == 1
    assert reset_calls == 1


# -- teaching plan --------------------------------------------------------


def test_query_plan_with_session_reuse_skips_scope_resolution(monkeypatch) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    run_calls: list[object] = []
    filters = SimpleNamespace(plan_id="PLAN-1")

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            raise AssertionError("plan query should not export cookies")

        def reset_session(self) -> None:
            raise AssertionError("reset_session should not be needed")

    expected = SimpleNamespace(header=None, courses=())

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(
        app_module,
        "resolve_current_term",
        lambda _client: (_ for _ in ()).throw(
            AssertionError("term resolution must be skipped for plans")
        ),
    )

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_plan_query(config, client, plan_filters):
        run_calls.append(plan_filters)
        return expected

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_plan_query", fake_run_plan_query)

    result = app_module.query_plan_with_session_reuse(
        _config(),
        filters=filters,
        trust_env=False,
    )

    assert result is expected
    assert login_calls == 0
    assert run_calls == [filters]
    assert filters.plan_id == "PLAN-1"


def test_query_plan_with_session_reuse_retries_once_after_expiry(monkeypatch) -> None:
    previous_state = _runtime_state(
        session_cookies={"JSESSIONID": "saved"},
        session_updated_at="2026-05-08T12:00:00+08:00",
    )
    login_calls = 0
    reset_calls = 0
    run_calls = 0

    class FakeClient:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def load_cookies(self, cookies: dict[str, str] | None) -> None:
            assert cookies == {"JSESSIONID": "saved"}

        def check_reachable(self) -> None:
            return None

        def export_cookies(self) -> dict[str, str]:
            raise AssertionError("plan query should not export cookies")

        def reset_session(self) -> None:
            nonlocal reset_calls
            reset_calls += 1

    expected = SimpleNamespace(header=None, courses=())

    monkeypatch.setattr(app_module, "load_runtime_state", lambda _cfg: previous_state)
    monkeypatch.setattr(app_module, "JWXTClient", FakeClient)
    monkeypatch.setattr(app_module, "_now_iso", lambda: "2026-05-09T10:00:00+00:00")

    def fake_login(_cfg, _client, **_kwargs) -> None:
        nonlocal login_calls
        login_calls += 1

    def fake_run_plan_query(config, client, plan_filters):
        nonlocal run_calls
        run_calls += 1
        if run_calls == 1:
            raise SessionExpiredError(
                "JWXT teaching plan list request failed with HTTP 901."
            )
        return expected

    monkeypatch.setattr(app_module, "_login", fake_login)
    monkeypatch.setattr(app_module, "run_plan_query", fake_run_plan_query)

    result = app_module.query_plan_with_session_reuse(
        _config(),
        filters=SimpleNamespace(plan_id="PLAN-1"),
        trust_env=False,
    )

    assert result is expected
    assert run_calls == 2
    assert login_calls == 1
    assert reset_calls == 1
