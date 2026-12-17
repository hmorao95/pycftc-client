"""One live smoke test (opt in with ``-m live``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pycftc import (
    CODE_COLUMN,
    NAME_COLUMN,
    CotClient,
)

if TYPE_CHECKING:
    pass


@pytest.mark.live
def test_live_wti_and_corn() -> None:
    """Live WTI and corn positioning across the 2022 WTI rename."""
    cot = CotClient()
    wti = cot.disaggregated(search="WTI-PHYSICAL", start="2022-01", end="2022-03")
    assert set(wti[CODE_COLUMN]) == {"067651"}
    assert wti[NAME_COLUMN].nunique() == 2  # renamed in February 2022
    assert len(wti) == 13
    corn = cot.legacy("002602", start="2024-01", end="2024-01", tidy=True)
    assert set(corn["crop"]) == {"all", "old", "other"}
    assert corn["value"].notna().all()
