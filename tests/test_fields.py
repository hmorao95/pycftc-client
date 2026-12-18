"""This module tests :mod:`pycftc.fields`: field names."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For the type-checking-only import block

import pytest  # For parametrising

from pycftc import (
    REPORTS,  # For the report families
    UNITS,  # For the units
    Field,  # For the field record
    parse_field,  # For parsing field names
)
from tests.fakes import _META_BY_FAMILY  # For the metadata of each report family

if TYPE_CHECKING:
    pass


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("open_interest_all", ("positions", "all", "all", "all")),
        ("open_interest_other", ("positions", "all", "all", "other")),
        ("traders_tot_old", ("traders", "all", "all", "old")),
        ("traders_tot_rept_long_all", ("traders", "total_reportable", "long", "all")),
        ("m_money_positions_long_all", ("positions", "managed_money", "long", "all")),
        ("m_money_positions_spread", ("positions", "managed_money", "spread", "all")),
        (
            "prod_merc_positions_short_1",
            ("positions", "producer_merchant", "short", "old"),
        ),
        (
            "prod_merc_positions_short_2",
            ("positions", "producer_merchant", "short", "other"),
        ),
        ("swap__positions_short_all", ("positions", "swap_dealer", "short", "all")),
        ("change_in_noncomm_spead_all", ("change", "noncommercial", "spread", "all")),
        # The legacy trap: the bare name is the old crop, the typo the "all".
        (
            "noncomm_postions_spread_all",
            ("positions", "noncommercial", "spread", "all"),
        ),
        ("noncomm_positions_spread", ("positions", "noncommercial", "spread", "old")),
        (
            "noncomm_positions_spread_1",
            ("positions", "noncommercial", "spread", "other"),
        ),
        ("pct_of_oi_lev_money_short", ("pct_of_oi", "leveraged_funds", "short", "all")),
        (
            "conc_net_le_8_tdr_short_other",
            ("concentration_net", "top_8", "short", "other"),
        ),
        ("conc_gross_le_4_tdr_long_1", ("concentration_gross", "top_4", "long", "old")),
        (
            "NComm_Postions_Long_All_NoCIT",
            ("positions", "noncommercial_ex_index", "long", "all"),
        ),
        (
            "Pct_OI_Tot_Rept_Long_All_NoCIT",
            ("pct_of_oi", "total_reportable", "long", "all"),
        ),
        ("change_cit_short_all", ("change", "index_traders", "short", "all")),
        ("change_open_interest_all", ("change", "all", "all", "all")),
        ("market_and_exchange_names", None),
        ("cftc_contract_market_code", None),
        ("report_date_as_yyyy_mm_dd", None),
        ("commodity", None),
    ],
)
def test_parse_field(name: str, expected: tuple[str, ...] | None) -> None:
    """This function checks the parsing of field names, including the CFTC's misspellings and traps."""
    assert parse_field(name) == (Field(*expected) if expected else None)


@pytest.mark.parametrize("family", REPORTS)
def test_parse_field_agrees_with_the_cftc_titles(family: str) -> None:
    """
    This function checks that every numeric column parses, and its field name means what its title says.

    The portal's column titles (``Prod_Merc_Positions_Long_Old``) always spell
    out the crop year, while the field names lose it (``_1``) or, for one
    legacy column, get it wrong, so the two decode independently.
    """
    columns = _META_BY_FAMILY[family]["columns"]
    fields = []
    for col in columns:
        field = parse_field(col["fieldName"])
        assert (field is not None) == (col["dataTypeName"] == "number"), col
        assert field == parse_field(col["name"]), col
        if field is not None:
            assert field.measure in UNITS
            fields.append(field)
    assert len(fields) == len(set(fields))


def test_field_vocabulary_by_family() -> None:
    """This function checks that each family has its own trader categories."""

    def categories(family: str) -> set[str]:
        cols = _META_BY_FAMILY[family]["columns"]
        found = {parse_field(c["fieldName"]) for c in cols} - {None}
        return {f.category for f in found if f is not None}

    shared = {"all", "total_reportable", "nonreportable"}
    assert categories("legacy") == shared | {
        "commercial",
        "noncommercial",
        "top_4",
        "top_8",
    }
    assert categories("disaggregated") == shared | {
        "producer_merchant",
        "swap_dealer",
        "managed_money",
        "other_reportable",
        "top_4",
        "top_8",
    }
    assert categories("tff") == shared | {
        "dealer",
        "asset_manager",
        "leveraged_funds",
        "other_reportable",
        "top_4",
        "top_8",
    }
    assert categories("supplemental") == shared | {
        "commercial_ex_index",
        "noncommercial_ex_index",
        "index_traders",
    }
