"""This module tests :mod:`pycftc.reports`: the registry and its resolution."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For the type-checking-only import block

import pytest  # For parametrising and raises

from pycftc import (
    DATASETS,  # For the dataset registry
    REPORTS,  # For the report families
    CotClient,  # For the client's dataset listing
    parse_field,  # For the categories of a report's columns
    reports,  # For the report helpers
)
from tests.fakes import _META_BY_FAMILY  # For the columns of each report

if TYPE_CHECKING:
    pass


def test_datasets_list_the_seven_tables() -> None:
    """This function checks that datasets lists the seven tables."""
    table = CotClient.datasets()
    assert list(table["key"]) == list(DATASETS)
    assert set(table["dataset_id"]) == {
        "6dca-aqww",
        "jun7-fc8e",
        "72hh-3qpy",
        "kh3c-gbw2",
        "gpe5-46if",
        "yw9f-hn96",
        "4zgm-a668",
    }
    assert set(table["report"]) == set(REPORTS)
    assert table.set_index("key").loc["supplemental", "combined"]


@pytest.mark.parametrize(
    ("report", "combined", "key"),
    [
        ("legacy", False, "legacy"),
        ("Legacy", True, "legacy_combined"),
        (" DISAGGREGATED ", True, "disaggregated_combined"),
        ("tff_combined", False, "tff_combined"),
        ("supplemental", True, "supplemental"),
        ("72HH-3QPY", False, "disaggregated"),
        ("kh3c-gbw2", True, "disaggregated_combined"),
    ],
)
def test_resolve(report: str, *, combined: bool, key: str) -> None:
    """This function checks that _resolve resolves family names, keys and ids."""
    assert reports._resolve(report, combined=combined).key == key


def test_resolve_rejects_unknown() -> None:
    """This function checks that _resolve rejects unknown names."""
    with pytest.raises(ValueError, match="Unknown report 'cot'"):
        reports._resolve("cot")
    with pytest.raises(ValueError, match="Unknown report"):
        reports._resolve("abcd-1234")
    assert reports._dataset_id("tff") == "gpe5-46if"
    assert reports._dataset_id("ABCD-1234") == "abcd-1234"
    with pytest.raises(ValueError, match="Unknown dataset 'x'"):
        reports._dataset_id("x")


def test_twin() -> None:
    """This function checks the other table of each report; the supplemental one has none."""
    assert reports._twin(DATASETS["tff"]) == DATASETS["tff_combined"]
    assert reports._twin(DATASETS["legacy_combined"]) == DATASETS["legacy"]
    assert reports._twin(DATASETS["supplemental"]) is None


@pytest.mark.parametrize("report", REPORTS)
def test_categories_name_one_report(report: str) -> None:
    """This function checks that the categories that tell the reports apart are in one of them only."""
    columns = [c["fieldName"] for c in _META_BY_FAMILY[report]["columns"]]
    present = {f.category for c in columns if (f := parse_field(c)) is not None}
    assert reports._CATEGORIES[report] <= present
    for other, categories in reports._CATEGORIES.items():
        assert other == report or not categories & present
