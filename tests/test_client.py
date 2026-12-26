"""
This module tests :mod:`pycftc.client`, never on the network.

The fake service is fed to the client by monkeypatching
:meth:`CotClient._request` (the single HTTP choke point), or a fake
``requests.Session`` is put underneath it.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import builtins  # For hiding polars from the import system
import json  # For reading the written JSON
import logging  # For log levels and the HTTP loggers
from pathlib import Path  # For the temporary output paths
from typing import TYPE_CHECKING, Any, cast  # For type hints and casts

import pandas as pd  # For reading back the written files
import polars as pl  # For the polars frame type
import pytest  # For fixtures, monkeypatching and raises
import requests  # For the session type
from wrapkit.incremental import SchemaChangeError  # For the column-change error

from pycftc import (
    CODE_COLUMN,  # For the market code column
    DATE_COLUMN,  # For the report date column
    RATE_LIMIT,  # For the rate limit
    TOKEN_ENVS,  # For the token variables
    CotClient,  # For the client
    RateLimitError,  # For the error a too-fast rate raises
    frames,  # For the tidy keys
    incremental,  # For the last stored date
)
from pycftc import client as client_module  # For patching the client module
from tests.fakes import (
    _META_BY_FAMILY,  # For the metadata of each report family
    FakeResponse,  # For canned responses
    FakeSession,  # For the fake session
    FakeSocrata,  # For the fake Socrata service
    _made_up,  # For made-up rows of a market
    _session_client,  # For a client on a fake session
)

if TYPE_CHECKING:
    pass


def test_get_data_wide_frame(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that the wide frame keeps the CFTC's columns, typed and sorted."""
    frame = client.get_data("disaggregated", None, "2026-10", "2026-10")
    meta_cols = [c["fieldName"] for c in _META_BY_FAMILY["disaggregated"]["columns"]]
    assert list(frame.columns) == meta_cols
    assert frame[DATE_COLUMN].dtype == "datetime64[ns]"
    assert frame["m_money_positions_long_all"].dtype == "float64"
    assert frame["open_interest_all"].dtype == "float64"
    # Sorted by date, then code; text trimmed ("067 " on the portal).
    assert list(frame[CODE_COLUMN]) == ["023651", "067651", "023651", "067651"]
    assert list(frame[DATE_COLUMN].dt.day) == [20, 20, 27, 27]
    assert set(frame["cftc_commodity_code"]) == {"067", "023"}
    wti = frame[frame[CODE_COLUMN] == "067651"].iloc[-1]
    assert wti["m_money_positions_long_all"] == 157433
    assert wti["futonly_or_combined"] == "FutOnly"
    # Metadata, then one page of rows ordered by date and code.
    assert [p for p, _ in fake.calls] == [
        "resource/72hh-3qpy.json",
        "api/views/72hh-3qpy.json",
    ]
    params = fake.data_calls()[0]
    assert params["$order"] == f"{DATE_COLUMN},{CODE_COLUMN}"
    assert params["$where"] == (
        "report_date_as_yyyy_mm_dd >= '2026-10-01T00:00:00' "
        "AND report_date_as_yyyy_mm_dd < '2026-11-01T00:00:00'"
    )
    only_wti = client.get_data("disaggregated", "067651")
    assert set(only_wti[CODE_COLUMN]) == {"067651"}
    assert fake.wheres()[-1] == "cftc_contract_market_code IN ('067651')"


def test_get_data_lower_cases_supplemental_keys(client: CotClient) -> None:
    """This function checks that the supplemental report's mixed-case keys become the metadata's names."""
    frame = client.supplemental(commodity="corn")
    assert "ncomm_postions_long_all_nocit" in frame.columns
    assert not [c for c in frame.columns if c != c.lower()]
    corn = frame.set_index(CODE_COLUMN).loc["002602"]
    assert corn["ncomm_postions_long_all_nocit"] > 0
    assert corn["cit_positions_long_all"] > 0


def test_get_data_fills_missing_cells(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that a column empty in every row still appears (Socrata drops empty keys)."""
    for row in fake.rows["gpe5-46if"]:
        row.pop("traders_dealer_long_all", None)
    frame = client.tff()
    assert frame["traders_dealer_long_all"].isna().all()
    assert frame["traders_dealer_long_all"].dtype == "float64"


def test_get_data_pages_and_caps(
    client: CotClient, fake: FakeSocrata, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that get_data pages and caps the rows."""
    monkeypatch.setattr(client_module, "_PAGE_SIZE", 3)
    assert len(client.legacy()) == 4
    assert [q["$offset"] for q in fake.data_calls()] == ["0", "3"]
    fake.calls.clear()
    assert len(client.get_data("legacy", max_rows=2)) == 2
    assert [q["$limit"] for q in fake.data_calls()] == ["2"]


def test_get_data_empty(client: CotClient) -> None:
    """This function checks that an empty answer is an empty frame with the report's columns."""
    frame = client.tff(combined=True)
    assert frame.empty
    assert DATE_COLUMN in frame.columns
    tidy = client.tff(combined=True, tidy=True)
    assert tidy.empty
    assert list(tidy.columns) == [
        "date",
        "market_code",
        "market",
        "measure",
        "category",
        "side",
        "crop",
        "value",
        "unit",
    ]


def test_get_data_refuses_empty_markets(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that ``markets=[]`` raises instead of fetching the whole table."""
    with pytest.raises(ValueError, match="markets was given but holds no"):
        client.legacy([])
    with pytest.raises(ValueError, match="markets was given"):
        client.disaggregated(["", " "], search="crude")
    assert fake.calls == []


@pytest.mark.parametrize("name", ["commodity", "subgroup", "group"])
@pytest.mark.parametrize("empty", [[], "", "  ", [""], pd.Series([], dtype=str)])
def test_get_data_refuses_empty_filters(
    client: CotClient, fake: FakeSocrata, tmp_path: Path, name: str, empty: Any
) -> None:
    """This function checks that an empty label filter raises instead of fetching the whole table."""
    path = tmp_path / "x.csv"
    with pytest.raises(ValueError, match=f"{name} was given but holds no value"):
        client.get_data("legacy", **{name: empty})
    with pytest.raises(ValueError, match=f"{name} was given"):
        client.update_csv(path, "legacy", **{name: empty})
    assert fake.calls == []
    assert not path.exists()


def test_get_data_rejects_bad_payload(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that get_data rejects a bad payload."""
    fake.rows["72hh-3qpy"] = {"error": True}
    with pytest.raises(RuntimeError, match="Unexpected answer for 72hh-3qpy"):
        client.disaggregated()


@pytest.mark.parametrize(
    ("method", "kwargs", "dataset_id"),
    [
        ("legacy", {}, "6dca-aqww"),
        ("legacy", {"combined": True}, "jun7-fc8e"),
        ("disaggregated", {}, "72hh-3qpy"),
        ("disaggregated", {"combined": True}, "kh3c-gbw2"),
        ("tff", {}, "gpe5-46if"),
        ("tff", {"combined": True}, "yw9f-hn96"),
        ("supplemental", {}, "4zgm-a668"),
    ],
)
def test_helpers_map_to_their_table(
    client: CotClient,
    fake: FakeSocrata,
    method: str,
    kwargs: dict[str, Any],
    dataset_id: str,
) -> None:
    """This function checks that each report helper reads its table, futures only or combined."""
    getattr(client, method)(start="2026-10-27", **kwargs)
    assert next(p for p, _ in fake.calls) == f"resource/{dataset_id}.json"


def test_helpers_pass_filters(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that the report helpers pass their filters on."""
    client.legacy(["002602"], group="agriculture", subgroup="grains", commodity="corn")
    assert fake.wheres() == [
        (
            "cftc_contract_market_code IN ('002602') "
            "AND upper(commodity_name) IN ('CORN') "
            "AND upper(commodity_subgroup_name) IN ('GRAINS') "
            "AND upper(commodity_group_name) IN ('AGRICULTURE')"
        )
    ]


# --------------------------------------------------------------------------- #
# Markets and search
# --------------------------------------------------------------------------- #
def test_markets_one_row_per_code(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that markets collapse a code's renames into one row."""
    table = client.markets()
    assert list(table.columns) == [
        "market_code",
        "market",
        "commodity",
        "subgroup",
        "group",
        "first_date",
        "last_date",
        "reports",
        "names",
    ]
    by_code = table.set_index("market_code")
    assert sorted(by_code.index) == ["001602", "002602", "023651", "067651", "06765T"]
    wti = by_code.loc["067651"]
    assert wti["market"] == "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE"
    assert wti["names"] == (
        "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE; "
        "CRUDE OIL, LIGHT SWEET - NEW YORK MERCANTILE EXCHANGE"
    )
    assert wti["first_date"] == pd.Timestamp("2006-06-13")
    assert wti["last_date"] == pd.Timestamp("2026-10-27")
    assert wti["reports"] == 817 + 247
    # Sorted by group: agriculture first.
    assert list(table["group"])[:2] == ["AGRICULTURE", "AGRICULTURE"]
    # The grouped request.
    params = fake.calls[0][1]
    assert params["$group"].startswith("cftc_contract_market_code,")
    assert "count(*) as reports" in params["$select"]
    # Memoised per client.
    client.markets(group="agriculture")
    assert len(fake.calls) == 1


def test_markets_filters(client: CotClient) -> None:
    """This function checks the filters of markets."""
    assert list(client.markets(search="crude oil, light")["market_code"]) == ["067651"]
    assert list(client.markets(search=["brent", "06765t"])["market_code"]) == ["06765T"]
    assert list(client.markets(search="023651")["market_code"]) == ["023651"]
    assert set(client.markets(group="Agriculture")["market_code"]) == {
        "001602",
        "002602",
    }
    assert list(client.markets(commodity="corn")["market_code"]) == ["002602"]
    assert len(client.markets(subgroup=["petroleum and products"])) == 2
    assert client.markets(search="nothing like this").empty


def test_markets_empty_answer(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks markets on an empty answer."""
    fake.markets = []
    table = client.markets("legacy")
    assert table.empty
    assert "names" in table.columns


def test_search_resolves_codes(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that a search finds a market under any of its names, then filters by code."""
    client.disaggregated(search="crude oil, light sweet")
    assert fake.wheres() == ["cftc_contract_market_code IN ('067651')"]
    client.disaggregated(["067651", "002602"], search=["wti", "corn"])
    assert fake.wheres()[-1] == "cftc_contract_market_code IN ('002602', '067651')"
    with pytest.raises(ValueError, match="matches search 'gold'; see markets"):
        client.disaggregated(search="gold")
    with pytest.raises(ValueError, match=r"among \['023651'\]"):
        client.disaggregated("023651", search="wheat")


# --------------------------------------------------------------------------- #
# Filters by commodity, subgroup and group
# --------------------------------------------------------------------------- #
_INDEX = ("BROAD INDEX", "STOCK INDICES", "FINANCIAL INSTRUMENTS")
_COIN = ("COIN", "DIGITAL ASSET", "FINANCIAL INSTRUMENTS")
_WEEKS = ("2026-10-20", "2026-10-27")
_WEEKLY = [f"{d:%Y-%m-%d}" for d in pd.date_range("2026-10-06", periods=8, freq="7D")]


@pytest.fixture
def labelled(fake: FakeSocrata) -> FakeSocrata:
    """This function gives the TFF table made-up markets, some of them without a subgroup and group."""
    fake.markets = None
    fake.rows["gpe5-46if"] = [
        *_made_up("100001", "BIG INDEX", _INDEX, *_WEEKS),
        # The same commodity, but no subgroup and group.
        *_made_up("100002", "MINI INDEX", ("BROAD INDEX", None, None), *_WEEKS),
        # Renamed into a commodity of its own; the earlier one settles it.
        *_made_up("100003", "RENAMED", ("BROAD INDEX", None, None), _WEEKS[0]),
        *_made_up("100003", "RENAMED", ("OWN INDEX", None, None), _WEEKS[1]),
        # Two subgroups for one commodity: only the group is certain.
        *_made_up("200001", "COIN A", _COIN, *_WEEKS),
        *_made_up("200002", "COIN B", ("COIN", "OTHER ASSET", _COIN[2]), *_WEEKS),
        *_made_up("200003", "COIN C", ("COIN", None, None), *_WEEKS),
        # No other market of its commodity.
        *_made_up("300001", "ALONE", ("ALONE", None, None), *_WEEKS),
        *_made_up("400001", "CORN", ("CORN", "GRAINS", "AGRICULTURE"), *_WEEKS),
    ]
    return fake


def _codes(frame: pd.DataFrame) -> list[str]:
    """This function lists the market codes of a wide frame, each once."""
    return sorted(set(frame[CODE_COLUMN]))


def test_group_finds_markets_published_without_one(
    client: CotClient, labelled: FakeSocrata, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a market without a group gets that of its commodity's other markets."""
    expected = ["100001", "100002", "100003", "200001", "200002", "200003"]
    frame = client.tff(group="financial instruments")
    assert _codes(frame) == expected
    assert len(frame) == 2 * len(expected)
    # The rows stay as published: the empty cells are not filled.
    mini = frame[frame[CODE_COLUMN] == "100002"]
    assert mini["commodity_group_name"].isna().all()
    # The group goes to the portal, with the codes it would miss.
    assert labelled.wheres()[-1] == (
        "(upper(commodity_group_name) IN ('FINANCIAL INSTRUMENTS') OR "
        "cftc_contract_market_code IN ('100002', '100003', '200003'))"
    )
    # The listing says the same.
    listed = client.markets("tff", group="financial instruments")
    assert sorted(listed["market_code"]) == expected
    assert set(listed["group"]) == {"FINANCIAL INSTRUMENTS"}
    # The one market that nothing settles is named.
    (warning,) = [r.getMessage() for r in caplog.records]
    assert "300001 (ALONE)" in warning
    assert "without a subgroup or group" in warning


def test_subgroup_leaves_out_what_is_not_certain(
    client: CotClient, labelled: FakeSocrata, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a commodity with two subgroups settles none, and a warning says so."""
    assert _codes(client.tff(subgroup="Stock Indices")) == [
        "100001",
        "100002",
        "100003",
    ]
    assert "200003 (COIN), 300001 (ALONE)" in caplog.text
    caplog.clear()
    assert _codes(client.tff(subgroup=["digital asset"])) == ["200001"]
    assert "200003 (COIN), 300001 (ALONE)" in caplog.text
    # Not when another filter leaves those markets out anyway.
    caplog.clear()
    client.tff("100001", subgroup="stock indices")
    client.tff(commodity="broad index", group="financial instruments")
    assert not caplog.records


def test_filters_without_exceptions_are_sent_as_given(
    client: CotClient, labelled: FakeSocrata, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that only the markets chosen by the other filters are looked at."""
    client.tff(["100001", "400001"], group="financial instruments")
    assert labelled.wheres()[-1] == (
        "cftc_contract_market_code IN ('100001', '400001') "
        "AND upper(commodity_group_name) IN ('FINANCIAL INSTRUMENTS')"
    )
    client.tff(search="mini", group="financial instruments")
    assert labelled.wheres()[-1] == (
        "cftc_contract_market_code IN ('100002') AND "
        "(upper(commodity_group_name) IN ('FINANCIAL INSTRUMENTS') OR "
        "cftc_contract_market_code IN ('100002'))"
    )
    assert not caplog.records


def test_group_filter_on_a_table_without_groups(
    client: CotClient, fake: FakeSocrata
) -> None:
    """This function checks that a listing without any group is read, and a filter on it raises."""
    fake.markets = None
    fake.rows["gpe5-46if"] = _made_up("1", "X", ("X", None, None), *_WEEKS)
    assert client.markets("tff")["group"].isna().all()
    with pytest.raises(ValueError, match=r"No tff market has group .*1 \(X\)"):
        client.tff(group="financial instruments")


@pytest.fixture
def relabelled(fake: FakeSocrata) -> FakeSocrata:
    """This function gives the legacy table markets whose commodity name changed."""
    grain, energy = ("GRAINS", "AGRICULTURE"), ("COAL", "NATURAL RESOURCES")
    fake.markets = None
    fake.rows["6dca-aqww"] = [
        *_made_up("039601", "ROUGH RICE", ("COAL", *grain), "1995-07-25"),
        *_made_up("039601", "ROUGH RICE", ("RICE", *grain), "1995-08-01", *_WEEKS),
        *_made_up("024656", "COAL", ("COAL", *energy), "1995-07-25", *_WEEKS),
        *_made_up("0063CW", "CREDITS", ("OLD LABEL", *energy), _WEEKS[0]),
        *_made_up("0063CW", "CREDITS", ("NEW LABEL", *energy), _WEEKS[1]),
    ]
    return fake


def test_commodity_returns_the_whole_history(
    client: CotClient, relabelled: FakeSocrata, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a market is chosen by its latest commodity name, with all its rows."""
    rice = client.legacy(commodity="rice")
    listed = client.markets("legacy", commodity="rice").iloc[0]
    assert len(rice) == listed["reports"] == 4
    assert rice[DATE_COLUMN].min() == listed["first_date"]
    assert not caplog.records
    # The rows that carried another commodity's name are not in its series.
    coal = client.legacy(commodity="Coal")
    assert _codes(coal) == ["024656"]
    assert len(coal) == 3
    assert relabelled.wheres()[-1] == (
        "upper(commodity_name) IN ('COAL') "
        "AND cftc_contract_market_code NOT IN ('039601')"
    )
    (warning,) = [r.getMessage() for r in caplog.records]
    assert warning == (
        "legacy: commodity ['COAL'] leaves out 039601, once listed so and now "
        "under 'RICE'."
    )
    # Several names: a market that moved from one to the other is complete.
    caplog.clear()
    both = client.legacy(commodity=["old label", "new label"])
    assert len(both) == 2
    assert not caplog.records


def test_commodity_no_longer_in_use(
    client: CotClient, relabelled: FakeSocrata, tmp_path: Path
) -> None:
    """This function checks that a name the CFTC gave up raises and names the new one, also for a stored file."""
    path = tmp_path / "x.csv"
    new = relabelled.rows["6dca-aqww"].pop()
    client.update_csv(path, "legacy", commodity="old label")
    written = path.read_bytes()
    relabelled.rows["6dca-aqww"].append(new)
    later = CotClient()
    for call in (later.legacy, lambda **k: later.update_csv(path, "legacy", **k)):
        with pytest.raises(ValueError, match="No legacy market has commodity") as info:
            call(commodity="old label")
        assert "0063CW, once listed so and now under 'NEW LABEL'" in str(info.value)
    assert path.read_bytes() == written
    # With the new name the same file goes on.
    assert len(later.update_csv(path, "legacy", commodity="new label")) == 1
    with pytest.raises(ValueError, match=r"has commodity \['NONE SUCH'\]; see markets"):
        later.legacy(commodity="none such")
    with pytest.raises(ValueError, match=r"No legacy market among \['039601'\] has"):
        later.legacy("039601", commodity="new label")


def test_long_lists_of_markets_are_cut(
    client: CotClient, fake: FakeSocrata, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that a warning names ten markets and counts the rest."""
    fake.markets = None
    group = ("G", "NATURAL RESOURCES")
    fake.rows["6dca-aqww"] = [
        row
        for i in range(12)
        for label, week in zip(("OLD", "NEW"), _WEEKS, strict=True)
        for row in _made_up(f"{i:06}", "CREDITS", (label, *group), week)
    ]
    fake.rows["6dca-aqww"] += _made_up("9", "ENDED", ("OLD", *group), _WEEKS[0])
    assert _codes(client.legacy(commodity="old")) == ["9"]
    assert "000009 and 2 more, once listed so and now under 'NEW'" in caplog.text


# --------------------------------------------------------------------------- #
# Tidy and polars
# --------------------------------------------------------------------------- #
def test_tidy_shape(client: CotClient) -> None:
    """This function checks that the tidy shape decodes every measure column."""
    tidy = client.disaggregated(tidy=True)
    assert list(tidy.columns) == [
        "date",
        "market_code",
        "market",
        "measure",
        "category",
        "side",
        "crop",
        "value",
        "unit",
    ]
    assert str(tidy["date"].dtype) == "datetime64[ns]"
    assert tidy["value"].dtype == "float64"
    assert tidy["market_code"].dtype == "string"
    assert set(tidy["unit"]) == {"contracts", "percent", "traders"}
    assert tidy["value"].notna().all()
    # One row per key; a market's series stays together, dates ascending.
    assert not tidy.duplicated(list(frames._TIDY_KEYS)).any()
    assert (tidy["market_code"].iloc[0], tidy["market_code"].iloc[-1]) == (
        "023651",
        "067651",
    )
    mm = tidy[
        (tidy["market_code"] == "067651")
        & (tidy["measure"] == "positions")
        & (tidy["category"] == "managed_money")
        & (tidy["side"] == "long")
        & (tidy["crop"] == "all")
    ]
    assert list(mm["date"].dt.day) == [20, 27]
    assert mm["value"].iloc[-1] == 157433
    assert mm["unit"].iloc[-1] == "contracts"


def test_tidy_legacy_crop_years(client: CotClient) -> None:
    """This function checks that the legacy spread columns land on the right crop years."""
    tidy = client.legacy("002602", "2026-10-27", tidy=True)
    spread = tidy[
        (tidy["measure"] == "positions")
        & (tidy["category"] == "noncommercial")
        & (tidy["side"] == "spread")
    ].set_index("crop")["value"]
    wide = client.legacy("002602", "2026-10-27").iloc[-1]
    assert spread["all"] == wide["noncomm_postions_spread_all"]
    assert spread["old"] == wide["noncomm_positions_spread"]
    assert spread["other"] == wide["noncomm_positions_spread_1"]
    assert spread["all"] > spread["old"] > spread["other"]


def test_tidy_unit_of_the_old_grain_codes(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that figures the CFTC gives in thousand bushels are not called contracts."""
    grains = ("CORN", "GRAINS", "AGRICULTURE")
    name = "CORN - CHICAGO BOARD OF TRADE"
    cells = {"change_in_open_interest_all": "-5", "traders_tot_all": "7"}
    fake.rows["6dca-aqww"] = [
        *_made_up("002601", name, grains, "1997-12-30",
                  contract_units="(THOUSAND BUSHELS)", **cells),
        *_made_up("002602", name, grains, "1998-01-06",
                  contract_units="(CONTRACTS OF 5,000 BUSHELS)", **cells),
        # The CFTC gives some markets no units.
        *_made_up("002603", name, grains, "1998-01-06", **cells),
    ]  # fmt: skip
    tidy = client.legacy(tidy=True)
    units = tidy.set_index(["market_code", "measure"])["unit"].to_dict()
    assert units == {
        ("002601", "positions"): "thousand bushels",
        ("002601", "change"): "thousand bushels",
        ("002601", "traders"): "traders",
        ("002602", "positions"): "contracts",
        ("002602", "change"): "contracts",
        ("002602", "traders"): "traders",
        ("002603", "positions"): "contracts",
        ("002603", "change"): "contracts",
        ("002603", "traders"): "traders",
    }
    # The figures stay as published.
    assert set(tidy.loc[tidy["measure"] == "positions", "value"]) == {1000.0}


def test_tidy_drops_empty_cells(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that the tidy shape drops empty cells."""
    for row in fake.rows["gpe5-46if"]:
        row.pop("dealer_positions_long_all")
    tidy = client.tff(tidy=True)
    assert not (
        (tidy["category"] == "dealer")
        & (tidy["measure"] == "positions")
        & (tidy["side"] == "long")
    ).any()


def test_polars_output(client: CotClient) -> None:
    """This function checks the polars output."""
    wide = client.disaggregated(as_polars=True)
    assert isinstance(wide, pl.DataFrame)
    assert wide.height == 4
    for method in ("legacy", "tff", "supplemental"):
        assert isinstance(getattr(client, method)(as_polars=True), pl.DataFrame)
    tidy = client.get_data("legacy", tidy=True, as_polars=True)
    assert "measure" in tidy.columns


def test_polars_missing_gives_hint(
    client: CotClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that a missing polars gives a hint."""
    real_import = builtins.__import__

    def no_polars(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_polars)
    with pytest.raises(ImportError, match=r"pycftc-client\[polars\]"):
        client.tff(as_polars=True)


# --------------------------------------------------------------------------- #
# Columns and query
# --------------------------------------------------------------------------- #
def test_columns_describe_measures(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that columns describes the measures."""
    cols = client.columns("disaggregated", combined=True).set_index("column")
    assert len(cols) == 194
    row = cols.loc["prod_merc_positions_long_1"]
    assert row["title"] == "Prod_Merc_Positions_Long_Old"
    assert (row["measure"], row["category"], row["side"], row["crop"], row["unit"]) == (
        "positions",
        "producer_merchant",
        "long",
        "old",
        "contracts",
    )
    assert not cols.loc["commodity_name", "measure"]
    client.metadata("disaggregated", combined=True)
    assert len(fake.calls) == 1


def test_query_translates_soql(client: CotClient, fake: FakeSocrata) -> None:
    """This function checks that query translates SoQL clauses and filters."""
    frame = client.query(
        "legacy", where="open_interest_all > 0", commodity_name="CORN", limit=1
    )
    assert len(frame) == 1
    assert frame["open_interest_all"].dtype == "float64"
    params = fake.calls[-1][1]
    assert params == {
        "$where": "open_interest_all > 0",
        "commodity_name": "CORN",
        "$order": ":id",
        "$limit": "1",
        "$offset": "0",
    }
    client.query(
        "6dca-aqww", max_rows=5, **{"$group": "commodity_name", "$offset": "1"}
    )
    params = fake.calls[-1][1]
    assert params["$order"] == "commodity_name"
    assert params["$offset"] == "1"
    assert params["$limit"] == "5"
    client.query("legacy", order="id DESC", limit="10", max_rows=2)
    assert fake.calls[-1][1]["$limit"] == "2"
    assert fake.calls[-1][1]["$order"] == "id DESC"


def test_query_aggregate_without_group_has_no_default_order(
    client: CotClient, fake: FakeSocrata
) -> None:
    """This function checks that an ungrouped aggregate gets no ``:id`` order, which Socrata refuses."""
    client.query(
        "disaggregated",
        select="count(*) as n",
        where="cftc_contract_market_code='067651'",
    )
    assert "$order" not in fake.calls[-1][1]
    client.query("disaggregated", select="SUM(open_interest_all) as oi")
    assert "$order" not in fake.calls[-1][1]
    # A grouped aggregate is ordered by its group; plain columns by the row id.
    client.query("disaggregated", select="count(*) as n", group="commodity_name")
    assert fake.calls[-1][1]["$order"] == "commodity_name"
    client.query("disaggregated", select="market_and_exchange_names", max_rows=1)
    assert fake.calls[-1][1]["$order"] == ":id"


def test_query_distinct_is_ordered_by_its_columns(
    client: CotClient, fake: FakeSocrata
) -> None:
    """This function checks that a distinct select never gets ``:id``, which Socrata refuses (HTTP 500)."""
    client.query("disaggregated", select="distinct commodity_name", max_rows=1)
    assert fake.calls[-1][1]["$order"] == "commodity_name"
    # Its own columns, not the group's, since only those are in the answer.
    client.query(
        "disaggregated",
        select="distinct count(*) as n",
        group="commodity_name",
        max_rows=1,
    )
    assert fake.calls[-1][1]["$order"] == "n"
    # One row answers an ungrouped aggregate; an order you pass is kept.
    client.query("disaggregated", select="distinct count(*) as n", max_rows=1)
    assert "$order" not in fake.calls[-1][1]
    client.query("disaggregated", select="distinct *", order="id", max_rows=1)
    assert fake.calls[-1][1]["$order"] == "id"
    calls = len(fake.calls)
    with pytest.raises(ValueError, match="pass an order"):
        client.query("disaggregated", select="distinct *")
    assert len(fake.calls) == calls


def test_request_always_calls_the_api() -> None:
    """This function checks that every request goes to the API; repeating one calls it again."""
    session = FakeSession(
        FakeResponse(200, [{"a": "1"}]), FakeResponse(200, [{"a": "2"}])
    )
    cot = _session_client(session)
    params = [("$limit", "5")]
    assert cot._request("resource/72hh-3qpy.json", params) == [{"a": "1"}]
    call = session.calls[0]
    assert call["url"] == "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
    assert call["params"] == params
    # No token, no X-App-Token header: only the client's User-Agent.
    assert call["headers"] == {"User-Agent": cot.user_agent}
    assert call["timeout"] == pytest.approx(60.0)
    # The same request again is answered by the API, not from storage.
    assert cot._request("resource/72hh-3qpy.json", params) == [{"a": "2"}]
    assert len(session.calls) == 2


def test_default_session() -> None:
    """This function checks that the client's own session sends the client's User-Agent; repr shows settings."""
    session = FakeSession(FakeResponse(200, []))
    cot = _session_client(session)
    assert cot.user_agent.startswith("Mozilla/5.0")
    assert "pycftc-client/" in cot.user_agent
    assert "https://github.com/hmorao95/pycftc-client" in cot.user_agent
    cot._request("resource/x.json")
    assert session.calls[0]["headers"]["User-Agent"] == cot.user_agent
    assert repr(CotClient()) == "CotClient(api_key=unset, timeout=60.0)"
    assert repr(CotClient(timeout=5)) == "CotClient(api_key=unset, timeout=5)"
    with CotClient() as own:
        assert isinstance(own.session, requests.Session)


def test_callers_session_keeps_its_user_agent() -> None:
    """This function checks that a caller's session that sets a User-Agent keeps it (force_user_agent off)."""
    assert CotClient.force_user_agent is False
    session = FakeSession(FakeResponse(200, []))
    session.headers["User-Agent"] = "my-app/1.0"
    cot = _session_client(session)
    cot._request("resource/x.json")
    assert "User-Agent" not in (session.calls[0].get("headers") or {})
    cot.close()
    # The caller's session is left open.
    assert cot.session is cast("requests.Session", session)


@pytest.mark.parametrize("env", TOKEN_ENVS)
def test_app_token_header_and_redaction(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    env: str,
) -> None:
    """This function checks that the token goes in the header, never in a log line."""
    token = "secret-token-123456"  # ruff: ignore[hardcoded-password-string] - a fake token
    monkeypatch.setenv(env, token)
    session = FakeSession(FakeResponse(200, []))
    cot = _session_client(session)
    assert token not in repr(cot)
    assert repr(cot) == "CotClient(api_key=set, timeout=60.0)"
    with caplog.at_level(logging.DEBUG, logger="pycftc"):
        cot._request("resource/72hh-3qpy.json", [("$limit", "1")])
        logging.getLogger("pycftc").warning("leak %s", token)
    assert session.calls[0]["headers"] == {
        "User-Agent": cot.user_agent,
        "X-App-Token": token,
    }
    assert token not in caplog.text
    assert "leak ***" in caplog.text
    # An explicit empty token overrides the environment.
    plain = _session_client(FakeSession(), app_token="")
    assert plain._api_key is None


def test_cftc_token_wins_over_soda(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that CFTC_APP_TOKEN wins over SODA_APP_TOKEN."""
    token = "cftc-token-abcdef"  # ruff: ignore[hardcoded-password-string] - a fake token
    monkeypatch.setenv("CFTC_APP_TOKEN", token)
    monkeypatch.setenv("SODA_APP_TOKEN", "soda-token-abcdef")
    assert _session_client(FakeSession())._api_key == token


def test_http_errors_are_short() -> None:
    """This function checks that HTTP errors are short."""
    query_error = {
        "message": (
            "Query coordinator error: query.soql.no-such-column; "
            "No such column: foo; position: Map(row -> 1, column -> 9, line -> SELECT)"
        ),
        "errorCode": "query.soql.no-such-column",
    }
    session = FakeSession(
        FakeResponse(400, query_error),
        FakeResponse(
            404, {"code": "dataset.missing", "error": True, "message": "Not found"}
        ),
        FakeResponse(404, None, "<html>Not found</html>"),
        FakeResponse(403, None, ""),
        FakeResponse(400, ["odd"]),
        FakeResponse(400, {"error": True}),
    )
    cot = _session_client(session)
    with pytest.raises(RuntimeError, match=r"No such column: foo$"):
        cot._request("resource/x.json")
    with pytest.raises(
        RuntimeError, match=r"HTTP 404\) for resource/x.json: Not found"
    ):
        cot._request("resource/x.json")
    with pytest.raises(RuntimeError, match="<html>Not found</html>"):
        cot._request("resource/x.json")
    with pytest.raises(RuntimeError, match=r"HTTP 403.*Reason"):
        cot._request("resource/x.json")
    with pytest.raises(RuntimeError, match=r"\['odd'\]"):
        cot._request("resource/x.json")
    with pytest.raises(RuntimeError, match="True"):
        cot._request("resource/x.json")


def test_retries_on_server_errors() -> None:
    """This function checks the retries on server errors."""
    session = FakeSession(
        FakeResponse(503, {"message": "busy"}), FakeResponse(200, [1])
    )
    cot = _session_client(session, max_retries=2)
    assert cot._request("resource/x.json") == [1]
    assert len(session.calls) == 2


# --------------------------------------------------------------------------- #
# Request limit
# --------------------------------------------------------------------------- #
def test_rate_limit_is_the_crawl_delay() -> None:
    """This function checks that the limit is robots.txt's one second, and the default rate is the limit."""
    assert RATE_LIMIT.interval == pytest.approx(1.0)
    assert "Crawl-delay: 1" in RATE_LIMIT.source
    assert CotClient()._throttle.interval == pytest.approx(1.0)


def test_rate_cannot_exceed_or_disable_the_limit() -> None:
    """This function checks that a faster rate raises; None and 0 mean the limit; slower is allowed."""
    with pytest.raises(RateLimitError, match="Crawl-delay"):
        CotClient(requests_per_second=2.0)
    assert CotClient(requests_per_second=None)._throttle.interval == pytest.approx(1.0)
    assert CotClient(requests_per_second=0)._throttle.interval == pytest.approx(1.0)
    assert CotClient(requests_per_second=0.5)._throttle.interval == pytest.approx(2.0)


def test_every_page_and_retry_waits(
    monkeypatch: pytest.MonkeyPatch, throttle_sleeps: list[float]
) -> None:
    """This function checks that pages and retries each wait on one throttle shared by all clients."""
    monkeypatch.setattr(client_module, "_PAGE_SIZE", 2)
    session = FakeSession(
        FakeResponse(200, [{"a": "1"}, {"a": "2"}]),
        FakeResponse(503, {"message": "busy"}),
        FakeResponse(200, [{"a": "3"}]),
    )
    waits: list[None] = []
    cot = _session_client(session)
    real_wait = cot._throttle.wait

    def counted() -> None:
        """This function counts the wait, then waits."""
        waits.append(None)
        real_wait()

    monkeypatch.setattr(cot._throttle, "wait", counted)
    assert len(cot._rows("x-y", [("$order", ":id")])) == 3
    assert len(session.calls) == 3
    assert len(waits) == 3
    # The first request goes at once; the second page waits a full second
    # for the limit, then the 503 backs off one second, which already spaces
    # the retry by the limit (the clock moves on by each sleep only). The fake
    # clock adds each sleep to the real start time, so rounding can leave the
    # retry a leftover wait of a few femtoseconds: only real waits count.
    assert _real_waits(throttle_sleeps) == [1.0, 1.0]
    # A second client shares the budget: its first request waits too.
    other = _session_client(FakeSession(FakeResponse(200, [])))
    throttle_sleeps.clear()
    other._request("resource/x.json")
    assert _real_waits(throttle_sleeps) == [1.0]


def _real_waits(sleeps: list[float]) -> list[float]:
    """
    This function drops the rounding leftovers from recorded sleeps.

    Args:
        sleeps (list[float]): The recorded sleeps, in seconds.

    Returns:
        list[float]: The sleeps of a microsecond or more.
    """
    return [seconds for seconds in sleeps if seconds >= 1e-6]


# --------------------------------------------------------------------------- #
# Writers and incremental updates
# --------------------------------------------------------------------------- #
def test_writers(client: CotClient, tmp_path: Path) -> None:
    """This function checks the writers."""
    csv = client.to_csv(tmp_path / "d.csv", "disaggregated", as_polars=True)
    assert len(pd.read_csv(csv)) == 4
    xlsx = client.to_excel(tmp_path / "d.xlsx", "legacy", tidy=True)
    assert pd.read_excel(xlsx, sheet_name="data")["measure"].notna().all()
    parquet = client.to_parquet(tmp_path / "d.parquet", "tff")
    assert len(pd.read_parquet(parquet)) == 2
    records = json.loads(
        client.to_json(tmp_path / "d.json", "supplemental").read_text()
    )
    assert records[0][DATE_COLUMN].startswith("2026-10-27")


def test_new_observations(client: CotClient, fake: FakeSocrata, tmp_path: Path) -> None:
    """This function checks new_observations."""
    old = client.disaggregated(tidy=True)
    first_week = old[old["date"] == pd.Timestamp("2026-10-20")]
    new = client.new_observations(first_week, "disaggregated", tidy=True)
    assert set(new["date"]) == {pd.Timestamp("2026-10-27")}
    # A revised value is picked up; without revisions it is not.
    fake.rows["72hh-3qpy"][0]["open_interest_all"] = "1"
    revised = client.new_observations(old, "disaggregated", tidy=True)
    assert len(revised) == 1
    assert revised["value"].iloc[0] == 1
    assert client.new_observations(
        old, "disaggregated", tidy=True, include_revisions=False
    ).empty
    # The wide shape, against a CSV and a missing file.
    wide = tmp_path / "w.csv"
    client.to_csv(wide, "legacy")
    assert client.new_observations(wide, "legacy").empty
    assert len(client.new_observations(tmp_path / "none.csv", "legacy")) == 4


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_cycle(
    client: CotClient, fake: FakeSocrata, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that update_csv creates, re-runs, then upserts a new week and a revision."""
    path = tmp_path / "wti.csv"
    rows = fake.rows["72hh-3qpy"]
    latest = [
        r for r in rows if r["report_date_as_yyyy_mm_dd"].startswith("2026-10-27")
    ]
    fake.rows["72hh-3qpy"] = [r for r in rows if r not in latest]
    created = client.update_csv(path, "disaggregated", start="2026", tidy=tidy)
    assert len(pd.read_csv(path)) == len(created)
    assert fake.wheres()[-1] == "report_date_as_yyyy_mm_dd >= '2026-01-01T00:00:00'"
    # Nothing new: the file is left alone; the look-back stops at its first date.
    assert client.update_csv(path, "disaggregated", tidy=tidy).empty
    assert fake.wheres()[-1] == "report_date_as_yyyy_mm_dd >= '2026-10-20T00:00:00'"
    # A new week arrives and an old value is revised.
    fake.rows["72hh-3qpy"] = [*fake.rows["72hh-3qpy"], *latest]
    fake.rows["72hh-3qpy"][0]["open_interest_all"] = "1"
    delta = client.update_csv(path, "disaggregated", tidy=tidy)
    stored = pd.read_csv(path, dtype={"market_code": str, CODE_COLUMN: str})
    if tidy:
        assert len(delta) == len(created) + 1
        assert len(stored) == 2 * len(created)
        oi = stored[(stored["measure"] == "positions") & (stored["category"] == "all")]
        assert min(oi.loc[oi["crop"] == "all", "value"]) == 1
    else:
        assert len(delta) == 3
        assert len(stored) == 4
        assert list(stored[CODE_COLUMN]) == ["023651", "067651", "023651", "067651"]
        assert min(stored["open_interest_all"]) == 1
    assert stored.columns[0] == ("date" if tidy else "id")


def test_update_csv_does_not_grow_backwards(
    client: CotClient, fake: FakeSocrata, tmp_path: Path
) -> None:
    """This function checks that the look-back stops at the file's first date, so a second run adds nothing."""
    path = tmp_path / "x.csv"
    corn = ("CORN", "GRAINS", "AGRICULTURE")
    fake.rows["6dca-aqww"] = _made_up("002602", "CORN", corn, *_WEEKLY)
    client.update_csv(path, "legacy", start=_WEEKLY[5])
    written = path.read_bytes()
    assert client.update_csv(path, "legacy").empty
    assert path.read_bytes() == written
    # A look-back shorter than the file is counted from the last date.
    client.update_csv(path, "legacy", lookback_days=7)
    assert fake.wheres()[-1].endswith(f">= '{_WEEKLY[6]}T00:00:00'")
    # An explicit start still reaches further back.
    assert len(client.update_csv(path, "legacy", start=_WEEKLY[0])) == 5


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_fetches_the_history_of_new_markets(
    client: CotClient,
    fake: FakeSocrata,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    tidy: bool,
) -> None:
    """This function checks that a market new to a file is stored from the file's first date."""
    path = tmp_path / "x.csv"
    column = "market_code" if tidy else CODE_COLUMN
    grains = ("GRAINS", "AGRICULTURE")
    fake.markets = None
    fake.rows["6dca-aqww"] = [
        # A column that the other market leaves empty.
        *_made_up("001602", "WHEAT", ("WHEAT", *grains), *_WEEKLY,
                  contract_units="(CONTRACTS OF 5,000 BUSHELS)"),
        *_made_up("002602", "CORN", ("CORN", *grains), *_WEEKLY),
        *_made_up("005602", "SOYBEANS", ("SOYBEANS", *grains), *_WEEKLY),
    ]  # fmt: skip
    client.update_csv(path, "legacy", markets="002602", start=_WEEKLY[1], tidy=tidy)
    with caplog.at_level(logging.INFO, logger="pycftc"):
        added = client.update_csv(
            path, "legacy", markets=["001602", "002602"], lookback_days=7, tidy=tidy
        )
    first = _WEEKLY[1]
    assert f"001602 new to the file; fetched from {first}" in caplog.text
    # Only the new market is asked for again.
    assert fake.wheres()[-1] == (
        "cftc_contract_market_code IN ('001602') "
        f"AND report_date_as_yyyy_mm_dd >= '{first}T00:00:00'"
    )
    stored = pd.read_csv(path, dtype=str)
    assert stored[column].value_counts().to_dict() == {"001602": 7, "002602": 7}
    assert set(added[column]) == {"001602"}
    assert len(added) == 7
    # The same through a filter; a later run fetches once.
    client.update_csv(path, "legacy", group="agriculture", lookback_days=7, tidy=tidy)
    assert len(pd.read_csv(path)) == 21
    count = len(fake.data_calls())
    client.update_csv(path, "legacy", group="agriculture", lookback_days=7, tidy=tidy)
    assert len(fake.data_calls()) == count + 1


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_adds_markets_that_have_ended(
    client: CotClient, fake: FakeSocrata, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a new market is stored also if its last report is before the look-back."""
    path = tmp_path / "x.csv"
    column = "market_code" if tidy else CODE_COLUMN
    grains = ("GRAINS", "AGRICULTURE")
    fake.markets = None
    fake.rows["6dca-aqww"] = [
        *_made_up("002602", "CORN", ("CORN", *grains), *_WEEKLY),
        *_made_up("001602", "WHEAT", ("WHEAT", *grains), *_WEEKLY[:4]),
        *_made_up("005602", "SOYBEANS", ("SOYBEANS", *grains), *_WEEKLY[:3]),
        # Ended before the file begins.
        *_made_up("004603", "OATS", ("OATS", *grains), _WEEKLY[0]),
    ]
    options: dict[str, Any] = {"lookback_days": 7, "tidy": tidy}
    client.update_csv(path, "legacy", markets="002602", start=_WEEKLY[1], tidy=tidy)
    # The codes may come from a generator.
    asked = ["002602", "001602", "004603"]
    client.update_csv(path, "legacy", markets=(c for c in asked), **options)
    held = {"002602": 7, "001602": 3}
    assert pd.read_csv(path, dtype=str)[column].value_counts().to_dict() == held
    # One that ended is enough: the look-back has no row then.
    assert client.update_csv(path, "legacy", markets="001602", **options).empty
    client.update_csv(path, "legacy", group="agriculture", **options)
    held["005602"] = 2
    assert pd.read_csv(path, dtype=str)[column].value_counts().to_dict() == held
    # Nothing is asked for twice.
    count = len(fake.data_calls())
    assert client.update_csv(path, "legacy", group="agriculture", **options).empty
    assert client.update_csv(path, "legacy", markets=asked, **options).empty
    assert len(fake.data_calls()) == count + 2


def test_update_csv_new_market_after_an_explicit_start(
    client: CotClient,
    fake: FakeSocrata,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """This function checks that a start given is kept to, and a warning names the markets it cuts."""
    path = tmp_path / "x.csv"
    corn = ("CORN", "GRAINS", "AGRICULTURE")
    fake.rows["6dca-aqww"] = [
        *_made_up("002602", "CORN", corn, *_WEEKLY),
        *_made_up("001602", "WHEAT", corn, *_WEEKLY),
    ]
    client.update_csv(path, "legacy", markets="002602")
    both = ["001602", "002602"]
    assert len(client.update_csv(path, "legacy", markets=both, start=_WEEKLY[6])) == 2
    (warning,) = [r.getMessage() for r in caplog.records]
    assert "001602 new to the file, added from 2026-11-17 only" in warning
    assert f"start={_WEEKLY[0]!r}" in warning
    # The way out it names, which cuts nothing and so warns no more.
    caplog.clear()
    assert len(client.update_csv(path, "legacy", markets=both, start=_WEEKLY[0])) == 6
    path.unlink()
    client.update_csv(path, "legacy", markets="002602")
    client.update_csv(path, "legacy", markets=both, start=None)
    assert not caplog.records


def _two_tables(fake: FakeSocrata) -> None:
    """This function gives the legacy table and its combined twin the same market with other figures."""
    corn = ("CORN", "GRAINS", "AGRICULTURE")
    for table, kind, held in (
        ("6dca-aqww", "FutOnly", "900"),
        ("jun7-fc8e", "Combined", "1200"),
    ):
        fake.rows[table] = _made_up(
            "002602", "CORN", corn, *_WEEKLY,
            futonly_or_combined=kind, open_interest_all=held,
        )  # fmt: skip


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize("combined", [False, True])
def test_update_refuses_the_other_table(
    client: CotClient, fake: FakeSocrata, tmp_path: Path, *, tidy: bool, combined: bool
) -> None:
    """This function checks that futures only and combined figures are not mixed in one file."""
    _two_tables(fake)
    path = tmp_path / "x.csv"
    client.update_csv(path, "legacy", combined=combined, tidy=tidy)
    written = path.read_bytes()
    names = ["legacy", "legacy_combined"]
    stored, asked = names[combined], names[not combined]
    message = f"holds rows of {stored}, but {asked} was asked for"
    with pytest.raises(ValueError, match=message) as info:
        client.update_csv(path, "legacy", combined=not combined, tidy=tidy)
    assert ("Pass combined=True" if combined else "Leave out combined") in str(
        info.value
    )
    with pytest.raises(ValueError, match=message):
        client.new_observations(path, asked, tidy=tidy)
    with pytest.raises(ValueError, match=message):
        client.new_observations(client.get_data(stored, tidy=tidy), asked, tidy=tidy)
    assert path.read_bytes() == written
    # The right table still goes on, also by its key.
    assert client.update_csv(path, stored, tidy=tidy).empty


def test_update_takes_a_revision_for_what_it_is(
    client: CotClient, fake: FakeSocrata, tmp_path: Path
) -> None:
    """This function checks that a corrected figure is stored, not taken for the other table."""
    _two_tables(fake)
    path = tmp_path / "x.csv"
    client.update_csv(path, "legacy", tidy=True)
    fake.rows["6dca-aqww"][-1]["open_interest_all"] = "901"
    changed = client.update_csv(path, "legacy", tidy=True)
    assert list(changed["value"]) == [901.0]
    # The supplemental report has one table only: nothing to compare.
    fake.rows["4zgm-a668"] = _made_up("002602", "CORN", ("C", "G", "A"), *_WEEKLY)
    client.update_csv(tmp_path / "s.csv", "supplemental", tidy=True)
    fake.rows["4zgm-a668"][-1]["open_interest_all"] = "1"
    assert len(client.update_csv(tmp_path / "s.csv", "supplemental", tidy=True)) == 1


@pytest.mark.parametrize("tidy", [False, True])
def test_update_refuses_another_report(
    client: CotClient, fake: FakeSocrata, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a file of one report is not updated or compared with another."""
    path = tmp_path / "x.csv"
    client.update_csv(path, "disaggregated", tidy=tidy)
    written = path.read_bytes()
    count = len(fake.calls)
    message = "holds rows of the disaggregated report, but {} was asked for"
    # The report is named also when combined differs as well.
    for asked in ("legacy", "legacy_combined"):
        with pytest.raises(ValueError, match=message.format(asked)):
            client.update_csv(path, asked, tidy=tidy)
    # It is seen before anything is fetched.
    assert len(fake.calls) == count
    for existing in (path, client.disaggregated(tidy=tidy)):
        with pytest.raises(ValueError, match=message.format("legacy")):
            client.new_observations(existing, "legacy", tidy=tidy)
    assert path.read_bytes() == written


def test_update_csv_shape_mismatch(client: CotClient, tmp_path: Path) -> None:
    """This function checks that a CSV in the other shape is refused, not overwritten."""
    path = tmp_path / "x.csv"
    client.update_csv(path, "legacy")
    with pytest.raises(ValueError, match="no 'date' column; is it a tidy extract"):
        client.update_csv(path, "legacy", tidy=True)


def test_update_csv_empty_answer_keeps_file(
    client: CotClient, fake: FakeSocrata, tmp_path: Path
) -> None:
    """This function checks that an answer without rows leaves a stored file as it is."""
    path = tmp_path / "x.csv"
    client.update_csv(path, "disaggregated", start="2026")
    written = path.read_bytes()
    assert b"\r\n" not in written
    fake.rows["72hh-3qpy"] = []
    assert client.update_csv(path, "disaggregated").empty
    assert path.read_bytes() == written


def test_update_csv_refuses_other_columns(client: CotClient, tmp_path: Path) -> None:
    """This function checks that a stored file with other columns raises and is left as it is."""
    path = tmp_path / "x.csv"
    client.update_csv(path, "legacy")
    stored = pd.read_csv(path, dtype=str)
    stored.drop(columns=stored.columns[-1]).to_csv(path, index=False)
    written = path.read_bytes()
    with pytest.raises(SchemaChangeError, match="add"):
        client.update_csv(path, "legacy")
    assert path.read_bytes() == written


def test_update_csv_empty_files(client: CotClient, tmp_path: Path) -> None:
    """This function checks that an empty file, or one without dates, is written from scratch."""
    path = tmp_path / "x.csv"
    path.write_text("")
    assert len(client.update_csv(path, "tff")) == 2
    path.write_text(f"{DATE_COLUMN},{CODE_COLUMN}\n")
    assert incremental._last_date(path, DATE_COLUMN) is None
