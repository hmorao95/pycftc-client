"""Tests for :mod:`pycftc.__main__` (``python -m pycftc``)."""

from __future__ import annotations

import runpy
import sys

import pytest


def test_python_m_runs_the_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``python -m pycftc`` runs the same CLI as the console script."""
    monkeypatch.setattr(sys, "argv", ["pycftc-client", "--help"])
    with pytest.raises(SystemExit) as excinfo:
        runpy.run_module("pycftc", run_name="__main__")
    assert excinfo.value.code == 0
    assert "--log_level" in capsys.readouterr().err  # Fire prints help on stderr
