"""Tests for :mod:`pycftc.frames`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pycftc import (
    frames,
)

if TYPE_CHECKING:
    pass


def test_typed_query_columns() -> None:
    """Typed query columns."""
    frame = frames._typed(
        [{"Last_Date": "2026-10-27T00:00:00.000", "n": "3", "cftc_market_code": "CBT "}]
    )
    assert frame["last_date"].dtype == "datetime64[ns]"
    assert frame["n"].iloc[0] == "3"
    assert frame["cftc_market_code"].iloc[0] == "CBT"
