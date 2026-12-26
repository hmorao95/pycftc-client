"""This module types Socrata rows into DataFrames and the tidy long shape (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING, Any  # For type hints

import pandas as pd  # For typing and reshaping the DataFrames

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.frames import tidy_frame  # For the shared tidy shape

from pycftc.fields import (
    UNITS,  # For the units
    Field,  # For the field record
    parse_field,  # For parsing field names
)
from pycftc.reports import (
    CODE_COLUMN,  # For the market code column
    DATE_COLUMN,  # For the report date column
    NAME_COLUMN,  # For the market name column
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Mapping, Sequence  # For argument types


# The tidy shape: its dimension columns and the key of a tidy row.
_TIDY_DIMS = ("market_code", "market", "measure", "category", "side", "crop")
_TIDY_KEYS = ("date", "market_code", "measure", "category", "side", "crop")
_TIDY_VALUES = ("value", "unit")

# The column with a market's contract size, and what it holds where the CFTC
# counts bushels instead of contracts: "(THOUSAND BUSHELS)".
_SIZE_COLUMN = "contract_units"
_BUSHELS = "THOUSAND BUSHELS"


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _is_date(column: str) -> bool:
    """
    This function tells whether a column holds dates.

    Args:
        column (str): A lower-case column name.

    Returns:
        bool: True for the report date and ``*_date`` aliases.
    """
    return column == DATE_COLUMN or column.endswith("_date")


def _strip(value: object) -> object:
    """
    This function trims the padding the CFTC leaves on codes (``"067 "``, ``"CBT "``).

    Args:
        value (object): A cell.

    Returns:
        object: A string without surrounding blanks; anything else unchanged.
    """
    return value.strip() if isinstance(value, str) else value


def _typed(
    rows: Sequence[Mapping[str, Any]], columns: Sequence[str] = ()
) -> pd.DataFrame:
    """
    This function builds a typed DataFrame from Socrata rows.

    Keys are lower-cased (the supplemental report answers some in mixed case);
    measure columns (:func:`parse_field`) become float64, the report date and
    ``*_date`` columns timestamps, and text is trimmed.

    Args:
        rows (Sequence[Mapping[str, Any]]): The decoded rows.
        columns (Sequence[str]): Column order to impose (from the table's
            metadata), so a column empty in every row still appears; other
            columns follow.

    Returns:
        pd.DataFrame: The typed rows.
    """
    frame = pd.DataFrame([{str(k).lower(): v for k, v in r.items()} for r in rows])
    if columns:
        extra = [c for c in frame.columns if c not in set(columns)]
        frame = frame.reindex(columns=[*columns, *extra])
    for col in frame.columns:
        if parse_field(col) is not None:
            frame[col] = pd.to_numeric(frame[col], errors="coerce").astype("float64")
        elif _is_date(col):
            frame[col] = pd.to_datetime(frame[col], errors="coerce").astype(
                "datetime64[ns]"
            )
        else:
            frame[col] = frame[col].map(_strip)
    return frame


def _in_bushels(frame: pd.DataFrame) -> pd.Series:
    """
    This function marks the rows whose positions the CFTC gives in thousand bushels.

    The CFTC did so for grains of earlier years: the codes that ended in
    December 1997 (corn ``002601``, Chicago wheat ``001601`` and others), a
    few small markets until 2000, and mini soybeans (``005603``) until April
    2010. Every other figure is a number of contracts.

    Args:
        frame (pd.DataFrame): The typed wide rows of one report.

    Returns:
        pd.Series: True for those rows.
    """
    if _SIZE_COLUMN not in frame:
        return pd.Series(data=False, index=frame.index)
    size = frame[_SIZE_COLUMN].astype("string").str.upper().str.strip("() ")
    return size.eq(_BUSHELS).fillna(value=False).astype(bool)


def _to_tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """
    This function melts a wide COT frame to the tidy long shape.

    One row per report date, market and measure column: ``date``,
    ``market_code``, ``market``, ``measure``, ``category``, ``side``,
    ``crop``, ``value`` (float64) and ``unit``. Empty cells are dropped. Rows
    are sorted by market code, measure, category, side, crop, then date, so
    a market's series stays together across its renames. Values are as
    published; positions and changes that the CFTC gives in thousand bushels
    (:func:`_in_bushels`) say so in ``unit``.

    Args:
        frame (pd.DataFrame): The typed wide rows of one report.

    Returns:
        pd.DataFrame: The tidy frame.
    """
    fields = {c: f for c in frame.columns if (f := parse_field(c)) is not None}
    ids = [DATE_COLUMN, CODE_COLUMN, NAME_COLUMN]
    long = (
        frame[[*ids, *fields]]
        .melt(id_vars=ids, var_name="field", ignore_index=False)
        .dropna(subset=["value"])
        .rename(
            columns={
                DATE_COLUMN: "date",
                CODE_COLUMN: "market_code",
                NAME_COLUMN: "market",
            }
        )
    )
    for i, part in enumerate(Field._fields):
        long[part] = long["field"].map({c: f[i] for c, f in fields.items()})
    unit = long["measure"].map(UNITS)
    # The melted rows keep the index of the wide row they come from.
    in_bushels = long.index.isin(frame.index[_in_bushels(frame)])
    long["unit"] = unit.mask(in_bushels & unit.eq("contracts"), _BUSHELS.lower())
    tidy = tidy_frame(long, _TIDY_DIMS)
    return tidy.sort_values([*_TIDY_KEYS[1:], "date"], kind="stable").reset_index(
        drop=True
    )
