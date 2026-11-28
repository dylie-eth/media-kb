"""Shared retry policy: transient-only, Retry-After, attempt and cumulative-wait caps."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest

from mkb.core.errors import Blocked, ModelError, NetworkError, RateLimited
from mkb.runtime.net import call, is_transient, retry_after_seconds, retrying


def test_retries_network_error_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mkb.runtime.net.MAX_WAIT_S", 120.0)
    sleeps: list[float] = []
    n = {"i": 0}

    def flaky() -> str:
        n["i"] += 1
        if n["i"] < 3:
            raise NetworkError("connection reset")
        return "ok"

    assert retrying(flaky, sleep=sleeps.append)() == "ok"
    assert n["i"] == 3
    assert len(sleeps) == 2
    assert all(0.0 <= s <= 30.0 for s in sleeps)


def test_honors_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mkb.runtime.net.MAX_WAIT_S", 120.0)
    sleeps: list[float] = []
    n = {"i": 0}

    def flaky() -> str:
        n["i"] += 1
        if n["i"] == 1:
            raise RateLimited("429", retry_after=7.0)
        return "ok"

    assert retrying(flaky, sleep=sleeps.append)() == "ok"
    assert sleeps == [7.0]


def test_retry_after_from_response_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mkb.runtime.net.MAX_WAIT_S", 120.0)
    sleeps: list[float] = []

    class _Exc(Exception):
        def __init__(self) -> None:
            super().__init__("429")
            self.response = type("Resp", (), {"headers": {"Retry-After": "4"}})()

    n = {"i": 0}

    def flaky() -> str:
        n["i"] += 1
        if n["i"] == 1:
            try:
                raise _Exc()
            except _Exc as e:
                raise RateLimited("429") from e
        return "ok"

    assert retrying(flaky, sleep=sleeps.append)() == "ok"
    assert sleeps == [4.0]


def test_parse_retry_after_http_date() -> None:
    when = datetime.now(UTC) + timedelta(seconds=12)
    raw = format_datetime(when, usegmt=True)

    class _Exc(Exception):
        def __init__(self) -> None:
            super().__init__("429")
            self.response = type("Resp", (), {"headers": {"Retry-After": raw}})()

    got = retry_after_seconds(_Exc())
    assert got is not None
    assert 10.0 <= got <= 13.0


def test_blocked_and_model_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mkb.runtime.net.MAX_WAIT_S", 120.0)

    def once(exc: Exception) -> int:
        n = {"i": 0}

        def boom() -> None:
            n["i"] += 1
            raise exc

        with pytest.raises(type(exc)):
            retrying(boom, sleep=lambda _s: None)()
        return n["i"]

    assert once(Blocked("403")) == 1
    assert once(ModelError("HTTP 400")) == 1


def test_stops_when_retry_after_exceeds_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mkb.runtime.net.MAX_WAIT_S", 10.0)
    sleeps: list[float] = []
    n = {"i": 0}

    def boom() -> None:
        n["i"] += 1
        raise RateLimited("429", retry_after=30.0)

    with pytest.raises(RateLimited):
        retrying(boom, sleep=sleeps.append)()
    assert n["i"] == 1
    assert sleeps == []


def test_stops_after_max_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mkb.runtime.net.MAX_ATTEMPTS", 3)
    monkeypatch.setattr("mkb.runtime.net.MAX_WAIT_S", 120.0)
    n = {"i": 0}

    def boom() -> None:
        n["i"] += 1
        raise NetworkError("timeout")

    with pytest.raises(NetworkError):
        retrying(boom, sleep=lambda _s: None)()
    assert n["i"] == 3


def test_zero_budget_is_a_single_attempt() -> None:
    # autouse conftest sets MAX_WAIT_S=0
    n = {"i": 0}

    def boom() -> None:
        n["i"] += 1
        raise NetworkError("connection reset")

    with pytest.raises(NetworkError):
        call(boom)
    assert n["i"] == 1


def test_is_transient_classifies_raw_timeouts() -> None:
    assert is_transient(OSError("connection reset"))
    assert is_transient(TimeoutError("timed out"))
    assert is_transient(RateLimited("429"))
    assert is_transient(NetworkError("ssl"))
    assert not is_transient(Blocked("403"))
    assert not is_transient(ModelError("HTTP 400"))
    assert not is_transient(ValueError("bad json"))
