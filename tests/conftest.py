"""Shared pytest fixtures."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest

from pycftc import TOKEN_ENVS, CotClient
from pycftc import cli as cli_module
from tests.fakes import FakeSocrata

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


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


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("pycftc")
    for handler in list(logger.handlers):
        if getattr(handler, cli_module._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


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
