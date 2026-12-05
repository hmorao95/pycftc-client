"""Unit tests for :mod:`pycftc`.

The tests never touch the network: a small in-memory Socrata service answers
the client with metadata, rows and market listings trimmed from live answers of
the CFTC Public Reporting Environment (``tests/fixtures``). It is fed to the
client by monkeypatching :meth:`CotClient._request` (the single HTTP choke
point), or a fake ``requests.Session`` is put underneath it.
"""

from __future__ import annotations

import builtins
import copy
import json
import logging
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import fire
import pandas as pd
import polars as pl
import pytest
import requests

from pycftc import (
    CODE_COLUMN,
    DATASETS,
    DATE_COLUMN,
    NAME_COLUMN,
    RATE_LIMIT,
    REPORTS,
    TOKEN_ENVS,
    UNITS,
    CotClient,
    Field,
    RateLimitError,
    core,
    parse_field,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> Any:
    """Read one fixture."""
    return json.loads((FIXTURES / name).read_text("utf-8"))


# Metadata per report family; the combined tables have the same columns.
_META_BY_FAMILY = {f: _load(f"meta_{f}.json") for f in REPORTS}

# Rows per Socrata id, trimmed from live answers (report weeks 2026-10-20/27).
_ROW_FILES = {
    "6dca-aqww": "rows_legacy_fut.json",  # corn 002602, WTI 067651
    "jun7-fc8e": "rows_legacy_comb.json",  # corn
    "72hh-3qpy": "rows_disagg_fut.json",  # natural gas 023651, WTI 067651
    "kh3c-gbw2": "rows_disagg_comb.json",  # corn
    "gpe5-46if": "rows_tff_fut.json",  # E-mini S&P 500 13874A
    "4zgm-a668": "rows_cit.json",  # wheat 001602, corn 002602 (mixed-case keys)
}


# --------------------------------------------------------------------------- #
# A fake Socrata service
# --------------------------------------------------------------------------- #
_CODES = re.compile(r"cftc_contract_market_code IN \(([^)]*)\)")
_FROM = re.compile(r"report_date_as_yyyy_mm_dd >= '([^']+)'")
_UNTIL = re.compile(r"report_date_as_yyyy_mm_dd < '([^']+)'")


def _matches(row: dict[str, Any], where: str) -> bool:
    """Apply the market-code and date parts of a ``$where`` clause to a row."""
    date = row["report_date_as_yyyy_mm_dd"][:19]
    if (m := _CODES.search(where)) and row[
        "cftc_contract_market_code"
    ] not in re.findall(r"'([^']*)'", m[1]):
        return False
    if (m := _FROM.search(where)) and date < m[1]:
        return False
    return not ((m := _UNTIL.search(where)) and date >= m[1])


class FakeSocrata:
    """An in-memory stand-in for the Public Reporting Environment."""

    def __init__(self) -> None:
        """Set up the fake."""
        self.rows: dict[str, Any] = {k: _load(v) for k, v in _ROW_FILES.items()}
        self.rows["yw9f-hn96"] = []
        self.markets: list[dict[str, Any]] = _load("markets_disaggregated.json")
        self.calls: list[tuple[str, dict[str, str]]] = []

    def wheres(self) -> list[str]:
        """The ``$where`` clauses of the data requests so far."""
        return [p["$where"] for path, p in self.calls if "$where" in p]

    def data_calls(self) -> list[dict[str, str]]:
        """The parameters of the row (not grouped) requests so far."""
        return [
            p
            for path, p in self.calls
            if path.startswith("resource/") and "$group" not in p
        ]

    def request(self, path: str, params: Any = ()) -> Any:
        """Answer one request like the portal would."""
        query = dict(params)
        self.calls.append((path, query))
        if path.startswith("api/views/"):
            dataset_id = path.removeprefix("api/views/").removesuffix(".json")
            return _META_BY_FAMILY[DATASETS[core._resolve(dataset_id).key].report]
        dataset_id = path.removeprefix("resource/").removesuffix(".json")
        rows = self.markets if "$group" in query else self.rows[dataset_id]
        if not isinstance(rows, list):
            return rows
        if "$where" in query and "$group" not in query:
            rows = [r for r in rows if _matches(r, query["$where"])]
        offset, limit = int(query["$offset"]), int(query["$limit"])
        return copy.deepcopy(rows[offset : offset + limit])


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("pycftc")
    for handler in list(logger.handlers):
        if getattr(handler, core._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture(autouse=True)
def _no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a token in the developer's environment out of the tests."""
    for name in TOKEN_ENVS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fake() -> FakeSocrata:
    """The fake Socrata service behind the ``client`` fixture."""
    return FakeSocrata()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeSocrata) -> CotClient:
    """A cache-free client answered by the fake service."""
    monkeypatch.setattr(
        CotClient, "_request", lambda self, path, params=(): fake.request(path, params)
    )
    return CotClient(cache_dir=None, requests_per_second=None)


# --------------------------------------------------------------------------- #
# Registry and resolution
# --------------------------------------------------------------------------- #
def test_datasets_list_the_seven_tables() -> None:
    """Datasets list the seven tables."""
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
    """Resolve family names, keys and ids."""
    assert core._resolve(report, combined=combined).key == key


def test_resolve_rejects_unknown() -> None:
    """Resolve rejects unknown names."""
    with pytest.raises(ValueError, match="Unknown report 'cot'"):
        core._resolve("cot")
    with pytest.raises(ValueError, match="Unknown report"):
        core._resolve("abcd-1234")
    assert core._dataset_id("tff") == "gpe5-46if"
    assert core._dataset_id("ABCD-1234") == "abcd-1234"
    with pytest.raises(ValueError, match="Unknown dataset 'x'"):
        core._dataset_id("x")


# --------------------------------------------------------------------------- #
# Field names
# --------------------------------------------------------------------------- #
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
    """Parse field names, including the CFTC's misspellings and traps."""
    assert parse_field(name) == (Field(*expected) if expected else None)


@pytest.mark.parametrize("family", REPORTS)
def test_parse_field_agrees_with_the_cftc_titles(family: str) -> None:
    """
    Every numeric column parses, and its field name means what its title says.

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
    """Each family has its own trader categories."""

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


# --------------------------------------------------------------------------- #
# Query building
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("start", "end", "lower", "upper"),
    [
        ("2024", "2024", "2024-01-01", "2025-01-01"),
        ("2024-Q2", "2024-06", "2024-04-01", "2024-07-01"),
        ("2024-01-02", "2024-01-02", "2024-01-02", "2024-01-03"),
        (None, "2024-01-05T12:00", None, "2024-01-05 12:00"),
        (pd.Timestamp("2024-03-01").date(), None, "2024-03-01", None),
    ],
)
def test_bounds_cover_whole_periods(
    start: Any, end: Any, lower: str | None, upper: str | None
) -> None:
    """Bounds cover whole periods."""
    lo, hi = core._bounds(start, end)
    assert lo == (pd.Timestamp(lower) if lower else None)
    assert hi == (pd.Timestamp(upper) if upper else None)


def test_bounds_reject_reversed_and_bad_dates() -> None:
    """Bounds reject reversed and bad dates."""
    with pytest.raises(ValueError, match="after end"):
        core._bounds("2024-02", "2024-01")
    with pytest.raises(ValueError, match="Cannot parse"):
        core._bounds("someday", None)


def test_build_where() -> None:
    """Build where combines codes, dates, text filters and raw SoQL."""
    clause = core._build_where(
        ["067651", "06765T"],
        "2024",
        "2024",
        {"commodity_name": "crude oil", "commodity_group_name": None, "x": []},
        "open_interest_all > 0",
    )
    assert clause == (
        "cftc_contract_market_code IN ('067651', '06765T') "
        "AND report_date_as_yyyy_mm_dd >= '2024-01-01T00:00:00' "
        "AND report_date_as_yyyy_mm_dd < '2025-01-01T00:00:00' "
        "AND upper(commodity_name) IN ('CRUDE OIL') AND (open_interest_all > 0)"
    )
    assert core._build_where(None, None, None, {}, None) is None
    assert (
        core._in_clause("market_and_exchange_names", ["O'Brien"], ignore_case=True)
        == "upper(market_and_exchange_names) IN ('O''BRIEN')"
    )


def test_as_list_and_codes() -> None:
    """As list and codes."""
    assert core._as_list("CRUDE OIL, LIGHT SWEET") == ["CRUDE OIL, LIGHT SWEET"]
    assert core._as_list((" a ", "", "b")) == ["a", "b"]
    assert core._as_list(" ") == []
    assert core._as_list(67651) == ["67651"]
    assert core._codes(["06765t", "067651"]) == ["06765T", "067651"]


# --------------------------------------------------------------------------- #
# Wide frames
# --------------------------------------------------------------------------- #
def test_get_data_wide_frame(client: CotClient, fake: FakeSocrata) -> None:
    """The wide frame keeps the CFTC's columns, typed and sorted."""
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
    """The supplemental report's mixed-case keys become the metadata's names."""
    frame = client.supplemental(commodity="corn")
    assert "ncomm_postions_long_all_nocit" in frame.columns
    assert not [c for c in frame.columns if c != c.lower()]
    corn = frame.set_index(CODE_COLUMN).loc["002602"]
    assert corn["ncomm_postions_long_all_nocit"] > 0
    assert corn["cit_positions_long_all"] > 0


def test_get_data_fills_missing_cells(client: CotClient, fake: FakeSocrata) -> None:
    """A column empty in every row still appears (Socrata drops empty keys)."""
    for row in fake.rows["gpe5-46if"]:
        row.pop("traders_dealer_long_all", None)
    frame = client.tff()
    assert frame["traders_dealer_long_all"].isna().all()
    assert frame["traders_dealer_long_all"].dtype == "float64"


def test_get_data_pages_and_caps(
    client: CotClient, fake: FakeSocrata, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Get data pages and caps."""
    monkeypatch.setattr(core, "_PAGE_SIZE", 3)
    assert len(client.legacy()) == 4
    assert [q["$offset"] for q in fake.data_calls()] == ["0", "3"]
    fake.calls.clear()
    assert len(client.get_data("legacy", max_rows=2)) == 2
    assert [q["$limit"] for q in fake.data_calls()] == ["2"]


def test_get_data_empty(client: CotClient) -> None:
    """An empty answer is an empty frame with the report's columns."""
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
    """``markets=[]`` raises instead of fetching the whole table."""
    with pytest.raises(ValueError, match="markets was given but holds no"):
        client.legacy([])
    with pytest.raises(ValueError, match="markets was given"):
        client.disaggregated(["", " "], search="crude")
    assert fake.calls == []


def test_get_data_rejects_bad_payload(client: CotClient, fake: FakeSocrata) -> None:
    """Get data rejects bad payload."""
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
    """Each report helper reads its table, futures only or combined."""
    getattr(client, method)(start="2026-10-27", **kwargs)
    assert next(p for p, _ in fake.calls) == f"resource/{dataset_id}.json"


def test_helpers_pass_filters(client: CotClient, fake: FakeSocrata) -> None:
    """Helpers pass filters."""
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
    """Markets collapse a code's renames into one row."""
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
    """Markets filters."""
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
    """Markets empty answer."""
    fake.markets = []
    table = client.markets("legacy")
    assert table.empty
    assert "names" in table.columns


def test_search_resolves_codes(client: CotClient, fake: FakeSocrata) -> None:
    """A search finds a market under any of its names, then filters by code."""
    client.disaggregated(search="crude oil, light sweet")
    assert fake.wheres() == ["cftc_contract_market_code IN ('067651')"]
    client.disaggregated(["067651", "002602"], search=["wti", "corn"])
    assert fake.wheres()[-1] == "cftc_contract_market_code IN ('002602', '067651')"
    with pytest.raises(ValueError, match="matches search 'gold'; see markets"):
        client.disaggregated(search="gold")
    with pytest.raises(ValueError, match=r"among \['023651'\]"):
        client.disaggregated("023651", search="wheat")


# --------------------------------------------------------------------------- #
# Tidy and polars
# --------------------------------------------------------------------------- #
def test_tidy_shape(client: CotClient) -> None:
    """The tidy shape decodes every measure column."""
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
    assert not tidy.duplicated(list(core._TIDY_KEYS)).any()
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
    """The legacy spread columns land on the right crop years."""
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


def test_tidy_drops_empty_cells(client: CotClient, fake: FakeSocrata) -> None:
    """Tidy drops empty cells."""
    for row in fake.rows["gpe5-46if"]:
        row.pop("dealer_positions_long_all")
    tidy = client.tff(tidy=True)
    assert not (
        (tidy["category"] == "dealer")
        & (tidy["measure"] == "positions")
        & (tidy["side"] == "long")
    ).any()


def test_polars_output(client: CotClient) -> None:
    """Polars output."""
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
    """Polars missing gives hint."""
    real_import = builtins.__import__

    def no_polars(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_polars)
    with pytest.raises(ImportError, match=r"cftc-cot-api\[polars\]"):
        client.tff(as_polars=True)


# --------------------------------------------------------------------------- #
# Columns and query
# --------------------------------------------------------------------------- #
def test_columns_describe_measures(client: CotClient, fake: FakeSocrata) -> None:
    """Columns describe measures."""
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
    """Query translates SoQL clauses and filters."""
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
    """An ungrouped aggregate gets no ``:id`` order, which Socrata refuses."""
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


def test_typed_query_columns() -> None:
    """Typed query columns."""
    frame = core._typed(
        [{"Last_Date": "2026-10-27T00:00:00.000", "n": "3", "cftc_market_code": "CBT "}]
    )
    assert frame["last_date"].dtype == "datetime64[ns]"
    assert frame["n"].iloc[0] == "3"
    assert frame["cftc_market_code"].iloc[0] == "CBT"


# --------------------------------------------------------------------------- #
# HTTP layer, cache, token
# --------------------------------------------------------------------------- #
class FakeResponse:
    """A minimal stand-in for :class:`requests.Response`."""

    def __init__(self, status: int, body: Any = None, text: str = "") -> None:
        """Set up the fake."""
        self.status_code = status
        self._body = body
        self.text = text if body is None else json.dumps(body)
        self.reason = "Reason"
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        """Return the decoded body, or fail like a non-JSON answer."""
        if self._body is None:
            msg = "not JSON"
            raise ValueError(msg)
        return self._body


class FakeSession:
    """Answers GETs from a queue of responses and records the calls."""

    def __init__(self, *responses: FakeResponse) -> None:
        """Set up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """Return the next queued response."""
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def _session_client(
    session: FakeSession, tmp_path: Path | None = None, **kwargs: Any
) -> CotClient:
    """Build a client on a fake session, throttled at the portal's limit."""
    return CotClient(
        cache_dir=tmp_path,
        requests_per_second=None,
        session=cast("requests.Session", session),
        **kwargs,
    )


def test_request_caches_answers(tmp_path: Path) -> None:
    """Request caches answers."""
    session = FakeSession(FakeResponse(200, [{"a": "1"}]))
    cot = _session_client(session, tmp_path)
    params = [("$limit", "5")]
    assert cot._request("resource/72hh-3qpy.json", params) == [{"a": "1"}]
    call = session.calls[0]
    assert call["url"] == "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
    assert call["params"] == params
    assert call["headers"] == {}
    # A second client reads the cache; the session is never called again.
    again = _session_client(session, tmp_path)
    assert again._request("resource/72hh-3qpy.json", params) == [{"a": "1"}]
    assert len(session.calls) == 1
    assert len(list(tmp_path.iterdir())) == 1


def test_default_session_and_cache_dir(fake_home: Path) -> None:
    """Default session and cache dir."""
    cot = CotClient()
    assert cot.cache_dir == fake_home / ".cache" / "pycftc"
    assert "cftc-cot-api" in str(cot.session.headers["User-Agent"])
    assert repr(cot).endswith("app_token=unset)")


@pytest.mark.parametrize("env", TOKEN_ENVS)
def test_app_token_header_and_redaction(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    env: str,
) -> None:
    """The token goes in the header, never in a log line or cache file name."""
    token = "secret-token-123456"  # ruff: ignore[hardcoded-password-string] - a fake token
    monkeypatch.setenv(env, token)
    session = FakeSession(FakeResponse(200, []))
    cot = _session_client(session, tmp_path)
    assert token not in repr(cot)
    assert repr(cot).endswith("app_token=set)")
    with caplog.at_level(logging.DEBUG, logger="pycftc"):
        cot._request("resource/72hh-3qpy.json", [("$limit", "1")])
        logging.getLogger("pycftc").warning("leak %s", token)
    assert session.calls[0]["headers"] == {"X-App-Token": token}
    assert token not in caplog.text
    assert "leak ***" in caplog.text
    assert all(token not in p.name for p in tmp_path.iterdir())
    # An explicit empty token overrides the environment.
    plain = _session_client(FakeSession(), app_token="")
    assert plain._app_token is None


def test_cftc_token_wins_over_soda(monkeypatch: pytest.MonkeyPatch) -> None:
    """CFTC_APP_TOKEN wins over SODA_APP_TOKEN."""
    token = "cftc-token-abcdef"  # ruff: ignore[hardcoded-password-string] - a fake token
    monkeypatch.setenv("CFTC_APP_TOKEN", token)
    monkeypatch.setenv("SODA_APP_TOKEN", "soda-token-abcdef")
    assert _session_client(FakeSession())._app_token == token


def test_http_errors_are_short() -> None:
    """Http errors are short."""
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


def test_retries_on_server_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retries on server errors."""
    monkeypatch.setattr("wrapkit.http.time.sleep", lambda _s: None)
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
    """The limit is robots.txt's one second, and the default rate is the limit."""
    assert RATE_LIMIT.interval == pytest.approx(1.0)
    assert "Crawl-delay: 1" in RATE_LIMIT.source
    assert CotClient(cache_dir=None)._throttle.interval == pytest.approx(1.0)


def test_rate_cannot_exceed_or_disable_the_limit() -> None:
    """A faster rate raises; None and 0 mean the limit; slower is allowed."""
    with pytest.raises(RateLimitError, match="Crawl-delay"):
        CotClient(cache_dir=None, requests_per_second=2.0)
    assert CotClient(
        cache_dir=None, requests_per_second=None
    )._throttle.interval == pytest.approx(1.0)
    assert CotClient(
        cache_dir=None, requests_per_second=0
    )._throttle.interval == pytest.approx(1.0)
    assert CotClient(
        cache_dir=None, requests_per_second=0.5
    )._throttle.interval == pytest.approx(2.0)


def test_every_page_and_retry_waits(
    monkeypatch: pytest.MonkeyPatch, throttle_sleeps: list[float]
) -> None:
    """Pages and retries each wait on one throttle shared by all clients."""
    monkeypatch.setattr(core, "_PAGE_SIZE", 2)
    monkeypatch.setattr("wrapkit.http._jitter", lambda: 1.0)
    session = FakeSession(
        FakeResponse(200, [{"a": "1"}, {"a": "2"}]),
        FakeResponse(503, {"message": "busy"}),
        FakeResponse(200, [{"a": "3"}]),
    )
    waits: list[None] = []
    cot = _session_client(session)
    real_wait = cot._throttle.wait

    def counted() -> None:
        """Count the wait, then wait."""
        waits.append(None)
        real_wait()

    monkeypatch.setattr(cot._throttle, "wait", counted)
    assert len(cot._rows("x-y", [("$order", ":id")])) == 3
    assert len(session.calls) == 3
    assert len(waits) == 3
    # The first request goes at once; the others wait for the limit (the
    # clock barely moves, so close to a full second each), besides the
    # one-second back-off after the 503.
    assert len([s for s in throttle_sleeps if s > 0.9]) >= 3
    # A second client shares the budget: its first request waits too.
    other = _session_client(FakeSession(FakeResponse(200, [])))
    throttle_sleeps.clear()
    other._request("resource/x.json")
    assert throttle_sleeps
    assert throttle_sleeps[0] > 0.9


def test_cache_hits_do_not_wait(tmp_path: Path, throttle_sleeps: list[float]) -> None:
    """A cached answer is served without waiting on the throttle."""
    session = FakeSession(FakeResponse(200, [1]))
    cot = _session_client(session, tmp_path)
    cot._request("resource/x.json")
    cot._request("resource/x.json")
    assert len(session.calls) == 1
    assert throttle_sleeps == []


# --------------------------------------------------------------------------- #
# Writers and incremental updates
# --------------------------------------------------------------------------- #
def test_writers(client: CotClient, tmp_path: Path) -> None:
    """Writers."""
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
    """New observations."""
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
    """Create, re-run, then upsert a new week and a revision."""
    path = tmp_path / "wti.csv"
    rows = fake.rows["72hh-3qpy"]
    latest = [
        r for r in rows if r["report_date_as_yyyy_mm_dd"].startswith("2026-10-27")
    ]
    fake.rows["72hh-3qpy"] = [r for r in rows if r not in latest]
    created = client.update_csv(path, "disaggregated", start="2026", tidy=tidy)
    assert len(pd.read_csv(path)) == len(created)
    assert fake.wheres()[-1] == "report_date_as_yyyy_mm_dd >= '2026-01-01T00:00:00'"
    # Nothing new: the file is left alone; the look-back sets the start.
    assert client.update_csv(path, "disaggregated", tidy=tidy).empty
    assert fake.wheres()[-1] == "report_date_as_yyyy_mm_dd >= '2026-09-22T00:00:00'"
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


def test_update_csv_shape_mismatch(client: CotClient, tmp_path: Path) -> None:
    """A CSV in the other shape is refused, not overwritten."""
    path = tmp_path / "x.csv"
    client.update_csv(path, "legacy")
    with pytest.raises(ValueError, match="no 'date' column; is it a tidy extract"):
        client.update_csv(path, "legacy", tidy=True)


def test_update_csv_empty_files(client: CotClient, tmp_path: Path) -> None:
    """An empty file, or one without dates, is written from scratch."""
    path = tmp_path / "x.csv"
    path.write_text("")
    assert len(client.update_csv(path, "tff")) == 2
    path.write_text(f"{DATE_COLUMN},{CODE_COLUMN}\n")
    assert core._last_date(path, DATE_COLUMN) is None


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: CotClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(core, "CotClient", lambda: client)
    return core._Cli


def test_cli_browsing(cli: Any) -> None:
    """Cli browsing."""
    assert "kh3c-gbw2" in fire.Fire(cli, command=["datasets"])
    listing = fire.Fire(cli, command=["markets", "--search", "brent;corn"])
    assert "06765T" in listing
    assert "002602" in listing
    assert "names" not in listing
    assert "Prod_Merc_Positions_Long_Old" in fire.Fire(
        cli, command=["columns", "disaggregated", "--combined"]
    )


def test_cli_get_data_and_out(cli: Any, tmp_path: Path, fake: FakeSocrata) -> None:
    """Cli get data and out."""
    text = fire.Fire(
        cli,
        command=[
            "get-data",
            "disaggregated",
            "--markets",
            "067651,023651",
            "--start",
            "2026",
        ],
    )
    assert "m_money_positions_long_all" in text
    assert "pct_of_oi" not in text  # only the main columns are printed
    assert fake.wheres()[-1] == (
        "cftc_contract_market_code IN ('067651', '023651') "
        "AND report_date_as_yyyy_mm_dd >= '2026-01-01T00:00:00'"
    )
    status = fire.Fire(cli, command=["get-data", "legacy", "--tidy", "--out", "l.csv"])
    assert status.startswith("Wrote ")
    assert status.endswith(f"-> {Path('outputs') / 'l.csv'}")
    assert (tmp_path / "outputs" / "l.csv").exists()
    fire.Fire(cli, command=["markets", "--out", "m.json"])
    assert "names" in json.loads((tmp_path / "outputs" / "m.json").read_text())[0]


@pytest.mark.parametrize(
    ("command", "dataset_id", "where"),
    [
        (["legacy", "--markets", "002602", "--combined"], "jun7-fc8e",
         "cftc_contract_market_code IN ('002602')"),
        (["disaggregated", "--search", "crude oil, light", "--end", "2026"], "72hh-3qpy",
         "cftc_contract_market_code IN ('067651') AND report_date_as_yyyy_mm_dd < '2027-01-01T00:00:00'"),
        (["disaggregated", "--group", "natural resources", "--tidy"], "72hh-3qpy",
         "upper(commodity_group_name) IN ('NATURAL RESOURCES')"),
        (["tff", "--markets", "13874a"], "gpe5-46if", "cftc_contract_market_code IN ('13874A')"),
        (["supplemental", "--commodity", "corn;wheat"], "4zgm-a668",
         "upper(commodity_name) IN ('CORN', 'WHEAT')"),
    ],
)  # fmt: skip
def test_cli_report_commands(
    cli: Any, fake: FakeSocrata, command: list[str], dataset_id: str, where: str
) -> None:
    """Cli report commands."""
    fire.Fire(cli, command=[*command, "--out", "x.csv"])
    assert fake.wheres() == [where]
    assert f"resource/{dataset_id}.json" in [p for p, _ in fake.calls]


def test_cli_query(cli: Any, fake: FakeSocrata) -> None:
    """Cli query."""
    text = fire.Fire(
        cli,
        command=[
            "query",
            "6dca-aqww",
            "--where",
            "commodity_name='CORN'",
            "--max-rows",
            "1",
        ],
    )
    assert "CORN" in text
    assert fake.calls[-1][1]["$where"] == "commodity_name='CORN'"


def test_cli_update_csv(cli: Any, tmp_path: Path, fake: FakeSocrata) -> None:
    """Cli update csv."""
    command = [
        "update-csv",
        "wti.csv",
        "disaggregated",
        "--markets",
        "067651",
        "--start",
        "2026",
    ]
    status = fire.Fire(cli, command=command)
    assert status == f"Wrote 2 new/revised rows -> {Path('outputs') / 'wti.csv'}"
    assert fake.wheres()[-1].endswith(
        "report_date_as_yyyy_mm_dd >= '2026-01-01T00:00:00'"
    )
    status = fire.Fire(cli, command=command)
    assert status.startswith("Wrote 0 new/revised rows")
    # On later runs the look-back applies, not --start.
    assert fake.wheres()[-1].endswith(
        "report_date_as_yyyy_mm_dd >= '2026-09-29T00:00:00'"
    )


@pytest.mark.parametrize("tidy", [False, True])
def test_cli_update_csv_start_applies_to_header_only_file(
    cli: Any, tmp_path: Path, fake: FakeSocrata, *, tidy: bool
) -> None:
    """A CSV holding only a header is a first run, so ``--start`` applies."""
    out = tmp_path / "outputs"
    out.mkdir()
    column = "date" if tidy else DATE_COLUMN
    (out / "wti.csv").write_text(f"{column},{CODE_COLUMN}\n", encoding="utf-8")
    command = ["update-csv", "wti.csv", "disaggregated", "--markets", "067651"]
    if tidy:
        command.append("--tidy")
    fire.Fire(cli, command=[*command, "--start", "2026-10-27"])
    assert fake.wheres()[-1].endswith(
        "report_date_as_yyyy_mm_dd >= '2026-10-27T00:00:00'"
    )


def test_split() -> None:
    """Split."""
    assert core._split(None) is None
    assert core._split("a; b;;") == ["a", "b"]
    assert core._split("067651,023651;06765T", ",;") == ["067651", "023651", "06765T"]


def test_main_turns_errors_into_exit_code(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Main turns errors into exit code."""
    monkeypatch.setattr(sys, "argv", ["cftc-cot-api", "get-data", "nope"])
    with pytest.raises(SystemExit) as excinfo:
        core.main()
    assert excinfo.value.code == 1
    assert "Error: Unknown report 'nope'" in capsys.readouterr().err


def test_main_runs_and_logs_to_file(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Main runs and logs to file."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "tff", "--start", "2026", "--log-file", "run.log", "--log-level", "info"],
    )
    core.main()
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert "tff: fetched 2 rows" in log


def test_main_columns() -> None:
    """Main columns."""
    frame = pd.DataFrame(
        columns=[
            DATE_COLUMN,
            CODE_COLUMN,
            NAME_COLUMN,
            "open_interest_all",
            "pct_of_oi_comm_long_all",
            "comm_positions_long_old",
        ]
    )
    assert core._main_columns(frame) == [
        DATE_COLUMN,
        CODE_COLUMN,
        NAME_COLUMN,
        "open_interest_all",
    ]


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """The version in pyproject.toml and CITATION.cff agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live)
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_wti_and_corn(tmp_path: Path) -> None:
    """Live WTI and corn positioning across the 2022 WTI rename."""
    cot = CotClient(cache_dir=tmp_path)
    wti = cot.disaggregated(search="WTI-PHYSICAL", start="2022-01", end="2022-03")
    assert set(wti[CODE_COLUMN]) == {"067651"}
    assert wti[NAME_COLUMN].nunique() == 2  # renamed in February 2022
    assert len(wti) == 13
    corn = cot.legacy("002602", start="2024-01", end="2024-01", tidy=True)
    assert set(corn["crop"]) == {"all", "old", "other"}
    assert corn["value"].notna().all()
