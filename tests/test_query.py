"""This module tests :mod:`pycftc.query`: SoQL filters and bounds."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For bounds with a time of day
from typing import TYPE_CHECKING, Any  # For type hints

import pandas as pd  # For the expected timestamps
import pytest  # For parametrising and raises

from pycftc import (
    query,  # For the query helpers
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
    """This function checks that the bounds cover whole periods."""
    lo, hi = query._bounds(start, end)
    assert lo == (pd.Timestamp(lower) if lower else None)
    assert hi == (pd.Timestamp(upper) if upper else None)


def test_bounds_reject_reversed_and_bad_dates() -> None:
    """This function checks that the bounds reject reversed and bad dates."""
    with pytest.raises(ValueError, match="after end"):
        query._bounds("2024-02", "2024-01")
    with pytest.raises(ValueError, match="Cannot parse"):
        query._bounds("someday", None)


@pytest.mark.parametrize("text", ["01/11/2026", "1.11.2026", "01-11-2026", "13/11/26"])
def test_bounds_refuse_a_date_with_two_readings(text: str) -> None:
    """This function checks that day and month are not guessed (1 November was read as 11 January)."""
    with pytest.raises(ValueError, match=f"date '{text}' .* YYYY-MM-DD"):
        query._bounds(text, None)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        query._bounds(None, text)


@pytest.mark.parametrize(
    "day",
    [
        dt.date(2026, 10, 27),
        pd.Timestamp("2026-10-27"),
        "2026-10-27",
        "20261027",
        "27/10/2026",
        "10/27/2026",
    ],
)
def test_bounds_accept_a_date_with_one_reading(day: Any) -> None:
    """This function checks that a day in a form that means one day only is covered whole."""
    whole = (pd.Timestamp("2026-10-27"), pd.Timestamp("2026-10-28"))
    assert query._bounds(day, day) == whole


def test_build_where() -> None:
    """This function checks that _build_where combines codes, dates, text filters and raw SoQL."""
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
    # Markets to add to a text filter, and markets to leave out.
    also = {"x": ["1"], "y": []}
    assert query._build_where(
        None, None, None, {"x": "a", "y": "b"}, "c > 1", also, ["2", "3"]
    ) == (
        "(upper(x) IN ('A') OR cftc_contract_market_code IN ('1')) "
        "AND upper(y) IN ('B') AND cftc_contract_market_code NOT IN ('2', '3') "
        "AND (c > 1)"
    )
    assert (
        query._in_clause("market_and_exchange_names", ["O'Brien"], ignore_case=True)
        == "upper(market_and_exchange_names) IN ('O''BRIEN')"
    )


def test_as_list_and_codes() -> None:
    """This function checks _as_list and _codes."""
    assert query._as_list("CRUDE OIL, LIGHT SWEET") == ["CRUDE OIL, LIGHT SWEET"]
    assert query._as_list((" a ", "", "b")) == ["a", "b"]
    assert query._as_list(" ") == []
    assert query._as_list(67651) == ["67651"]
    assert query._codes(["06765t", "067651"]) == ["06765T", "067651"]
    # A code read as a number lost its leading zero; every code has six characters.
    assert query._codes([67651, "2602"]) == ["067651", "002602"]


@pytest.mark.parametrize(
    ("select", "order"),
    [
        ("distinct commodity_name", "commodity_name"),
        (" DISTINCT a , b", "a,b"),
        ("distinct date_extract_y(d) AS year, a", "year,a"),
        ("distinct coalesce(a, 'x, (y') as `my col`, upper(b)", "`my col`,upper(b)"),
        ("distinct(a)", "(a)"),
        ("distinct a as\tb", "b"),
    ],
)
def test_distinct_order_lists_the_selected_columns(select: str, order: str) -> None:
    """This function checks that a distinct select is ordered by its columns, aliases by name."""
    assert query._DISTINCT.match(select)
    assert query._distinct_order(select) == order


def test_distinct_is_a_keyword_not_a_column() -> None:
    """This function checks that a column whose name starts with or is ``distinct`` is no distinct select."""
    for select in ("", "distinct_n", "a, distinct_n", "distinct", "count(distinct a)"):
        assert not query._DISTINCT.match(select)


@pytest.mark.parametrize(
    "select", ["distinct *", "distinct a, *", "distinct on (a) a, b", "distinct a,"]
)
def test_distinct_order_needs_listed_columns(select: str) -> None:
    """This function checks that columns that cannot be listed ask for an order."""
    with pytest.raises(ValueError, match="pass an order"):
        query._distinct_order(select)
