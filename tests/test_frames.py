"""This module tests :mod:`pycftc.frames`."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For the type-checking-only import block

import pandas as pd  # For the made-up frames

from pycftc import (
    frames,  # For the frame helpers
)

if TYPE_CHECKING:
    pass


def test_typed_query_columns() -> None:
    """This function checks the typed query columns."""
    frame = frames._typed(
        [{"Last_Date": "2026-10-27T00:00:00.000", "n": "3", "cftc_market_code": "CBT "}]
    )
    assert frame["last_date"].dtype == "datetime64[ns]"
    assert frame["n"].iloc[0] == "3"
    assert frame["cftc_market_code"].iloc[0] == "CBT"


def test_in_bushels() -> None:
    """This function checks which rows are counted in bushels: those whose contract units say so."""
    frame = pd.DataFrame(
        {
            "contract_units": [
                "(THOUSAND BUSHELS)",
                "(CONTRACTS OF 5,000 BUSHELS)",
                "(Contracts of 1,000 Bushels)",
                None,
            ]
        }
    )
    assert list(frames._in_bushels(frame)) == [True, False, False, False]
    # A frame without the column, or with no units at all.
    assert not frames._in_bushels(frame[[]]).any()
    assert not frames._in_bushels(frame[3:]).any()
