"""Tests for :mod:`pycftc.query`: SoQL filters and bounds."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pycftc import (
    query,
)

if TYPE_CHECKING:
    pass


@pytest.mark.parametrize(
    ("start", "end", "lower", "upper"),
    [
        ("2024", "2024", "2024-01-01", "2025-01-01"),
        ("2024-Q2", "2024-06", "2024-04-01", "2024-07-01"),
        ("2024-01-02", "2024-01-02", "2024-01-02", "2024-01-03"),
        (None, "2024-01-05T12:00", None, "2024-01-05 12:00"),
        (pd.Timestamp("2024-03-01").date(), None, "2024-03-01", None),
    ],
)
def test_bounds_cover_whole_periods(
    start: Any, end: Any, lower: str | None, upper: str | None
) -> None:
    """Bounds cover whole periods."""
    lo, hi = query._bounds(start, end)
    assert lo == (pd.Timestamp(lower) if lower else None)
    assert hi == (pd.Timestamp(upper) if upper else None)


def test_bounds_reject_reversed_and_bad_dates() -> None:
    """Bounds reject reversed and bad dates."""
    with pytest.raises(ValueError, match="after end"):
        query._bounds("2024-02", "2024-01")
    with pytest.raises(ValueError, match="Cannot parse"):
        query._bounds("someday", None)


def test_build_where() -> None:
    """Build where combines codes, dates, text filters and raw SoQL."""
    clause = query._build_where(
        ["067651", "06765T"],
        "2024",
        "2024",
        {"commodity_name": "crude oil", "commodity_group_name": None, "x": []},
        "open_interest_all > 0",
    )
    assert clause == (
        "cftc_contract_market_code IN ('067651', '06765T') "
        "AND report_date_as_yyyy_mm_dd >= '2024-01-01T00:00:00' "
        "AND report_date_as_yyyy_mm_dd < '2025-01-01T00:00:00' "
        "AND upper(commodity_name) IN ('CRUDE OIL') AND (open_interest_all > 0)"
    )
    assert query._build_where(None, None, None, {}, None) is None
    assert (
        query._in_clause("market_and_exchange_names", ["O'Brien"], ignore_case=True)
        == "upper(market_and_exchange_names) IN ('O''BRIEN')"
    )


def test_as_list_and_codes() -> None:
    """As list and codes."""
    assert query._as_list("CRUDE OIL, LIGHT SWEET") == ["CRUDE OIL, LIGHT SWEET"]
    assert query._as_list((" a ", "", "b")) == ["a", "b"]
    assert query._as_list(" ") == []
    assert query._as_list(67651) == ["67651"]
    assert query._codes(["06765t", "067651"]) == ["06765T", "067651"]
