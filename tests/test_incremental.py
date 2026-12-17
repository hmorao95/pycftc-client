"""Tests for :mod:`pycftc.incremental`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pytest

from pycftc import incremental

if TYPE_CHECKING:
    from pathlib import Path


def test_last_date(tmp_path: Path) -> None:
    """The latest stored date; none for a missing file; a wrong shape is refused."""
    path = tmp_path / "cot.csv"
    path.write_text("date,value\n2026-10-20,1\n2026-10-27,2\n", "utf-8")
    assert incremental._last_date(path, "date") == pd.Timestamp("2026-10-27")
    assert incremental._last_date(tmp_path / "missing.csv", "date") is None
    with pytest.raises(ValueError, match="is it a wide extract"):
        incremental._last_date(path, "report_date_as_yyyy_mm_dd")


def test_numeric_leaves_out_unit() -> None:
    """Every compared column but the text ``unit`` is numeric."""
    assert incremental._numeric(["value", "unit"]) == ["value"]
