"""This module tests :mod:`pycftc.incremental`."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For the expected timestamp
import pytest  # For raises

from pycftc import incremental  # For the incremental helpers

if TYPE_CHECKING:
    from pathlib import Path  # For the temporary path type


def test_last_date(tmp_path: Path) -> None:
    """This function checks the latest stored date: none for a missing file, and a wrong shape is refused."""
    path = tmp_path / "cot.csv"
    path.write_text("date,value\n2026-10-20,1\n2026-10-27,2\n", "utf-8")
    assert incremental._last_date(path, "date") == pd.Timestamp("2026-10-27")
    assert incremental._last_date(tmp_path / "missing.csv", "date") is None
    with pytest.raises(ValueError, match="is it a wide extract"):
        incremental._last_date(path, "report_date_as_yyyy_mm_dd")


def test_stored_rows(tmp_path: Path) -> None:
    """This function checks that only the columns an update needs are read, with codes as text."""
    path = tmp_path / "cot.csv"
    path.write_text("date,market_code,market\n2026-10-20,067651,WTI\n,1,X\n", "utf-8")
    rows = incremental._stored_rows(path, "date")
    assert list(rows.columns) == ["date", "market_code"]
    assert rows.to_numpy().tolist() == [[pd.Timestamp("2026-10-20"), "067651"]]
    assert incremental._stored_rows(tmp_path / "missing.csv", "date").empty


def test_join_markets() -> None:
    """This function checks that rows fetched again replace those of the same markets."""
    fresh = pd.DataFrame({"code": ["1", "2"], "note": [None, "b"], "value": [1.0, 2]})
    longer = pd.DataFrame({"code": ["2", "2"], "note": ["a", "b"], "value": [0.0, 2]})
    joined = incremental._join_markets(fresh, [longer], "code")
    assert list(joined["code"]) == ["1", "2", "2"]
    assert list(joined["value"]) == [1.0, 0.0, 2.0]
    assert joined["value"].dtype == "float64"
    # Nothing left of the first frame.
    assert len(incremental._join_markets(fresh[1:], [longer], "code")) == 2


def test_numeric_leaves_out_unit() -> None:
    """This function checks that every compared column but the text ``unit`` is numeric."""
    assert incremental._numeric(["value", "unit"]) == ["value"]
