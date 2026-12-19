"""This module handles incremental CSV updates: the last stored date, header-only files and the compared columns (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For reading the stored CSV's dates

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Sequence  # For the column list type
    from pathlib import Path  # For the CSV path type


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


def _holds_no_rows(path: Path) -> bool:
    """
    This function tells whether a stored CSV exists but holds no rows (only its header).

    Args:
        path (Path): The CSV.

    Returns:
        bool: ``True`` for a non-empty file without rows; ``False`` for a
        missing or zero-byte file and for one with rows.
    """
    if not path.exists() or not path.stat().st_size:
        return False
    return pd.read_csv(path, nrows=1, dtype=str).empty


def _numeric(values: Sequence[str]) -> list[str]:
    """
    This function returns the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: All of them except the text ``unit``.
    """
    return [c for c in values if c != "unit"]
