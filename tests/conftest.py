"""Shared pytest fixtures."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from wrapkit.testing import cli_logger_fixture

from pycftc import TOKEN_ENVS, CotClient
from pycftc import cli as cli_module
from tests.fakes import FakeSocrata

if TYPE_CHECKING:
    from pathlib import Path

# wrapkit's fixtures: a fresh throttle history and recorded sleeps.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def throttle_sleeps(
    wrapkit_fresh_throttles: None, wrapkit_sleeps: list[float]
) -> list[float]:
    """
    Record wrapkit's sleeps instead of sleeping, with a fresh throttle budget.

    Every client shares one throttle budget per host for the whole process, so
    each test starts from an empty history and no test waits for real. The
    clock moves on by each recorded sleep only, so the waits come out exact.

    Args:
        wrapkit_fresh_throttles (None): Clears the shared throttle states.
        wrapkit_sleeps (list[float]): wrapkit's recorded sleeps.

    Returns:
        list[float]: The sleeps requested, in seconds.
    """
    return wrapkit_sleeps


# Remove the handlers a CLI run attached, so no log file stays open.
_close_cli_log_handlers = cli_logger_fixture("pycftc", cli_module._CLI_HANDLER_FLAG)


@pytest.fixture(autouse=True)
def _no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a token in the developer's environment out of the tests."""
    for name in TOKEN_ENVS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fake() -> FakeSocrata:
    """The fake Socrata service behind the ``client`` fixture."""
    return FakeSocrata()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeSocrata) -> CotClient:
    """A client answered by the fake service."""
    monkeypatch.setattr(
        CotClient, "_request", lambda self, path, params=(): fake.request(path, params)
    )
    return CotClient(requests_per_second=None)


@pytest.fixture
def cli(client: CotClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_module, "CotClient", lambda: client)
    return cli_module._Cli
