"""This module holds one live smoke test (opt in with ``-m live``)."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For the type-checking-only import block

import pytest  # For the live marker

from pycftc import (
    CODE_COLUMN,  # For the market code column
    NAME_COLUMN,  # For the market name column
    CotClient,  # For the live client
)

if TYPE_CHECKING:
    pass


@pytest.mark.live
def test_live_wti_and_corn() -> None:
    """This function checks live WTI and corn positioning across the 2022 WTI rename."""
    cot = CotClient()
    wti = cot.disaggregated(search="WTI-PHYSICAL", start="2022-01", end="2022-03")
    assert set(wti[CODE_COLUMN]) == {"067651"}
    assert wti[NAME_COLUMN].nunique() == 2  # renamed in February 2022
    assert len(wti) == 13
    corn = cot.legacy("002602", start="2024-01", end="2024-01", tidy=True)
    assert set(corn["crop"]) == {"all", "old", "other"}
    assert corn["value"].notna().all()
