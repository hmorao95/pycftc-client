"""Shared pytest fixtures."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def throttle_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """
    Record wrapkit's sleeps instead of sleeping, with a fresh throttle budget.

    Every client shares one throttle budget per host for the whole process, so
    each test starts from an empty history and no test waits for real.

    Args:
        monkeypatch (pytest.MonkeyPatch): Patches ``time.sleep`` in wrapkit
            and the shared throttle states.

    Returns:
        list[float]: The sleeps requested, in seconds.
    """
    sleeps: list[float] = []
    monkeypatch.setattr("wrapkit.http._SHARED", {})
    monkeypatch.setattr("wrapkit.http.time.sleep", sleeps.append)
    return sleeps
