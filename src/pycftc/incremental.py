"""This module handles incremental updates: what a stored extract holds and the compared columns (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For reading the stored CSV's dates

from pycftc.fields import (
    parse_field,  # For the trader categories of a wide extract
)
from pycftc.reports import (
    _CATEGORIES,  # For the categories of each report
    _TABLE_COLUMN,  # For the column that names a row's table
    CODE_COLUMN,  # For the market code column
    DATE_COLUMN,  # For the report date column
    _twin,  # For the table a file may hold instead
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Iterable, Sequence  # For the column list types
    from pathlib import Path  # For the CSV path type

    from pycftc.reports import (
        Dataset,  # For the dataset record type
    )

# What an update reads of a stored extract, tidy or wide.
_STORED = {
    "date", "market_code", "measure", "category", "side", "crop", "value",
    DATE_COLUMN, CODE_COLUMN, _TABLE_COLUMN,
}  # fmt: skip


def _last_date(path: Path, column: str) -> pd.Timestamp | None:
    """
    This function returns the latest date stored in a CSV, if any.

    Args:
        path (Path): The CSV.
        column (str): Its date column.

    Returns:
        pd.Timestamp | None: The latest date, or ``None`` for a missing or
        empty file.

    Raises:
        ValueError: If the file has no such column (it was written in the
            other shape).
    """
    if not path.exists() or not path.stat().st_size:
        return None
    header = pd.read_csv(path, nrows=0).columns
    if column not in header:
        shape = "tidy" if column == "date" else "wide"
        msg = f"{path} has no {column!r} column; is it a {shape} extract?"
        raise ValueError(msg)
    dates = pd.read_csv(path, usecols=[column], dtype=str)[column].dropna()
    if dates.empty:
        return None
    return pd.to_datetime(dates, format="ISO8601").max()


def _stored_rows(path: Path, column: str) -> pd.DataFrame:
    """
    This function reads what a stored CSV holds: its dates, markets and kind of figures.

    Args:
        path (Path): The CSV.
        column (str): Its date column.

    Returns:
        pd.DataFrame: The columns of ``_STORED`` that the file has, as text
        but for the date; no rows for a missing or empty file.
    """
    if _last_date(path, column) is None:
        return pd.DataFrame({column: pd.Series(dtype="datetime64[ns]")})
    rows = pd.read_csv(path, dtype=str, usecols=lambda c: c in _STORED)
    rows[column] = pd.to_datetime(rows[column], format="ISO8601")
    return rows.dropna(subset=[column])


def _refuse_other_report(
    rows: pd.DataFrame, columns: Iterable[str], spec: Dataset, source: str
) -> None:
    """
    This function refuses an extract whose own rows say that they are from another table.

    The trader categories show the report family: the tidy shape has them in a
    column, the wide shape in its column names. The wide shape also has the
    CFTC's column for futures only or combined.

    Args:
        rows (pd.DataFrame): The stored rows, of which ``category`` and
            ``futonly_or_combined`` are read.
        columns (Iterable[str]): Every column of the extract.
        spec (Dataset): The table asked for.
        source (str): What holds the rows, for the message.

    Raises:
        ValueError: If any row is from another report, or from the report's
            other table.
    """
    stored = {f.category for c in columns if (f := parse_field(c)) is not None}
    if "category" in rows:
        stored = set(rows["category"].dropna())
    for report, categories in _CATEGORIES.items():
        if report != spec.report and stored & categories:
            msg = (
                f"{source} holds rows of the {report} report, but {spec.key} was "
                "asked for. Keep a file for each report; if this one was updated "
                "with both, delete it and fetch it again."
            )
            raise ValueError(msg)
    if _TABLE_COLUMN in rows:
        kinds = rows[_TABLE_COLUMN].dropna().astype(str).str.lower()
        if (kinds.str.startswith("c") != spec.combined).any():
            raise ValueError(_other_table(spec, source))


def _other_table(spec: Dataset, source: str) -> str:
    """
    This function words the refusal of an extract from a report's other table.

    Args:
        spec (Dataset): The table asked for.
        source (str): What holds the rows.

    Returns:
        str: The message.
    """
    twin = _twin(spec)
    stored = twin.key if twin else "another table"
    advice = "Leave out combined" if spec.combined else "Pass combined=True"
    return (
        f"{source} holds rows of {stored}, but {spec.key} was asked for. {advice} to "
        "go on with it, or keep a file for each table; if this one was updated with "
        "both, delete it and fetch it again."
    )


def _open_interest(rows: pd.DataFrame) -> pd.Series:
    """
    This function takes each market's open interest from tidy rows.

    Args:
        rows (pd.DataFrame): Tidy rows, stored or fresh.

    Returns:
        pd.Series: The figures, by date and market code.
    """
    total = rows["measure"].eq("positions")
    for column in ("category", "side", "crop"):
        total &= rows[column].eq("all")
    held = rows[total]
    dates = pd.to_datetime(held["date"], format="ISO8601")
    values = pd.to_numeric(held["value"]).astype("float64")
    return values.groupby([dates, held["market_code"].astype(str)]).last()


def _join_markets(
    fresh: pd.DataFrame, history: Sequence[pd.DataFrame], column: str
) -> pd.DataFrame:
    """
    This function replaces the rows of the markets fetched again.

    Args:
        fresh (pd.DataFrame): The rows of the look-back.
        history (Sequence[pd.DataFrame]): Longer extracts of some markets.
        column (str): The market code column.

    Returns:
        pd.DataFrame: One frame with the columns of ``fresh``.
    """
    codes = {code for part in history for code in part[column]}
    parts = [fresh[~fresh[column].isin(codes)], *history]
    parts = [part for part in parts if len(part)]
    # A text column that is empty in one part and not in another has two types.
    mixed = {c: object for c in fresh if len({part[c].dtype for part in parts}) > 1}
    return pd.concat([part.astype(mixed) for part in parts], ignore_index=True)


def _numeric(values: Sequence[str]) -> list[str]:
    """
    This function returns the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: All of them except the text ``unit``.
    """
    return [c for c in values if c != "unit"]
