"""This module builds SoQL queries: filters, date bounds and the ``$where`` clause (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For reading a distinct $select
from collections.abc import Iterable  # For telling one filter value from several
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For the period bound timestamps

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.frames import period_end, period_start  # For the period bounds of a date

from pycftc.reports import (
    CODE_COLUMN,  # For the market code column
    DATE_COLUMN,  # For the report date column
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt  # For date types
    from collections.abc import Mapping, Sequence  # For argument types

# A $select that starts with the keyword "distinct" (not a column such as
# "distinct_n").
_DISTINCT = re.compile(r"\s*distinct\b(?=\s*\S)", re.IGNORECASE)

# A date that starts with the day or the month: "01/11/2026", "1.11.26".
_DAY_OR_MONTH_FIRST = re.compile(r"\s*(\d{1,2})([/.-])(\d{1,2})\2(\d{4}|\d{2})\s*")

# Characters in a CFTC contract market code.
_CODE_LENGTH = 6

# The alias that ends a selected column: "date_extract_y(d) as year".
_ALIAS = re.compile(r"\sas\s+(`[^`]+`|\w+)$", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# Query building
# --------------------------------------------------------------------------- #
def _as_list(values: object) -> list[str]:
    """
    This function normalises a filter value to a list of trimmed strings.

    A single string is one value (never split: market names such as
    ``"CRUDE OIL, LIGHT SWEET"`` contain commas).

    Args:
        values (object): A string, a scalar or an iterable of them.

    Returns:
        list[str]: The non-empty values as strings.
    """
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        return [str(values).strip()] if str(values).strip() else []
    return [str(v).strip() for v in values if str(v).strip()]


def _quote(value: str) -> str:
    """
    This function quotes a SoQL string literal.

    Args:
        value (str): The raw value.

    Returns:
        str: The value in single quotes, inner quotes doubled.
    """
    return "'" + value.replace("'", "''") + "'"


def _refuse_two_readings(text: str) -> None:
    """
    This function refuses a date that means one day when read day first and another month first.

    Args:
        text (str): A date bound.

    Raises:
        ValueError: If it is such a date, or its year has two digits.
    """
    if (m := _DAY_OR_MONTH_FIRST.fullmatch(text)) is None:
        return
    first, second, year = int(m[1]), int(m[3]), m[4]
    if len(year) == 2 or (first != second and max(first, second) <= 12):  # ruff: ignore[magic-value-comparison] - digits, months
        msg = f"The date {text!r} can be read in two ways; write it as YYYY-MM-DD."
        raise ValueError(msg)


def _bounds(
    start: str | dt.date | None, end: str | dt.date | None
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """
    This function turns inclusive period bounds into a half-open timestamp range.

    A bound is a period: ``2024``, ``2024-Q2``, ``2024-06`` or a day. ``start``
    is the period's first instant; ``end`` covers its whole period, so the
    exclusive upper bound is the next period's start (the next day for a day).

    Args:
        start (str | dt.date | None): Inclusive lower bound.
        end (str | dt.date | None): Inclusive upper bound.

    Returns:
        tuple[pd.Timestamp | None, pd.Timestamp | None]: ``(lower, upper)``,
        ``upper`` exclusive.

    Raises:
        ValueError: If a bound cannot be parsed or can be read in two ways,
            or if ``start`` is after ``end``.
    """
    lower = upper = None
    if start is not None:
        _refuse_two_readings(str(start))
        lower = period_start(str(start))
    if end is not None:
        text = str(end)
        _refuse_two_readings(text)
        upper = period_end(text)
        # A day (not a year/quarter/month label) parses to itself: include it.
        if upper == period_start(text) and upper == upper.normalize():
            upper += pd.Timedelta(days=1)
    if lower is not None and upper is not None and lower >= upper:
        msg = f"start ({start}) is after end ({end})."
        raise ValueError(msg)
    return lower, upper


def _in_clause(column: str, values: Sequence[str], *, ignore_case: bool) -> str:
    """
    This function builds a SoQL ``IN`` condition.

    Args:
        column (str): The column.
        values (Sequence[str]): The accepted values.
        ignore_case (bool): Compare upper-cased text.

    Returns:
        str: The condition, such as ``upper(commodity_name) IN ('CORN')``.
    """
    if ignore_case:
        rendered = ", ".join(_quote(v.upper()) for v in values)
        return f"upper({column}) IN ({rendered})"
    return f"{column} IN ({', '.join(_quote(v) for v in values)})"


def _label_filters(**filters: object) -> dict[str, list[str]]:
    """
    This function normalises the label filters (``commodity``, ``subgroup``, ``group``).

    Args:
        **filters (object): Each filter's value or values; ``None`` when not
            given.

    Returns:
        dict[str, list[str]]: The upper-case values of each filter given.

    Raises:
        ValueError: If a filter is given but holds no value, which would
            otherwise fetch every market.
    """
    given = {
        name: [v.upper() for v in _as_list(values)]
        for name, values in filters.items()
        if values is not None
    }
    for name, wanted in given.items():
        if not wanted:
            msg = f"{name} was given but holds no value; pass None for every market."
            raise ValueError(msg)
    return given


def _build_where(
    codes: Sequence[str] | None,
    start: str | dt.date | None,
    end: str | dt.date | None,
    text_filters: Mapping[str, object],
    where: str | None,
    also: Mapping[str, Sequence[str]] | None = None,
    without: Sequence[str] = (),
) -> str | None:
    """
    This function combines market codes, date bounds, text filters and raw SoQL into ``$where``.

    Args:
        codes (Sequence[str] | None): Market codes, or ``None`` for all.
        start (str | dt.date | None): Inclusive first report date.
        end (str | dt.date | None): Inclusive last report date.
        text_filters (Mapping[str, object]): Column to value(s), matched
            ignoring case; ``None`` values are skipped.
        where (str | None): Extra raw SoQL condition.
        also (Mapping[str, Sequence[str]] | None): Column of a text filter to
            the market codes that pass it whatever the column holds.
        without (Sequence[str]): Market codes to leave out.

    Returns:
        str | None: The clause, or ``None`` when there is nothing to filter.
    """
    parts: list[str] = []
    if codes:
        parts.append(_in_clause(CODE_COLUMN, codes, ignore_case=False))
    lower, upper = _bounds(start, end)
    if lower is not None:
        parts.append(f"{DATE_COLUMN} >= '{lower.isoformat()}'")
    if upper is not None:
        parts.append(f"{DATE_COLUMN} < '{upper.isoformat()}'")
    for column, values in text_filters.items():
        if values is not None and (items := _as_list(values)):
            part = _in_clause(column, items, ignore_case=True)
            if also and also.get(column):
                more = _in_clause(CODE_COLUMN, also[column], ignore_case=False)
                part = f"({part} OR {more})"
            parts.append(part)
    if without:
        left_out = ", ".join(_quote(v) for v in without)
        parts.append(f"{CODE_COLUMN} NOT IN ({left_out})")
    if where:
        parts.append(f"({where})")
    return " AND ".join(parts) or None


def _codes(values: object) -> list[str]:
    """
    This function normalises market codes (``"067651"``, ``"06765t"``) to the CFTC's form.

    That is upper case and six characters: a code read as a number, by a
    spreadsheet for example, has lost its leading zeros and gets them back.

    Args:
        values (object): One code or several.

    Returns:
        list[str]: The codes.
    """
    codes = [v.upper() for v in _as_list(values)]
    return [c.zfill(_CODE_LENGTH) if c.isdigit() else c for c in codes]


def _split_columns(text: str) -> list[str]:
    """
    This function splits a column list on its commas, leaving those in calls and quotes alone.

    Args:
        text (str): Columns, such as ``"a, coalesce(b, 'x, y') as c"``.

    Returns:
        list[str]: The columns, trimmed.
    """
    parts, depth, quote = [""], 0, ""
    for char in text:
        if quote:
            quote = "" if char == quote else quote
        elif char in "'`\"":
            quote = char
        elif char in "()":
            depth += 1 if char == "(" else -1
        elif char == "," and not depth:
            parts.append("")
            continue
        parts[-1] += char
    return [p.strip() for p in parts]


def _distinct_order(select: str) -> str:
    """
    This function returns the ``$order`` that pages a ``distinct`` select without overlaps.

    The rows of such a query differ in at least one selected column, so
    ordering by all of them fixes their order. An aliased column is ordered by
    its alias.

    Args:
        select (str): A ``$select`` that starts with ``distinct``.

    Returns:
        str: The selected columns, separated by commas.

    Raises:
        ValueError: If the columns are not listed one by one (``distinct *``,
            ``distinct on (...)``), so there is nothing to order by.
    """
    columns = _split_columns(_DISTINCT.sub("", select, count=1))
    if any(
        not c or c.endswith("*") or re.match(r"on\s*\(", c, re.IGNORECASE)
        for c in columns
    ):
        msg = (
            f"Cannot tell how to order select={select!r}; list the columns or pass "
            "an order that no two rows share, so that pages do not overlap."
        )
        raise ValueError(msg)
    aliases = [(_ALIAS.search(c), c) for c in columns]
    return ",".join(alias[1] if alias else c for alias, c in aliases)
