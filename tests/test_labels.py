"""This module tests the commodity, subgroup and group of markets: gaps, changed names and filters."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For the made-up listings
import pytest  # For parametrize

from pycftc import CODE_COLUMN, labels, reports  # For the names and helpers tested


def _listing(*rows: tuple[str, str | None, str | None, str | None]) -> pd.DataFrame:
    """This function builds a listing: code, commodity, subgroup and group, oldest first per code."""
    return pd.DataFrame(rows, columns=[CODE_COLUMN, *reports._LABELS.values()])


def _table(listing: pd.DataFrame) -> pd.DataFrame:
    """This function gives the present labels of a listing's codes under their short names."""
    return labels._complete_labels(listing).rename(
        columns={column: name for name, column in reports._LABELS.items()}
    )


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["CORN"], ("GRAINS", "AGRICULTURE")),
        # The latest name decides, an earlier one only when it says nothing.
        (["CORN", "GAS"], ("ENERGY", "NATURAL")),
        (["CORN", "NEW"], ("GRAINS", "AGRICULTURE")),
        # Two subgroups for one commodity settle none, but the group is certain.
        (["CORN", "METAL"], (None, "NATURAL")),
        (["NEW"], (None, None)),
        ([None], (None, None)),
    ],
)
def test_complete_labels(
    names: list[str | None], expected: tuple[str | None, str | None]
) -> None:
    """This function checks the subgroup and group a market gets when the CFTC gives none."""
    listing = _listing(
        ("1", "CORN", "GRAINS", "AGRICULTURE"),
        ("2", "GAS", "ENERGY", "NATURAL"),
        ("3", "METAL", "BASE", "NATURAL"),
        ("4", "METAL", "PRECIOUS", "NATURAL"),
        *(("9", name, None, None) for name in names),
    )
    found = labels._complete_labels(listing)
    assert tuple(None if pd.isna(v) else v for v in found.loc["9"][1:]) == expected
    assert list(found.loc["3"]) == ["METAL", "BASE", "NATURAL"]


def test_match_labels() -> None:
    """This function checks which markets pass a filter and where their rows disagree."""
    listing = _listing(
        ("1", "OLD", "S", "G"),
        ("1", "NEW", "S", "G"),
        ("2", "NEW", None, None),
        ("3", "NEW", "S", "G"),
        ("3", "OTHER", "S", "G"),
        ("4", "ALONE", None, None),
    )
    table = _table(listing)
    match = labels._match_labels(listing, table, {"commodity": ["NEW"]})
    assert match.chosen == ["1", "2"]
    assert match.also == {"commodity_name": ["1"]}
    assert match.without == ["3"]
    assert match.reasons == ["3, once listed so and now under 'OTHER'"]
    match = labels._match_labels(listing, table, {"group": ["G"]})
    assert match.chosen == ["1", "2", "3"]
    assert match.also == {"commodity_group_name": ["2"]}
    assert match.without == []
    (reason,) = match.reasons
    assert reason.startswith("4 (ALONE), published without a subgroup or group")
    both = {"commodity": ["NEW"], "group": ["G"]}
    match = labels._match_labels(listing, table, both)
    assert match.also == {"commodity_name": ["1"], "commodity_group_name": ["2"]}
    assert match.without == ["3"]


def test_match_labels_of_an_empty_listing() -> None:
    """This function checks that a table without rows has no market, and no error of its own."""
    match = labels._match_labels(_listing(), _table(_listing()), {"group": ["G"]})
    assert match == ([], {"commodity_group_name": []}, [], [])


def test_some() -> None:
    """This function checks that a message names ten items and counts the rest."""
    assert labels._some(["a", "b"]) == "a, b"
    assert labels._some([str(i) for i in range(12)]).endswith("8, 9 and 2 more")
