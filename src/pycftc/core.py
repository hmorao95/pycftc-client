"""
Client and helpers for the CFTC Commitments of Traders reports (Socrata API).

Every Friday the U.S. Commodity Futures Trading Commission (CFTC) publishes the
Commitments of Traders (COT): the open interest of each futures market as of
the Tuesday before, broken down by trader category. Its Public Reporting
Environment, ``https://publicreporting.cftc.gov``, serves the reports through
the Socrata (SODA) API: each report is a table with a four-by-four id
(``72hh-3qpy``) that answers SoQL queries at ``/resource/<id>.json``, returning
at most ``$limit`` rows per page, every value as text and without the keys of
empty cells. No key is needed; an optional Socrata app token raises the
anonymous rate limit.

This module hides that behind a small, typed client. :class:`CotClient`:

  * names the seven reports with short keys (:data:`DATASETS`): legacy,
    disaggregated and Traders in Financial Futures (TFF), each futures-only or
    futures-and-options combined, and the supplemental commodity index (CIT)
    report,
  * lists the markets of a report (:meth:`~CotClient.markets`) with every name
    a market code has had, so a search finds a market's whole history,
  * fetches a report into a typed wide DataFrame, one row per market and week
    as the CFTC publishes it (:meth:`~CotClient.get_data`, with one helper per
    report), filtered by market code, name, commodity, group and dates and
    paged for you,
  * reshapes it to the tidy long shape shared with the other wrappers
    (``tidy=True``): one row per market, week, measure, trader category, side
    and crop year, decoded from the CFTC's irregular field names
    (:func:`parse_field`),
  * runs any SoQL query (:meth:`~CotClient.query`), writes CSV/Excel/Parquet/
    JSON and keeps a CSV current with incremental upserts
    (:meth:`~CotClient.update_csv`),
  * caches raw JSON answers on disk so repeat calls are cheap.

The module also defines a small :class:`_Cli` facade that `python-fire
<https://github.com/google/python-fire>`_ turns into a command-line interface.

Data source (no API key needed):
    https://publicreporting.cftc.gov/

Example:
    >>> from pycftc import CotClient
    >>> cot = CotClient()
    >>> cot.markets(search="crude")
    >>> cot.disaggregated(["067651", "023651"], start="2020", tidy=True)
    >>> cot.legacy(search="corn - chicago", start="2024", combined=True)

Command line:
    cftc-cot-api markets --search wheat
    cftc-cot-api disaggregated --markets 067651 --start 2024 --tidy --out wti.csv
    cftc-cot-api update-csv grains.csv disaggregated --group agriculture --tidy
"""

from __future__ import annotations

import functools  # Memoises the field-name parser.
import os  # Reads the optional app token from the environment.
import re  # Parses field names and recognises Socrata dataset ids.
from collections.abc import Iterable  # Tells one filter value from several.
from dataclasses import dataclass  # Builds the immutable value types.
from pathlib import Path  # Cross-platform paths for the cache and outputs.
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, overload

import pandas as pd  # The tabular data type returned throughout.
import requests  # HTTP client for the Socrata API.

# Shared plumbing of the wrappers (logging, cache, retries, frames, CLI).
from wrapkit.cache import DEFAULT_CACHE_DIR, DiskCache, resolve_cache_dir
from wrapkit.cli import as_text, resolve_out, run, set_parse_fns
from wrapkit.frames import as_polars as _to_polars
from wrapkit.frames import period_end, period_start, tidy_frame
from wrapkit.http import RetryPolicy, Throttle, get_with_retries, user_agent
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import RedactFilter, configure_logging, loggable, package_logger

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt
    from collections.abc import Mapping, Sequence

    import polars as pl
    from wrapkit.cache import CacheDir
    from wrapkit.io import FrameFormat

# Only the public surface is exported; helpers and the CLI facade stay private.
__all__ = [
    "BASE_URL",
    "CODE_COLUMN",
    "DATASETS",
    "DATE_COLUMN",
    "DEFAULT_CACHE_DIR",
    "NAME_COLUMN",
    "REPORTS",
    "TOKEN_ENVS",
    "UNITS",
    "CotClient",
    "Dataset",
    "Field",
    "main",
    "parse_field",
]

# Package name, also the cache directory under ``~/.cache``.
_PACKAGE = "pycftc"

# Distribution name, for the polars install hint.
_DIST = "cftc-cot-api"

#: Root of the CFTC Public Reporting Environment.
BASE_URL = "https://publicreporting.cftc.gov"

#: Environment variables read, in order, for an optional Socrata app token.
TOKEN_ENVS = ("CFTC_APP_TOKEN", "SODA_APP_TOKEN")

#: The report date (the Tuesday the positions are as of).
DATE_COLUMN = "report_date_as_yyyy_mm_dd"

#: The CFTC contract market code, stable across a market's renames.
CODE_COLUMN = "cftc_contract_market_code"

#: The market and exchange name as published that week.
NAME_COLUMN = "market_and_exchange_names"

# Browser-like User-Agent naming this project.
_USER_AGENT = user_agent(
    "cftc-cot-api", "0.1", "https://github.com/hmorao95/cftc-cot-api"
)

# Rows per page; Socrata's documented maximum for a single SODA 2 request.
_PAGE_SIZE = 50_000

# A Socrata dataset id: two groups of four lower-case letters or digits.
_DATASET_ID = re.compile(r"^[a-z0-9]{4}-[a-z0-9]{4}$")

# Socrata error messages quote the whole compiled query after "; position:".
_ERROR_TAIL = re.compile(r";\s*position:.*", re.DOTALL)

# The tidy shape: its dimension columns and the key of a tidy row.
_TIDY_DIMS = ("market_code", "market", "measure", "category", "side", "crop")
_TIDY_KEYS = ("date", "market_code", "measure", "category", "side", "crop")
_TIDY_VALUES = ("value", "unit")

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)

# Masks the app token in any log record, should one ever quote it.
_REDACT = RedactFilter()

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pycftc_cli_handler"


# --------------------------------------------------------------------------- #
# Report registry
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Dataset:
    """
    Describe one COT report table on the Public Reporting Environment.

    Attributes:
        key (str): Short name used throughout the package
            (``disaggregated_combined``).
        dataset_id (str): The Socrata four-by-four id (``kh3c-gbw2``).
        report (str): The report family: ``legacy``, ``disaggregated``,
            ``tff`` or ``supplemental``.
        combined (bool): Futures and options combined (``True``) or futures
            only.
        title (str): Human-readable description.
        since (str): First report date in the table.
    """

    key: str
    dataset_id: str
    report: str
    combined: bool
    title: str
    since: str


_DATASET_LIST = (
    Dataset(
        "legacy",
        "6dca-aqww",
        "legacy",
        combined=False,
        title="Legacy report, futures only: commercial and non-commercial traders",
        since="1986-01-15",
    ),
    Dataset(
        "legacy_combined",
        "jun7-fc8e",
        "legacy",
        combined=True,
        title="Legacy report, futures and options combined",
        since="1995-03-21",
    ),
    Dataset(
        "disaggregated",
        "72hh-3qpy",
        "disaggregated",
        combined=False,
        title=(
            "Disaggregated report, futures only: producer/merchant, swap dealers, "
            "managed money, other reportables"
        ),
        since="2006-06-13",
    ),
    Dataset(
        "disaggregated_combined",
        "kh3c-gbw2",
        "disaggregated",
        combined=True,
        title="Disaggregated report, futures and options combined",
        since="2006-06-13",
    ),
    Dataset(
        "tff",
        "gpe5-46if",
        "tff",
        combined=False,
        title=(
            "Traders in Financial Futures, futures only: dealers, asset managers, "
            "leveraged funds, other reportables"
        ),
        since="2006-06-13",
    ),
    Dataset(
        "tff_combined",
        "yw9f-hn96",
        "tff",
        combined=True,
        title="Traders in Financial Futures, futures and options combined",
        since="2006-06-13",
    ),
    Dataset(
        "supplemental",
        "4zgm-a668",
        "supplemental",
        combined=True,
        title=(
            "Supplemental report (CIT), futures and options combined: index "
            "traders in 13 agricultural markets"
        ),
        since="2006-01-03",
    ),
)

#: The COT report tables by short key.
DATASETS: dict[str, Dataset] = {d.key: d for d in _DATASET_LIST}

#: The report families; each has a futures-only and a combined table, except
#: ``supplemental``, which the CFTC publishes combined only.
REPORTS = ("legacy", "disaggregated", "tff", "supplemental")

# The same tables by Socrata id.
_BY_ID: dict[str, Dataset] = {d.dataset_id: d for d in _DATASET_LIST}


def _resolve(report: str, *, combined: bool = False) -> Dataset:
    """
    Turn a report name, table key or Socrata id into its :class:`Dataset`.

    Args:
        report (str): A family of :data:`REPORTS`, a key of :data:`DATASETS`
            or one of their Socrata ids (case-insensitive).
        combined (bool): For a family name, pick its futures-and-options
            table. Ignored for ``supplemental`` (combined only), a table key
            or an id.

    Returns:
        Dataset: The table.

    Raises:
        ValueError: If ``report`` names none of the tables.
    """
    name = str(report).strip().lower()
    if combined and f"{name}_combined" in DATASETS:
        name = f"{name}_combined"
    if name in DATASETS:
        return DATASETS[name]
    if name in _BY_ID:
        return _BY_ID[name]
    msg = (
        f"Unknown report {report!r}: use one of {', '.join(DATASETS)} "
        "or one of their Socrata ids (such as '72hh-3qpy')."
    )
    raise ValueError(msg)


def _dataset_id(dataset: str) -> str:
    """
    Turn a table key or any Socrata id on the portal into the id.

    Args:
        dataset (str): A key of :data:`DATASETS` or a Socrata id.

    Returns:
        str: The Socrata id.

    Raises:
        ValueError: If ``dataset`` is neither.
    """
    name = str(dataset).strip().lower()
    if name in DATASETS:
        return DATASETS[name].dataset_id
    if _DATASET_ID.match(name):
        return name
    msg = (
        f"Unknown dataset {dataset!r}: use one of {', '.join(DATASETS)} "
        "or a Socrata id such as '72hh-3qpy'."
    )
    raise ValueError(msg)


# --------------------------------------------------------------------------- #
# Field names
# --------------------------------------------------------------------------- #
class Field(NamedTuple):
    """
    What one numeric COT column measures, decoded from its field name.

    Attributes:
        measure (str): ``positions`` (contracts held), ``change`` (change in
            positions since the week before), ``pct_of_oi`` (percent of open
            interest), ``traders`` (number of reportable traders),
            ``concentration_gross`` or ``concentration_net`` (percent of open
            interest held by the largest traders).
        category (str): The trader category: ``all`` (open interest, or all
            traders), ``commercial``, ``noncommercial``, ``producer_merchant``,
            ``swap_dealer``, ``managed_money``, ``dealer``, ``asset_manager``,
            ``leveraged_funds``, ``other_reportable``, ``index_traders``,
            ``commercial_ex_index``, ``noncommercial_ex_index``,
            ``total_reportable``, ``nonreportable``; ``top_4`` or ``top_8`` for
            concentration.
        side (str): ``long``, ``short``, ``spread`` or ``all``.
        crop (str): ``all``, ``old`` or ``other`` crop year.
    """

    measure: str
    category: str
    side: str
    crop: str


#: Unit of each measure of :class:`Field`.
UNITS: dict[str, str] = {
    "positions": "contracts",
    "change": "contracts",
    "pct_of_oi": "percent",
    "traders": "traders",
    "concentration_gross": "percent",
    "concentration_net": "percent",
}

# Trader-category abbreviations in the field names.
_CATEGORIES = {
    "noncomm": "noncommercial",
    "comm": "commercial",
    "tot_rept": "total_reportable",
    "nonrept": "nonreportable",
    "prod_merc": "producer_merchant",
    "swap": "swap_dealer",
    "m_money": "managed_money",
    "other_rept": "other_reportable",
    "dealer": "dealer",
    "asset_mgr": "asset_manager",
    "lev_money": "leveraged_funds",
    "cit": "index_traders",
}

# In the supplemental report the commercial and non-commercial columns
# (suffix ``_nocit``) leave the index traders out; totals include them.
_EX_INDEX = {
    "noncommercial": "noncommercial_ex_index",
    "commercial": "commercial_ex_index",
}

# Crop-year suffixes. A name without one is the "all" column; a repeated name
# got ``_1`` (old crop) or ``_2`` (other crop) when the portal built the table.
_CROPS = {"all": "all", "old": "old", "other": "other", "1": "old", "2": "other"}

# Two legacy names where that rule fails: the "all" spread column is spelt
# ``noncomm_postions_spread_all``, so the bare name is the old crop.
_CROP_OVERRIDES = {
    "noncomm_positions_spread": "old",
    "noncomm_positions_spread_1": "other",
}

# Measure prefixes.
_MEASURES = {
    None: "positions",
    "change_in": "change",
    "change": "change",
    "pct_of_oi": "pct_of_oi",
    "pct_oi": "pct_of_oi",
    "traders": "traders",
    "open_interest": "positions",
    "change_in_open_interest": "change",
    "change_open_interest": "change",
    "pct_of_open_interest": "pct_of_oi",
    "pct_open_interest": "pct_of_oi",
    "traders_tot": "traders",
}

_CATEGORY_PATTERN = "|".join(sorted(_CATEGORIES, key=len, reverse=True))

# <measure>_<category>[_positions]_<side>, such as m_money_positions_long or
# change_in_swap_short.
_BY_CATEGORY = re.compile(
    rf"^(?:(?P<measure>change_in|change|pct_of_oi|pct_oi|traders)_)?"
    rf"(?P<category>{_CATEGORY_PATTERN})(?:_positions)?_(?P<side>long|short|spread)$"
)

# Whole-market columns: open interest, its change and share, all traders.
_WHOLE_MARKET = re.compile(
    r"^(?P<measure>open_interest|change_in_open_interest|change_open_interest"
    r"|pct_of_open_interest|pct_open_interest|traders_tot)$"
)

# Concentration ratios: conc_gross_le_4_tdr_long and friends.
_CONCENTRATION = re.compile(
    r"^conc_(?P<kind>gross|net)_le_(?P<n>4|8)_tdr_(?P<side>long|short)$"
)


def _normalise(name: str) -> str:
    """
    Undo the spelling slips in the CFTC's field names.

    Args:
        name (str): A lower-case field name without its crop suffix.

    Returns:
        str: The name with ``postions``, ``spead``, ``swap__`` and the
        supplemental report's ``ncomm`` spelt consistently.
    """
    name = name.replace("__", "_").replace("postions", "positions")
    name = name.replace("spead", "spread")
    return f"no{name}" if name.startswith("ncomm_") else name


def _split_crop(name: str) -> tuple[str, str]:
    """
    Split the crop-year suffix off a field name.

    Args:
        name (str): A lower-case field name, ``_nocit`` already removed.

    Returns:
        tuple[str, str]: The name without the suffix, and the crop year.
    """
    if name in _CROP_OVERRIDES:
        return "noncomm_positions_spread", _CROP_OVERRIDES[name]
    stem, _, last = name.rpartition("_")
    if stem and last in _CROPS:
        return stem, _CROPS[last]
    return name, "all"


@functools.cache
def parse_field(name: str) -> Field | None:
    """
    Decode a numeric COT column name into what it measures.

    The CFTC's field names are irregular: ``swap__positions_short_all``,
    ``noncomm_postions_spread_all``, ``change_in_noncomm_spead_all``, crop
    years as ``_old``/``_other`` or as ``_1``/``_2``, and mixed-case names in
    the supplemental report. This maps every numeric column of the four report
    families onto one vocabulary (checked against the portal's own column
    titles).

    Args:
        name (str): A field name, in any case.

    Returns:
        Field | None: The measure, trader category, side and crop year, or
        ``None`` for a column that holds no measure (codes, names, dates).

    Example:
        >>> parse_field("m_money_positions_long_all")
        Field(measure='positions', category='managed_money', side='long', crop='all')
        >>> parse_field("prod_merc_positions_short_1").crop
        'old'
    """
    lower = name.strip().lower()
    ex_index = lower.endswith("_nocit")
    stem, crop = _split_crop(lower.removesuffix("_nocit"))
    stem = _normalise(stem)
    if match := _WHOLE_MARKET.match(stem):
        return Field(_MEASURES[match["measure"]], "all", "all", crop)
    if match := _CONCENTRATION.match(stem):
        return Field(
            f"concentration_{match['kind']}", f"top_{match['n']}", match["side"], crop
        )
    if match := _BY_CATEGORY.match(stem):
        category = _CATEGORIES[match["category"]]
        if ex_index:
            category = _EX_INDEX.get(category, category)
        return Field(_MEASURES[match["measure"]], category, match["side"], crop)
    return None


# --------------------------------------------------------------------------- #
# Query building
# --------------------------------------------------------------------------- #
def _as_list(values: object) -> list[str]:
    """
    Normalise a filter value to a list of trimmed strings.

    A single string is one value (never split: market names such as
    ``"CRUDE OIL, LIGHT SWEET"`` contain commas).

    Args:
        values (object): A string, a scalar or an iterable of them.

    Returns:
        list[str]: The non-empty values as strings.
    """
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        return [str(values).strip()] if str(values).strip() else []
    return [str(v).strip() for v in values if str(v).strip()]


def _quote(value: str) -> str:
    """
    Quote a SoQL string literal.

    Args:
        value (str): The raw value.

    Returns:
        str: The value in single quotes, inner quotes doubled.
    """
    return "'" + value.replace("'", "''") + "'"


def _bounds(
    start: str | dt.date | None, end: str | dt.date | None
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """
    Turn inclusive period bounds into a half-open timestamp range.

    A bound is a period: ``2024``, ``2024-Q2``, ``2024-06`` or a day. ``start``
    is the period's first instant; ``end`` covers its whole period, so the
    exclusive upper bound is the next period's start (the next day for a day).

    Args:
        start (str | dt.date | None): Inclusive lower bound.
        end (str | dt.date | None): Inclusive upper bound.

    Returns:
        tuple[pd.Timestamp | None, pd.Timestamp | None]: ``(lower, upper)``,
        ``upper`` exclusive.

    Raises:
        ValueError: If a bound cannot be parsed or ``start`` is after ``end``.
    """
    lower = period_start(str(start)) if start is not None else None
    upper = None
    if end is not None:
        text = str(end)
        upper = period_end(text)
        # A day (not a year/quarter/month label) parses to itself: include it.
        if upper == period_start(text) and upper == upper.normalize():
            upper += pd.Timedelta(days=1)
    if lower is not None and upper is not None and lower >= upper:
        msg = f"start ({start}) is after end ({end})."
        raise ValueError(msg)
    return lower, upper


def _in_clause(column: str, values: Sequence[str], *, ignore_case: bool) -> str:
    """
    Build a SoQL ``IN`` condition.

    Args:
        column (str): The column.
        values (Sequence[str]): The accepted values.
        ignore_case (bool): Compare upper-cased text.

    Returns:
        str: The condition, such as ``upper(commodity_name) IN ('CORN')``.
    """
    if ignore_case:
        rendered = ", ".join(_quote(v.upper()) for v in values)
        return f"upper({column}) IN ({rendered})"
    return f"{column} IN ({', '.join(_quote(v) for v in values)})"


def _build_where(
    codes: Sequence[str] | None,
    start: str | dt.date | None,
    end: str | dt.date | None,
    text_filters: Mapping[str, object],
    where: str | None,
) -> str | None:
    """
    Combine market codes, date bounds, text filters and raw SoQL into ``$where``.

    Args:
        codes (Sequence[str] | None): Market codes, or ``None`` for all.
        start (str | dt.date | None): Inclusive first report date.
        end (str | dt.date | None): Inclusive last report date.
        text_filters (Mapping[str, object]): Column to value(s), matched
            ignoring case; ``None`` values are skipped.
        where (str | None): Extra raw SoQL condition.

    Returns:
        str | None: The clause, or ``None`` when there is nothing to filter.
    """
    parts: list[str] = []
    if codes:
        parts.append(_in_clause(CODE_COLUMN, codes, ignore_case=False))
    lower, upper = _bounds(start, end)
    if lower is not None:
        parts.append(f"{DATE_COLUMN} >= '{lower.isoformat()}'")
    if upper is not None:
        parts.append(f"{DATE_COLUMN} < '{upper.isoformat()}'")
    for column, values in text_filters.items():
        if values is not None and (items := _as_list(values)):
            parts.append(_in_clause(column, items, ignore_case=True))
    if where:
        parts.append(f"({where})")
    return " AND ".join(parts) or None


def _codes(values: object) -> list[str]:
    """
    Normalise market codes (``"067651"``, ``"06765t"``) to upper case.

    Args:
        values (object): One code or several.

    Returns:
        list[str]: The codes.
    """
    return [v.upper() for v in _as_list(values)]


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _is_date(column: str) -> bool:
    """
    Tell whether a column holds dates.

    Args:
        column (str): A lower-case column name.

    Returns:
        bool: True for the report date and ``*_date`` aliases.
    """
    return column == DATE_COLUMN or column.endswith("_date")


def _strip(value: object) -> object:
    """
    Trim the padding the CFTC leaves on codes (``"067 "``, ``"CBT "``).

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
    Build a typed DataFrame from Socrata rows.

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


def _to_tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """
    Melt a wide COT frame to the tidy long shape.

    One row per report date, market and measure column: ``date``,
    ``market_code``, ``market``, ``measure``, ``category``, ``side``,
    ``crop``, ``value`` (float64) and ``unit``. Empty cells are dropped. Rows
    are sorted by market code, measure, category, side, crop, then date, so
    a market's series stays together across its renames.

    Args:
        frame (pd.DataFrame): The typed wide rows of one report.

    Returns:
        pd.DataFrame: The tidy frame.
    """
    fields = {c: f for c in frame.columns if (f := parse_field(c)) is not None}
    ids = [DATE_COLUMN, CODE_COLUMN, NAME_COLUMN]
    long = (
        frame[[*ids, *fields]]
        .melt(id_vars=ids, var_name="field")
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
    long["unit"] = long["measure"].map(UNITS)
    tidy = tidy_frame(long, _TIDY_DIMS)
    return tidy.sort_values([*_TIDY_KEYS[1:], "date"], kind="stable").reset_index(
        drop=True
    )


def _main_columns(frame: pd.DataFrame) -> list[str]:
    """
    Pick the columns the CLI prints for a wide frame.

    Args:
        frame (pd.DataFrame): A wide COT frame.

    Returns:
        list[str]: Date, code, name and the all-crop positions columns.
    """
    ids = [c for c in (DATE_COLUMN, CODE_COLUMN, NAME_COLUMN) if c in frame.columns]
    measures = [
        c
        for c in frame.columns
        if (f := parse_field(c)) is not None
        and f.measure == "positions"
        and f.crop == "all"
    ]
    return [*ids, *measures]


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class CotClient:
    """
    Client for the CFTC Commitments of Traders reports.

    One instance lists the reports and their markets, describes a report's
    columns and pulls rows into typed DataFrames, paging for you. Network
    access, retries, the optional app token and on-disk response caching are
    handled internally.

    Args:
        app_token (str | None): Socrata app token. Not needed; it only raises
            the anonymous rate limit. Defaults to the ``CFTC_APP_TOKEN`` (or
            ``SODA_APP_TOKEN``) environment variable. It is sent as a header,
            never logged and never part of a cache file name.
        cache_dir (str | Path | None): Directory for cached JSON answers.
            Defaults to :data:`DEFAULT_CACHE_DIR`, i.e. ``~/.cache/pycftc``
            (resolved when the client is built). ``None`` (or ``""``) disables
            on-disk caching.
        cache_ttl_hours (float): How long a cached answer stays fresh. The
            reports come out on Fridays; 12 hours keeps a Friday-morning answer
            from hiding the afternoon's release for long.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Client-side throttle for network
            requests (cache hits are never throttled); ``None`` disables it.
        max_retries (int): Retries after a 429/5xx answer or a dropped
            connection, with exponential back-off.
        session (requests.Session | None): Optional pre-configured session.
    """

    def __init__(
        self,
        app_token: str | None = None,
        cache_dir: CacheDir = DEFAULT_CACHE_DIR,
        cache_ttl_hours: float = 12.0,
        timeout: float = 60.0,
        requests_per_second: float | None = 2.0,
        max_retries: int = 4,
        session: requests.Session | None = None,
    ) -> None:
        """
        Initialise the client; performs no network access.

        Args:
            app_token (str | None): Socrata app token; the ``CFTC_APP_TOKEN``
                or ``SODA_APP_TOKEN`` environment variable when ``None``.
            cache_dir (str | Path | None): Where to cache answers; omit it (or
                pass :data:`DEFAULT_CACHE_DIR`) for the default, ``None`` to
                disable disk caching.
            cache_ttl_hours (float): Freshness window for cached answers.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Network-request throttle.
            max_retries (int): Retries for 429/5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        if app_token is None:
            app_token = next(
                (os.environ[k] for k in TOKEN_ENVS if os.environ.get(k)), None
            )
        self._app_token = app_token or None
        if self._app_token:
            # Belt and braces: the token travels in a header, but should any
            # log line ever quote it, it is masked.
            _REDACT.register(self._app_token)
            _REDACT.install(_PACKAGE)
        self.cache_dir = resolve_cache_dir(cache_dir, _PACKAGE)
        self._cache = DiskCache(self.cache_dir, cache_ttl_hours * 3600.0, logger=_log)
        self.timeout = timeout
        self._policy = RetryPolicy(max_retries=max_retries)
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = _USER_AGENT
        self.session = session
        self._throttle = Throttle(requests_per_second, _log)
        # Per-process memos of table metadata and market listings.
        self._meta: dict[str, dict[str, Any]] = {}
        self._markets: dict[str, pd.DataFrame] = {}

    def __repr__(self) -> str:
        """
        Describe the client without revealing the app token.

        Returns:
            str: ``CotClient(cache_dir=..., app_token=set|unset)``.
        """
        token = "set" if self._app_token else "unset"
        return f"CotClient(cache_dir={self.cache_dir!r}, app_token={token})"

    # ------------------------------------------------------------------ #
    # HTTP + cache
    # ------------------------------------------------------------------ #
    def _request(self, path: str, params: Sequence[tuple[str, str]] = ()) -> Any:  # ruff: ignore[any-type] - decoded JSON of any shape
        """
        Perform one GET below :data:`BASE_URL` and return the decoded JSON.

        Serves a fresh cached answer when one exists; otherwise calls the
        portal (retrying 429/5xx answers and dropped connections), turns an
        HTTP error into a short message and caches the answer.

        Args:
            path (str): Path below the base URL, e.g. ``"resource/72hh-3qpy.json"``.
            params (Sequence[tuple[str, str]]): Query parameters.

        Returns:
            Any: The decoded JSON.

        Raises:
            RuntimeError: If the portal answers with an HTTP error.
        """
        url = f"{BASE_URL}/{path}"
        hit, payload = self._cache.get(url, params)
        if hit:
            return payload
        _log.debug("GET %s %s", path, loggable(params, ()))
        headers = {"X-App-Token": self._app_token} if self._app_token else {}
        resp = get_with_retries(
            self.session,
            url,
            policy=self._policy,
            throttle=self._throttle,
            logger=_log,
            label=path,
            params=list(params),
            headers=headers,
            timeout=self.timeout,
        )
        if resp.status_code >= 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            msg = f"CFTC API error (HTTP {resp.status_code}) for {path}: {_error_text(resp)}"
            raise RuntimeError(msg)
        payload = resp.json()
        self._cache.put(url, params, payload)
        return payload

    def _rows(
        self,
        dataset_id: str,
        params: Sequence[tuple[str, str]],
        max_rows: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """
        Read every row of a SoQL query, one page of :data:`_PAGE_SIZE` at a time.

        Args:
            dataset_id (str): The Socrata id.
            params (Sequence[tuple[str, str]]): SoQL parameters without
                ``$limit`` and ``$offset``; they should fix an ``$order`` so
                pages do not overlap.
            max_rows (int | None): Stop after this many rows.
            offset (int): Rows to skip first.

        Returns:
            list[dict[str, Any]]: The rows.

        Raises:
            RuntimeError: If a page is not a list of rows.
        """
        rows: list[dict[str, Any]] = []
        while max_rows is None or len(rows) < max_rows:
            limit = (
                _PAGE_SIZE
                if max_rows is None
                else min(_PAGE_SIZE, max_rows - len(rows))
            )
            page = self._request(
                f"resource/{dataset_id}.json",
                [*params, ("$limit", str(limit)), ("$offset", str(offset + len(rows)))],
            )
            if not isinstance(page, list):
                msg = f"Unexpected answer for {dataset_id}: {str(page)[:200]}"
                raise RuntimeError(msg)  # ruff: ignore[type-check-without-type-error] - a bad payload, not a bad argument
            rows.extend(page)
            _log.debug(
                "%s: page of %d rows (%d so far)", dataset_id, len(page), len(rows)
            )
            if len(page) < limit:
                break
        return rows

    # ------------------------------------------------------------------ #
    # Browsing
    # ------------------------------------------------------------------ #
    @staticmethod
    def datasets() -> pd.DataFrame:
        """
        List the COT report tables this package knows.

        Returns:
            pd.DataFrame: Columns ``[key, dataset_id, report, combined, since,
            title]``, one row per table in :data:`DATASETS`.
        """
        return pd.DataFrame(
            [
                {
                    "key": d.key,
                    "dataset_id": d.dataset_id,
                    "report": d.report,
                    "combined": d.combined,
                    "since": d.since,
                    "title": d.title,
                }
                for d in _DATASET_LIST
            ]
        )

    def metadata(self, report: str, *, combined: bool = False) -> dict[str, Any]:
        """
        Return a report table's Socrata metadata (name, description, columns).

        Args:
            report (str): A report family, table key or Socrata id.
            combined (bool): For a family name, the combined table.

        Returns:
            dict[str, Any]: The decoded ``/api/views/<id>.json`` document.
        """
        dataset_id = _resolve(report, combined=combined).dataset_id
        if dataset_id not in self._meta:
            self._meta[dataset_id] = self._request(f"api/views/{dataset_id}.json")
        return self._meta[dataset_id]

    def _column_names(self, spec: Dataset) -> list[str]:
        """
        Return a table's lower-case column names in portal order.

        Args:
            spec (Dataset): The table.

        Returns:
            list[str]: The data columns; system columns are left out.
        """
        names = (
            str(c.get("fieldName", "")).lower()
            for c in self.metadata(spec.key).get("columns") or []
        )
        return [n for n in names if n and not n.startswith(":")]

    def columns(self, report: str, *, combined: bool = False) -> pd.DataFrame:
        """
        Describe a report's columns and what each measure column holds.

        Args:
            report (str): A report family, table key or Socrata id.
            combined (bool): For a family name, the combined table.

        Returns:
            pd.DataFrame: Columns ``[column, title, type, measure, category,
            side, crop, unit]``; the last five are empty for codes, names and
            dates. ``title`` is the CFTC's own column name.
        """
        meta = self.metadata(report, combined=combined)
        rows = []
        for col in meta.get("columns") or []:
            name = str(col.get("fieldName", "")).lower()
            if not name or name.startswith(":"):
                continue
            field = parse_field(name)
            rows.append(
                {
                    "column": name,
                    "title": col.get("name", ""),
                    "type": col.get("dataTypeName", ""),
                    **(field._asdict() if field else dict.fromkeys(Field._fields, "")),
                    "unit": UNITS[field.measure] if field else "",
                }
            )
        return pd.DataFrame(
            rows, columns=["column", "title", "type", *Field._fields, "unit"]
        )

    def _market_table(self, spec: Dataset) -> pd.DataFrame:
        """
        Summarise a table's markets: one row per market code.

        Args:
            spec (Dataset): The table.

        Returns:
            pd.DataFrame: See :meth:`markets`, unfiltered and unsorted.
        """
        if spec.dataset_id in self._markets:
            return self._markets[spec.dataset_id]
        group = (
            f"{CODE_COLUMN},{NAME_COLUMN},commodity_name,"
            "commodity_subgroup_name,commodity_group_name"
        )
        select = (
            f"{group},min({DATE_COLUMN}) as first_date,"
            f"max({DATE_COLUMN}) as last_date,count(*) as reports"
        )
        params = [
            ("$select", select),
            ("$group", group),
            ("$order", f"{CODE_COLUMN},last_date"),
        ]
        raw = _typed(self._rows(spec.dataset_id, params))
        columns = ["market_code", "market", "commodity", "subgroup", "group",
                   "first_date", "last_date", "reports", "names"]  # fmt: skip
        if raw.empty:
            return pd.DataFrame(columns=columns)
        raw["reports"] = pd.to_numeric(raw["reports"], errors="coerce")
        raw = raw.sort_values([CODE_COLUMN, "last_date"], kind="stable")
        by_code = raw.groupby(CODE_COLUMN, sort=True)
        latest = by_code.tail(1).set_index(CODE_COLUMN)
        table = pd.DataFrame(
            {
                "market_code": latest.index,
                "market": latest[NAME_COLUMN].to_numpy(),
                "commodity": latest["commodity_name"].to_numpy(),
                "subgroup": latest["commodity_subgroup_name"].to_numpy(),
                "group": latest["commodity_group_name"].to_numpy(),
                "first_date": by_code["first_date"].min().to_numpy(),
                "last_date": by_code["last_date"].max().to_numpy(),
                "reports": by_code["reports"].sum().to_numpy(),
                "names": by_code[NAME_COLUMN]
                .agg(lambda s: "; ".join(dict.fromkeys(reversed(list(s.dropna())))))
                .to_numpy(),
            },
            columns=columns,
        )
        self._markets[spec.dataset_id] = table
        return table

    def markets(
        self,
        report: str = "disaggregated",
        search: str | Iterable[str] | None = None,
        commodity: str | Iterable[str] | None = None,
        subgroup: str | Iterable[str] | None = None,
        group: str | Iterable[str] | None = None,
        *,
        combined: bool = False,
    ) -> pd.DataFrame:
        """
        List the markets (contracts) of a report, one row per market code.

        The CFTC renames markets (``CRUDE OIL, LIGHT SWEET`` became
        ``WTI-PHYSICAL`` in 2022) but keeps their code, so each code gets its
        latest name plus every name it has had (``names``), and the search
        looks through all of them.

        Args:
            report (str): A report family, table key or Socrata id.
            search (str | Iterable[str] | None): Keep markets whose code equals,
                or one of whose names contains, any of these texts
                (case-insensitive).
            commodity (str | Iterable[str] | None): Commodity names, such as
                ``"CRUDE OIL"`` or ``"CORN"`` (case-insensitive).
            subgroup (str | Iterable[str] | None): Commodity subgroups, such as
                ``"GRAINS"`` or ``"PETROLEUM AND PRODUCTS"``.
            group (str | Iterable[str] | None): Commodity groups:
                ``"AGRICULTURE"``, ``"NATURAL RESOURCES"`` or ``"FINANCIAL
                INSTRUMENTS"``.
            combined (bool): For a family name, the combined table.

        Returns:
            pd.DataFrame: Columns ``[market_code, market, commodity, subgroup,
            group, first_date, last_date, reports, names]``, sorted by group,
            subgroup, commodity and market.
        """
        spec = _resolve(report, combined=combined)
        table = self._market_table(spec)
        keep = pd.Series(data=True, index=table.index)
        if search is not None:
            texts = [t.upper() for t in _as_list(search)]
            names = table["names"].fillna("").str.upper()
            codes = table["market_code"].fillna("").str.upper()
            hits = pd.Series(data=False, index=table.index)
            for text in texts:
                hits |= names.str.contains(text, regex=False) | codes.eq(text)
            keep &= hits
        for column, values in (
            ("commodity", commodity),
            ("subgroup", subgroup),
            ("group", group),
        ):
            if values is not None:
                wanted = {v.upper() for v in _as_list(values)}
                keep &= table[column].fillna("").str.upper().isin(wanted)
        return (
            table[keep]
            .sort_values(
                ["group", "subgroup", "commodity", "market"], na_position="last"
            )
            .reset_index(drop=True)
        )

    # ------------------------------------------------------------------ #
    # Data
    # ------------------------------------------------------------------ #
    def _market_codes(
        self,
        spec: Dataset,
        markets: str | Iterable[str] | None,
        search: str | Iterable[str] | None,
    ) -> list[str] | None:
        """
        Resolve the ``markets`` and ``search`` arguments to market codes.

        Args:
            spec (Dataset): The table.
            markets (str | Iterable[str] | None): Market codes, or ``None``.
            search (str | Iterable[str] | None): Name searches, or ``None``.

        Returns:
            list[str] | None: The codes to filter on, or ``None`` for all.

        Raises:
            ValueError: If the search matches no market (of those given).
        """
        codes = _codes(markets) if markets is not None else None
        if search is None:
            return codes
        found = list(self.markets(spec.key, search=search)["market_code"])
        if codes is not None:
            found = [c for c in found if c in set(codes)]
        if not found:
            msg = f"No {spec.key} market matches search {search!r}"
            msg += f" among {codes}." if codes is not None else "; see markets()."
            raise ValueError(msg)
        _log.info("Search %r matched markets %s", search, ", ".join(found))
        return found

    @overload
    def get_data(
        self,
        report: str,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        subgroup: str | Iterable[str] | None = ...,
        group: str | Iterable[str] | None = ...,
        where: str | None = ...,
        max_rows: int | None = ...,
        combined: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def get_data(
        self,
        report: str,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        subgroup: str | Iterable[str] | None = ...,
        group: str | Iterable[str] | None = ...,
        where: str | None = ...,
        max_rows: int | None = ...,
        combined: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def get_data(
        self,
        report: str,
        markets: str | Iterable[str] | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        search: str | Iterable[str] | None = None,
        commodity: str | Iterable[str] | None = None,
        subgroup: str | Iterable[str] | None = None,
        group: str | Iterable[str] | None = None,
        where: str | None = None,
        max_rows: int | None = None,
        combined: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch a COT report into a DataFrame, paging automatically.

        The default (wide) frame is the report as the CFTC publishes it: one
        row per market and report date, every column under its CFTC field
        name (lower case), measures as float64, the report date
        (``report_date_as_yyyy_mm_dd``, the Tuesday the positions are as of)
        as a timestamp. Rows are sorted by date, then market code.

        With ``tidy=True`` the result is the long shape shared with the other
        wrappers: ``date``, ``market_code``, ``market``, ``measure``,
        ``category``, ``side``, ``crop``, ``value`` and ``unit`` (see
        :class:`Field` and :data:`UNITS`).

        Filters combine with AND. Both date bounds are inclusive periods:
        ``2024``, ``2024-Q2``, ``2024-06`` or a day.

        Args:
            report (str): A report family (``legacy``, ``disaggregated``,
                ``tff``, ``supplemental``), table key or Socrata id.
            markets (str | Iterable[str] | None): CFTC contract market codes,
                such as ``"067651"`` (WTI) or ``"002602"`` (corn).
            start (str | dt.date | None): Inclusive first report date.
            end (str | dt.date | None): Inclusive last report date.
            search (str | Iterable[str] | None): Market-name searches, resolved
                to codes through :meth:`markets` so renamed markets keep their
                whole history.
            commodity (str | Iterable[str] | None): Commodity names
                (``"CRUDE OIL"``, ``"WHEAT"``), ignoring case.
            subgroup (str | Iterable[str] | None): Commodity subgroups
                (``"GRAINS"``), ignoring case.
            group (str | Iterable[str] | None): Commodity groups
                (``"AGRICULTURE"``, ``"NATURAL RESOURCES"``), ignoring case.
            where (str | None): Extra SoQL condition, ANDed with the rest.
            max_rows (int | None): Stop after this many rows (of the wide
                frame).
            combined (bool): For a family name, read the futures-and-options
                combined table.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame (needs the ``polars``
                extra).

        An unknown report, a bad date bound or a search that matches no
        market raises ``ValueError``; an error answer from the portal raises
        ``RuntimeError``.

        Returns:
            pd.DataFrame | pl.DataFrame: The rows.
        """
        spec = _resolve(report, combined=combined)
        codes = self._market_codes(spec, markets, search)
        clause = _build_where(
            codes,
            start,
            end,
            {
                "commodity_name": commodity,
                "commodity_subgroup_name": subgroup,
                "commodity_group_name": group,
            },
            where,
        )
        params = [("$order", f"{DATE_COLUMN},{CODE_COLUMN}")]
        if clause:
            params.insert(0, ("$where", clause))
        rows = self._rows(spec.dataset_id, params, max_rows)
        frame = _typed(rows, self._column_names(spec))
        frame = frame.sort_values(
            [DATE_COLUMN, CODE_COLUMN], kind="stable"
        ).reset_index(drop=True)
        _log.info("%s: fetched %d rows", spec.key, len(frame))
        if tidy:
            frame = _to_tidy(frame)
        return _to_polars(frame, _DIST) if as_polars else frame

    def _fetch(self, report: str, kwargs: Mapping[str, Any]) -> pd.DataFrame:
        """
        Run :meth:`get_data` for a pandas result, ignoring ``as_polars``.

        Args:
            report (str): The report.
            kwargs (Mapping[str, Any]): Further :meth:`get_data` arguments.

        Returns:
            pd.DataFrame: The rows.
        """
        options = {k: v for k, v in kwargs.items() if k != "as_polars"}
        return self.get_data(report, **options, as_polars=False)

    @overload
    def legacy(
        self,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        subgroup: str | Iterable[str] | None = ...,
        group: str | Iterable[str] | None = ...,
        combined: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def legacy(
        self,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        subgroup: str | Iterable[str] | None = ...,
        group: str | Iterable[str] | None = ...,
        combined: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def legacy(
        self,
        markets: str | Iterable[str] | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        search: str | Iterable[str] | None = None,
        commodity: str | Iterable[str] | None = None,
        subgroup: str | Iterable[str] | None = None,
        group: str | Iterable[str] | None = None,
        combined: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        The legacy report: commercial and non-commercial traders.

        Every market, futures only since 1986 (``6dca-aqww``) or futures and
        options combined since 1995 (``jun7-fc8e``). Categories:
        ``noncommercial`` (long, short, spread), ``commercial``,
        ``total_reportable`` and ``nonreportable``, by crop year.

        Args:
            markets (str | Iterable[str] | None): Market codes.
            start (str | dt.date | None): Inclusive first report date.
            end (str | dt.date | None): Inclusive last report date.
            search (str | Iterable[str] | None): Market-name searches.
            commodity (str | Iterable[str] | None): Commodity names.
            subgroup (str | Iterable[str] | None): Commodity subgroups.
            group (str | Iterable[str] | None): Commodity groups.
            combined (bool): Futures and options combined.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return polars.

        Returns:
            pd.DataFrame | pl.DataFrame: The rows (see :meth:`get_data`).
        """
        frame = self.get_data(
            "legacy", markets, start, end, search=search, commodity=commodity,
            subgroup=subgroup, group=group, combined=combined, tidy=tidy,
        )  # fmt: skip
        return _to_polars(frame, _DIST) if as_polars else frame

    @overload
    def disaggregated(
        self,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        subgroup: str | Iterable[str] | None = ...,
        group: str | Iterable[str] | None = ...,
        combined: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def disaggregated(
        self,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        subgroup: str | Iterable[str] | None = ...,
        group: str | Iterable[str] | None = ...,
        combined: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def disaggregated(
        self,
        markets: str | Iterable[str] | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        search: str | Iterable[str] | None = None,
        commodity: str | Iterable[str] | None = None,
        subgroup: str | Iterable[str] | None = None,
        group: str | Iterable[str] | None = None,
        combined: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        The disaggregated report: physical and financial commodity traders.

        Agricultural and natural-resource markets since June 2006, futures only
        (``72hh-3qpy``) or combined (``kh3c-gbw2``). Categories:
        ``producer_merchant`` (producers, merchants, processors, users),
        ``swap_dealer``, ``managed_money``, ``other_reportable``,
        ``total_reportable`` and ``nonreportable``, by crop year.

        Args:
            markets (str | Iterable[str] | None): Market codes.
            start (str | dt.date | None): Inclusive first report date.
            end (str | dt.date | None): Inclusive last report date.
            search (str | Iterable[str] | None): Market-name searches.
            commodity (str | Iterable[str] | None): Commodity names.
            subgroup (str | Iterable[str] | None): Commodity subgroups.
            group (str | Iterable[str] | None): Commodity groups.
            combined (bool): Futures and options combined.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return polars.

        Returns:
            pd.DataFrame | pl.DataFrame: The rows (see :meth:`get_data`).
        """
        frame = self.get_data(
            "disaggregated", markets, start, end, search=search, commodity=commodity,
            subgroup=subgroup, group=group, combined=combined, tidy=tidy,
        )  # fmt: skip
        return _to_polars(frame, _DIST) if as_polars else frame

    @overload
    def tff(
        self,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        subgroup: str | Iterable[str] | None = ...,
        group: str | Iterable[str] | None = ...,
        combined: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def tff(
        self,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        subgroup: str | Iterable[str] | None = ...,
        group: str | Iterable[str] | None = ...,
        combined: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def tff(
        self,
        markets: str | Iterable[str] | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        search: str | Iterable[str] | None = None,
        commodity: str | Iterable[str] | None = None,
        subgroup: str | Iterable[str] | None = None,
        group: str | Iterable[str] | None = None,
        combined: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        The Traders in Financial Futures (TFF) report.

        Financial markets (currencies, interest rates, equity indices, VIX,
        the Bloomberg commodity index) since June 2006, futures only
        (``gpe5-46if``) or combined (``yw9f-hn96``). Categories: ``dealer``,
        ``asset_manager``, ``leveraged_funds``, ``other_reportable``,
        ``total_reportable`` and ``nonreportable``.

        Args:
            markets (str | Iterable[str] | None): Market codes.
            start (str | dt.date | None): Inclusive first report date.
            end (str | dt.date | None): Inclusive last report date.
            search (str | Iterable[str] | None): Market-name searches.
            commodity (str | Iterable[str] | None): Commodity names.
            subgroup (str | Iterable[str] | None): Commodity subgroups.
            group (str | Iterable[str] | None): Commodity groups.
            combined (bool): Futures and options combined.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return polars.

        Returns:
            pd.DataFrame | pl.DataFrame: The rows (see :meth:`get_data`).
        """
        frame = self.get_data(
            "tff", markets, start, end, search=search, commodity=commodity,
            subgroup=subgroup, group=group, combined=combined, tidy=tidy,
        )  # fmt: skip
        return _to_polars(frame, _DIST) if as_polars else frame

    @overload
    def supplemental(
        self,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def supplemental(
        self,
        markets: str | Iterable[str] | None = ...,
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        search: str | Iterable[str] | None = ...,
        commodity: str | Iterable[str] | None = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def supplemental(
        self,
        markets: str | Iterable[str] | None = None,
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        search: str | Iterable[str] | None = None,
        commodity: str | Iterable[str] | None = None,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        The supplemental (commodity index traders, CIT) report.

        Thirteen agricultural markets since 2006, futures and options combined
        only (``4zgm-a668``). Categories: ``index_traders``,
        ``commercial_ex_index`` and ``noncommercial_ex_index`` (the legacy
        categories without the index traders), ``total_reportable`` and
        ``nonreportable`` (both including them).

        Args:
            markets (str | Iterable[str] | None): Market codes.
            start (str | dt.date | None): Inclusive first report date.
            end (str | dt.date | None): Inclusive last report date.
            search (str | Iterable[str] | None): Market-name searches.
            commodity (str | Iterable[str] | None): Commodity names.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return polars.

        Returns:
            pd.DataFrame | pl.DataFrame: The rows (see :meth:`get_data`).
        """
        frame = self.get_data(
            "supplemental", markets, start, end, search=search, commodity=commodity,
            tidy=tidy,
        )  # fmt: skip
        return _to_polars(frame, _DIST) if as_polars else frame

    def query(
        self, dataset: str, max_rows: int | None = None, **soql: str | int
    ) -> pd.DataFrame:
        """
        Run any SoQL query against a report (or any table on the portal).

        Parameters are SoQL clauses named with or without the ``$``:
        ``select``, ``where``, ``order``, ``group``, ``having``, ``q``,
        ``limit`` (same as ``max_rows``) and ``offset``; any other name is a
        simple equality filter on that column. Results are paged; without an
        ``order`` the rows are ordered by ``group`` (when grouping) or by the
        row id, so pages never overlap. Columns are lower-cased and typed like
        :meth:`get_data` (measures numeric, ``*_date`` and the report date as
        timestamps); aggregates such as ``count(*)`` stay text.

        Args:
            dataset (str): A key of :data:`DATASETS` or any Socrata id on the
                portal.
            max_rows (int | None): Stop after this many rows.
            **soql (str | int): The SoQL clauses and column filters.

        Returns:
            pd.DataFrame: The rows.

        Example:
            >>> cot.query(
            ...     "disaggregated",
            ...     select="commodity_name, count(*) as n",
            ...     group="commodity_name",
            ... )
        """
        dataset_id = _dataset_id(dataset)
        params: dict[str, str] = {}
        for name, value in soql.items():
            key = name.lstrip("$").lower()
            clause = key in {
                "select",
                "where",
                "order",
                "group",
                "having",
                "q",
                "limit",
                "offset",
            }
            params[f"${key}" if clause else key] = str(value)
        if "$limit" in params:
            limit = int(params.pop("$limit"))
            max_rows = limit if max_rows is None else min(limit, max_rows)
        offset = int(params.pop("$offset", "0"))
        params.setdefault("$order", params.get("$group", ":id"))
        rows = self._rows(dataset_id, list(params.items()), max_rows, offset)
        _log.info("%s: query returned %d rows", dataset_id, len(rows))
        return _typed(rows)

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #
    def _write(
        self, path: str | Path, fmt: FrameFormat, report: str, kwargs: Mapping[str, Any]
    ) -> Path:
        """
        Fetch with :meth:`get_data` and write the result.

        Args:
            path (str | Path): Destination.
            fmt (FrameFormat): Output format.
            report (str): The report.
            kwargs (Mapping[str, Any]): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        frame = self._fetch(report, kwargs)
        written = write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), written)
        return written

    def to_csv(self, path: str | Path, report: str, **kwargs: Any) -> Path:
        """
        Fetch with :meth:`get_data` and write a CSV.

        Args:
            path (str | Path): Destination ``.csv`` path.
            report (str): A report family, table key or Socrata id.
            **kwargs (Any): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "csv", report, kwargs)

    def to_excel(self, path: str | Path, report: str, **kwargs: Any) -> Path:
        """
        Fetch with :meth:`get_data` and write an Excel workbook (sheet ``data``).

        Args:
            path (str | Path): Destination ``.xlsx`` path.
            report (str): A report family, table key or Socrata id.
            **kwargs (Any): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "excel", report, kwargs)

    def to_parquet(self, path: str | Path, report: str, **kwargs: Any) -> Path:
        """
        Fetch with :meth:`get_data` and write a Parquet file.

        Args:
            path (str | Path): Destination ``.parquet`` path.
            report (str): A report family, table key or Socrata id.
            **kwargs (Any): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "parquet", report, kwargs)

    def to_json(self, path: str | Path, report: str, **kwargs: Any) -> Path:
        """
        Fetch with :meth:`get_data` and write JSON records (ISO dates).

        Args:
            path (str | Path): Destination ``.json`` path.
            report (str): A report family, table key or Socrata id.
            **kwargs (Any): Further :meth:`get_data` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "json", report, kwargs)

    # ------------------------------------------------------------------ #
    # Incremental update
    # ------------------------------------------------------------------ #
    @staticmethod
    def _key_value(
        fresh: pd.DataFrame, *, tidy: bool
    ) -> tuple[list[str], list[str], str]:
        """
        Return the key, compared and date columns of an extract.

        Args:
            fresh (pd.DataFrame): A freshly fetched frame.
            tidy (bool): Whether the extract is in the tidy shape.

        Returns:
            tuple[list[str], list[str], str]: Key columns, value columns and
            the date column.
        """
        if tidy:
            return list(_TIDY_KEYS), list(_TIDY_VALUES), "date"
        values = [c for c in fresh.columns if parse_field(c) is not None]
        return [DATE_COLUMN, CODE_COLUMN], values, DATE_COLUMN

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        report: str,
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Fetch only the rows missing from an already-extracted set.

        The file-free building block behind :meth:`update_csv`: it fetches with
        :meth:`get_data` and returns the rows whose key (report date and market
        code; in the tidy shape also measure, category, side and crop) is not
        in ``existing``, plus, with ``include_revisions``, rows whose values
        have since changed. Pass ``start`` to limit the fetch.

        Args:
            existing (pd.DataFrame | str | Path): The prior extract, or a path
                to its CSV (a missing file counts as empty).
            report (str): A report family, table key or Socrata id.
            include_revisions (bool): Also return revised rows.
            **kwargs (Any): Further :meth:`get_data` arguments (``markets``,
                ``start``, ``tidy``, ...).

        Returns:
            pd.DataFrame: The new (and revised) rows.
        """
        tidy = bool(kwargs.get("tidy"))
        fresh = self._fetch(report, kwargs)
        keys, values, date_col = self._key_value(fresh, tidy=tidy)
        prior = read_existing(_readable(existing, fresh), fresh, _numeric(values))
        new = _select_new(
            fresh, prior, keys, values, date_col, include_revisions=include_revisions
        )
        _log.info(
            "%s: %d new/revised rows versus the existing extract", report, len(new)
        )
        return new

    def update_csv(
        self,
        path: str | Path,
        report: str,
        lookback_days: int = 28,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Incrementally update a CSV with new and revised report weeks.

        On the first run the full extract is written. Later runs re-fetch only
        from ``lookback_days`` before the last stored report date (the CFTC
        occasionally corrects recent weeks), then upsert on the key (report
        date and market code; in the tidy shape also measure, category, side
        and crop): new rows are appended and changed values overwrite stale
        ones; stored history is kept. Use the same filters on every run.

        Args:
            path (str | Path): CSV to create or update in place.
            report (str): A report family, table key or Socrata id.
            lookback_days (int): Days re-fetched before the last stored date.
            **kwargs (Any): Further :meth:`get_data` arguments (``markets``,
                ``group``, ``combined``, ``tidy``, ...). An explicit ``start``
                overrides the look-back.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        tidy = bool(kwargs.get("tidy"))
        date_col = "date" if tidy else DATE_COLUMN
        options = dict(kwargs)
        if "start" not in options and (last := _last_date(path, date_col)) is not None:
            options["start"] = (last - pd.Timedelta(days=lookback_days)).date()
        fresh = self._fetch(report, options)
        keys, values, _ = self._key_value(fresh, tidy=tidy)
        prior = read_existing(_readable(path, fresh), fresh, _numeric(values))
        if prior.empty:
            write_frame(fresh, path, "csv")
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh
        delta = _select_new(fresh, prior, keys, values, date_col)
        if delta.empty:
            _log.info("%s is already up to date", path)
            return delta
        order = [*keys[1:], date_col] if tidy else keys
        combined = upsert(prior, fresh, keys, order, date_cols=(date_col,))
        write_frame(combined, path, "csv")
        _log.info(
            "Upserted %d new/revised rows into %s (%d rows total)",
            len(delta),
            path,
            len(combined),
        )
        return delta


# Helper column holding a hash of a wide row's measures (see _select_new).
_FINGERPRINT = "_measures_hash"


def _readable(
    existing: pd.DataFrame | str | Path, fresh: pd.DataFrame
) -> pd.DataFrame | str | Path:
    """
    Treat an empty stored file as an empty extract.

    Args:
        existing (pd.DataFrame | str | Path): The prior extract or a CSV path.
        fresh (pd.DataFrame): The fresh frame.

    Returns:
        pd.DataFrame | str | Path: ``existing``, or an empty frame like
        ``fresh`` for a zero-byte file (which pandas cannot read).
    """
    if isinstance(existing, (str, Path)):
        path = Path(existing)
        if path.exists() and not path.stat().st_size:
            return fresh.iloc[0:0]
    return existing


def _fingerprint(frame: pd.DataFrame, values: Sequence[str]) -> pd.DataFrame:
    """
    Return a defragmented copy of a wide frame with a hash of its measures.

    Args:
        frame (pd.DataFrame): A wide frame (fresh, or read back from a CSV).
        values (Sequence[str]): Its measure columns; missing ones count as
            empty.

    Returns:
        pd.DataFrame: The copy, with one extra column :data:`_FINGERPRINT`.
    """
    out = frame.copy()
    measures = frame.reindex(columns=list(values)).astype("float64")
    out[_FINGERPRINT] = pd.util.hash_pandas_object(measures, index=False).to_numpy()
    return out


def _select_new(
    fresh: pd.DataFrame,
    prior: pd.DataFrame,
    keys: list[str],
    values: list[str],
    date_col: str,
    *,
    include_revisions: bool = True,
) -> pd.DataFrame:
    """
    Pick the new or revised rows of ``fresh``, wide or tidy.

    A wide frame has some 180 measure columns; rather than comparing each
    one (``wrapkit.incremental.select_new`` adds them to its work frame one
    at a time, which pandas warns about), a row is compared by one hash of
    all its measures.

    Args:
        fresh (pd.DataFrame): The fetched rows.
        prior (pd.DataFrame): The stored rows.
        keys (list[str]): Key columns.
        values (list[str]): Value columns.
        date_col (str): The date key column.
        include_revisions (bool): Also select rows whose values changed.

    Returns:
        pd.DataFrame: The selected rows of ``fresh``.
    """
    if date_col == "date":
        return select_new(
            fresh,
            prior,
            keys,
            values,
            include_revisions=include_revisions,
            date_cols=(date_col,),
        )
    new = select_new(
        _fingerprint(fresh, values),
        _fingerprint(prior, values),
        keys,
        [_FINGERPRINT],
        include_revisions=include_revisions,
        date_cols=(date_col,),
    )
    return new.drop(columns=_FINGERPRINT)


def _last_date(path: Path, column: str) -> pd.Timestamp | None:
    """
    Return the latest date stored in a CSV, if any.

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


def _numeric(values: Sequence[str]) -> list[str]:
    """
    Return the value columns to parse as numbers when reading a stored CSV.

    Args:
        values (Sequence[str]): The compared value columns.

    Returns:
        list[str]: All of them except the text ``unit``.
    """
    return [c for c in values if c != "unit"]


def _error_text(resp: requests.Response) -> str:
    """
    Extract a short error message from a Socrata error answer.

    Socrata answers errors with JSON such as ``{"message": ..., "code": ...}``;
    a query error quotes the whole compiled query after ``; position:``, which
    is cut. Anything else is shown as (truncated) text.

    Args:
        resp (requests.Response): The failed answer.

    Returns:
        str: The message.
    """
    try:
        body = resp.json()
    except ValueError:
        return resp.text.strip()[:200] or resp.reason or "no details"
    if isinstance(body, dict):
        text = body.get("message") or body.get("code") or body.get("errorCode")
        if text:
            return _ERROR_TAIL.sub("", str(text))[:300]
    return str(body)[:200]


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy", "combined")

# CLI arguments kept as typed: python-fire would read ``002602`` as invalid
# Python, ``067651,023651`` as a tuple and ``1234-5678`` as a subtraction.
_RAW_TEXT_ARGS = (
    "report",
    "dataset",
    "markets",
    "search",
    "commodity",
    "subgroup",
    "group",
    "where",
    "select",
    "order",
    "having",
)


def _split(value: str | None, seps: str = ";") -> list[str] | None:
    """
    Split a CLI multi-value argument.

    Args:
        value (str | None): The raw argument.
        seps (str): The separator characters.

    Returns:
        list[str] | None: The trimmed values, or ``None`` when not given.
    """
    if value is None:
        return None
    parts = re.split(f"[{re.escape(seps)}]", str(value))
    return [v.strip() for v in parts if v.strip()]


class _Cli:
    """
    Command-line facade over :class:`CotClient`, exposed through python-fire.

    Each method becomes a subcommand. Tables are returned as text; with
    ``--out`` the result is written instead (the suffix picks CSV, Excel,
    Parquet or JSON) and a bare filename goes into ``outputs/``. Market codes
    are separated by ``,`` or ``;``, other multi-value arguments by ``;``.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``. An app token is read from the
    ``CFTC_APP_TOKEN`` (or ``SODA_APP_TOKEN``) environment variable, never
    from a flag.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        Set up CLI logging and a default :class:`CotClient`.

        Tests replace ``_cot`` with a client fed by a fake API.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._cot = CotClient()

    @staticmethod
    def _show(frame: pd.DataFrame, out: str | None, *, wide: bool = False) -> str:
        """
        Render a frame as text, or write it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.
            wide (bool): A wide COT frame: print only its main columns.

        Returns:
            str: The table, or a status line naming the file written.
        """
        if out:
            written = write_frame(frame, resolve_out(out))
            _log.info("Wrote %d rows to %s", len(frame), written)
            return f"Wrote {len(frame):,} rows -> {written}"
        if wide:
            frame = frame[_main_columns(frame)]
        return frame.to_string(index=False)

    def datasets(self) -> str:
        """
        List the COT report tables.

        Returns:
            str: The table rendered as text.
        """
        return self._cot.datasets().to_string(index=False)

    def markets(
        self,
        report: str = "disaggregated",
        search: str | None = None,
        commodity: str | None = None,
        subgroup: str | None = None,
        group: str | None = None,
        out: str | None = None,
        *,
        combined: bool = False,
    ) -> str:
        """
        List a report's markets.

        Args:
            report (str): Report family, table key or Socrata id.
            search (str | None): Name searches, separated by ``;``.
            commodity (str | None): Commodity names, separated by ``;``.
            subgroup (str | None): Commodity subgroups, separated by ``;``.
            group (str | None): Commodity groups, separated by ``;``.
            out (str | None): Write here instead of printing.
            combined (bool): The combined table.

        Returns:
            str: The listing (without former names when printed).
        """
        frame = self._cot.markets(
            report,
            _split(search),
            _split(commodity),
            _split(subgroup),
            _split(group),
            combined=combined,
        )
        if not out:
            frame = frame.drop(columns="names")
        return self._show(frame, out)

    def columns(self, report: str, *, combined: bool = False) -> str:
        """
        Describe a report's columns.

        Args:
            report (str): Report family, table key or Socrata id.
            combined (bool): The combined table.

        Returns:
            str: The table rendered as text.
        """
        return self._cot.columns(report, combined=combined).to_string(index=False)

    def get_data(
        self,
        report: str,
        markets: str | None = None,
        start: str | None = None,
        end: str | None = None,
        search: str | None = None,
        commodity: str | None = None,
        subgroup: str | None = None,
        group: str | None = None,
        where: str | None = None,
        max_rows: int | None = None,
        out: str | None = None,
        *,
        combined: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        Fetch a report and print it or write it to ``out``.

        Args:
            report (str): Report family, table key or Socrata id.
            markets (str | None): Market codes, separated by ``,`` or ``;``.
            start (str | None): Inclusive first report date.
            end (str | None): Inclusive last report date.
            search (str | None): Market-name searches, separated by ``;``.
            commodity (str | None): Commodity names, separated by ``;``.
            subgroup (str | None): Commodity subgroups, separated by ``;``.
            group (str | None): Commodity groups, separated by ``;``.
            where (str | None): Extra SoQL condition.
            max_rows (int | None): Stop after this many rows.
            out (str | None): Write here instead of printing.
            combined (bool): The combined (futures and options) table.
            tidy (bool): Return the tidy long shape.

        Returns:
            str: The rendered table (main columns of the wide shape), or a
            status line when ``out`` is used.
        """
        frame = self._cot.get_data(
            report,
            _split(markets, ",;"),
            as_text(start),
            as_text(end),
            search=_split(search),
            commodity=_split(commodity),
            subgroup=_split(subgroup),
            group=_split(group),
            where=where,
            max_rows=max_rows,
            combined=combined,
            tidy=tidy,
        )
        return self._show(frame, out, wide=not tidy)

    def legacy(
        self,
        markets: str | None = None,
        start: str | None = None,
        end: str | None = None,
        search: str | None = None,
        commodity: str | None = None,
        group: str | None = None,
        out: str | None = None,
        *,
        combined: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        The legacy report: commercial and non-commercial traders.

        Args:
            markets (str | None): Market codes, separated by ``,`` or ``;``.
            start (str | None): Inclusive first report date.
            end (str | None): Inclusive last report date.
            search (str | None): Market-name searches, separated by ``;``.
            commodity (str | None): Commodity names, separated by ``;``.
            group (str | None): Commodity groups, separated by ``;``.
            out (str | None): Write here instead of printing.
            combined (bool): The combined (futures and options) table.
            tidy (bool): Return the tidy long shape.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        return self.get_data(
            "legacy", markets, start, end, search, commodity, group=group, out=out,
            combined=combined, tidy=tidy,
        )  # fmt: skip

    def disaggregated(
        self,
        markets: str | None = None,
        start: str | None = None,
        end: str | None = None,
        search: str | None = None,
        commodity: str | None = None,
        group: str | None = None,
        out: str | None = None,
        *,
        combined: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        The disaggregated report: producers, swap dealers, managed money.

        Args:
            markets (str | None): Market codes, separated by ``,`` or ``;``.
            start (str | None): Inclusive first report date.
            end (str | None): Inclusive last report date.
            search (str | None): Market-name searches, separated by ``;``.
            commodity (str | None): Commodity names, separated by ``;``.
            group (str | None): Commodity groups, separated by ``;``.
            out (str | None): Write here instead of printing.
            combined (bool): The combined (futures and options) table.
            tidy (bool): Return the tidy long shape.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        return self.get_data(
            "disaggregated", markets, start, end, search, commodity, group=group,
            out=out, combined=combined, tidy=tidy,
        )  # fmt: skip

    def tff(
        self,
        markets: str | None = None,
        start: str | None = None,
        end: str | None = None,
        search: str | None = None,
        commodity: str | None = None,
        out: str | None = None,
        *,
        combined: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        The Traders in Financial Futures report.

        Args:
            markets (str | None): Market codes, separated by ``,`` or ``;``.
            start (str | None): Inclusive first report date.
            end (str | None): Inclusive last report date.
            search (str | None): Market-name searches, separated by ``;``.
            commodity (str | None): Commodity names, separated by ``;``.
            out (str | None): Write here instead of printing.
            combined (bool): The combined (futures and options) table.
            tidy (bool): Return the tidy long shape.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        return self.get_data(
            "tff", markets, start, end, search, commodity, out=out,
            combined=combined, tidy=tidy,
        )  # fmt: skip

    def supplemental(
        self,
        markets: str | None = None,
        start: str | None = None,
        end: str | None = None,
        search: str | None = None,
        commodity: str | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        The supplemental (commodity index traders) report.

        Args:
            markets (str | None): Market codes, separated by ``,`` or ``;``.
            start (str | None): Inclusive first report date.
            end (str | None): Inclusive last report date.
            search (str | None): Market-name searches, separated by ``;``.
            commodity (str | None): Commodity names, separated by ``;``.
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        return self.get_data(
            "supplemental", markets, start, end, search, commodity, out=out, tidy=tidy
        )

    def query(
        self,
        dataset: str,
        select: str | None = None,
        where: str | None = None,
        order: str | None = None,
        group: str | None = None,
        having: str | None = None,
        max_rows: int | None = None,
        out: str | None = None,
    ) -> str:
        """
        Run a SoQL query against any table on the portal.

        Args:
            dataset (str): Table key or Socrata id.
            select (str | None): ``$select``.
            where (str | None): ``$where``.
            order (str | None): ``$order``.
            group (str | None): ``$group``.
            having (str | None): ``$having``.
            max_rows (int | None): Stop after this many rows.
            out (str | None): Write here instead of printing.

        Returns:
            str: The rendered table, or a status line when ``out`` is used.
        """
        clauses = {
            "select": select,
            "where": where,
            "order": order,
            "group": group,
            "having": having,
        }
        soql = {k: v for k, v in clauses.items() if v is not None}
        return self._show(self._cot.query(dataset, max_rows, **soql), out)

    def update_csv(
        self,
        path: str,
        report: str,
        markets: str | None = None,
        start: str | None = None,
        lookback_days: int = 28,
        search: str | None = None,
        commodity: str | None = None,
        group: str | None = None,
        *,
        combined: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        Incrementally update a CSV and report the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            report (str): Report family, table key or Socrata id.
            markets (str | None): Market codes, separated by ``,`` or ``;``.
            start (str | None): First report date on the initial run.
            lookback_days (int): Days re-fetched before the last stored date.
            search (str | None): Market-name searches, separated by ``;``.
            commodity (str | None): Commodity names, separated by ``;``.
            group (str | None): Commodity groups, separated by ``;``.
            combined (bool): The combined (futures and options) table.
            tidy (bool): Keep the CSV in the tidy long shape.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        kwargs: dict[str, Any] = {
            "markets": _split(markets, ",;"),
            "search": _split(search),
            "commodity": _split(commodity),
            "group": _split(group),
            "combined": combined,
            "tidy": tidy,
        }
        if start and not Path(path).exists():
            kwargs["start"] = as_text(start)
        changed = self._cot.update_csv(
            path, report, lookback_days=lookback_days, **kwargs
        )
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Fire stores parse functions on the methods themselves; registering them here
# means fire.Fire(_Cli, ...) behaves the same in tests as through main().
set_parse_fns(_Cli, dict.fromkeys(_RAW_TEXT_ARGS, str))


def main() -> None:
    """
    Run the Fire-generated command-line interface.

    An expected error (unknown report, bad date, a search without a match,
    HTTP failure) prints a concise ``Error: ...`` message on stderr and exits
    with code 1 (a :class:`SystemExit`); the traceback goes to the log.
    """
    run(
        _Cli,
        name="cftc-cot-api",
        logger=_log,
        expected=(ValueError, RuntimeError, requests.RequestException),
        bool_flags=_BOOL_FLAGS,
    )


if __name__ == "__main__":
    main()
