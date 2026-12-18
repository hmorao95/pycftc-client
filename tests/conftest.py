"""This module provides shared pytest fixtures."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING, Any  # For type hints

import pytest  # For fixtures and monkeypatching
from wrapkit.testing import cli_logger_fixture  # For the CLI logger cleanup fixture

from pycftc import TOKEN_ENVS, CotClient  # For the token variables and the client
from pycftc import cli as cli_module  # For the CLI facade
from tests.fakes import FakeSocrata  # For the fake Socrata service

if TYPE_CHECKING:
    from pathlib import Path  # For the temporary path type

# wrapkit's fixtures: a fresh throttle history and recorded sleeps.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def throttle_sleeps(
    wrapkit_fresh_throttles: None, wrapkit_sleeps: list[float]
) -> list[float]:
    """
    This function records wrapkit's sleeps instead of sleeping, with a fresh throttle budget.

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
    """This function keeps a token in the developer's environment out of the tests."""
    for name in TOKEN_ENVS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fake() -> FakeSocrata:
    """This function returns the fake Socrata service behind the ``client`` fixture."""
    return FakeSocrata()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeSocrata) -> CotClient:
    """This function returns a client answered by the fake service."""
    monkeypatch.setattr(
        CotClient, "_request", lambda self, path, params=(): fake.request(path, params)
    )
    return CotClient(requests_per_second=None)


@pytest.fixture
def cli(client: CotClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """This function returns the CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_module, "CotClient", lambda: client)
    return cli_module._Cli
