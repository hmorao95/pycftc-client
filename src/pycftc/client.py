"""
This module provides the client for the CFTC Commitments of Traders reports (Socrata API).

The U.S. Commodity Futures Trading Commission (CFTC) publishes the Commitments
of Traders (COT), the open interest of each futures market broken down by trader
category: every Friday as of the Tuesday before until December 2026, and since
then on Wednesday as of Monday and on Friday as of Wednesday. Its Public Reporting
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
  * fetches a report into a typed wide DataFrame, one row per market and
    report as the CFTC publishes it (:meth:`~CotClient.get_data`, with one helper per
    report), filtered by market code, name, commodity, group and dates and
    paged for you,
  * reshapes it to the tidy long shape shared with the other wrappers
    (``tidy=True``): one row per market, report, measure, trader category, side
    and crop year, decoded from the CFTC's irregular field names
    (:func:`parse_field`),
  * runs any SoQL query (:meth:`~CotClient.query`), writes CSV/Excel/Parquet/
    JSON and keeps a CSV current with incremental upserts
    (:meth:`~CotClient.update_csv`).

This is the only module of the package that makes HTTP requests.

Data source (no API key needed):
    https://publicreporting.cftc.gov/

Example:
    >>> from pycftc import CotClient
    >>> cot = CotClient()
    >>> cot.markets(search="crude")
    >>> cot.disaggregated(["067651", "023651"], start="2020", tidy=True)
    >>> cot.legacy(search="corn - chicago", start="2024", combined=True)
"""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For trimming Socrata errors and spotting aggregates
from itertools import batched  # For asking for many markets in parts
from pathlib import Path  # For the output file paths
from typing import TYPE_CHECKING, Any, Literal, overload, override  # For type hints

import pandas as pd  # For the DataFrames the client returns

# Shared plumbing of the wrappers (the client base, logging, frames, CLI).
from wrapkit.client import BaseClient  # For the shared client base
from wrapkit.frames import as_polars as _to_polars  # For the polars conversion
from wrapkit.http import RateLimit, RetryPolicy  # For the request limit and retries
from wrapkit.incremental import (
    read_existing,  # For reading an earlier extract
    select_new,  # For picking new and revised rows
    update_frame,  # For the shared CSV update
)
from wrapkit.io import write_frame  # For the CSV/Excel/Parquet/JSON writers
from wrapkit.log import package_logger  # For the package logger

from pycftc.fields import (
    UNITS,  # For the units
    Field,  # For the field record
    parse_field,  # For parsing field names
)
from pycftc.frames import (
    _TIDY_KEYS,  # For the tidy keys
    _TIDY_VALUES,  # For the tidy values
    _to_tidy,  # For the tidy shape
    _typed,  # For typing the columns
)
from pycftc.incremental import (
    _join_markets,  # For adding the history of new markets
    _numeric,  # For the numeric columns
    _open_interest,  # For telling a report's two tables apart
    _other_table,  # For refusing a file of the other table
    _refuse_other_report,  # For refusing a file of another report
    _stored_rows,  # For what a stored file holds
)
from pycftc.labels import (
    _complete_labels,  # For each market's commodity, subgroup and group
    _match_labels,  # For the markets that pass the label filters
    _some,  # For naming markets in a message
)
from pycftc.query import (
    _DISTINCT,  # For spotting a distinct select
    _as_list,  # For listing filters
    _bounds,  # For the first day of a start given
    _build_where,  # For the SoQL filter
    _codes,  # For market codes
    _distinct_order,  # For paging a distinct select
    _label_filters,  # For the commodity, subgroup and group filters
)
from pycftc.reports import (
    _DATASET_LIST,  # For the dataset listing
    _LABELS,  # For the columns of the label filters
    CODE_COLUMN,  # For the market code column
    DATE_COLUMN,  # For the report date column
    NAME_COLUMN,  # For the market name column
    _dataset_id,  # For a report's Socrata id
    _resolve,  # For resolving a report name
    _twin,  # For the table a file may hold instead
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt  # For date types
    from collections.abc import Iterable, Mapping, Sequence  # For argument types

    import polars as pl  # For the polars return type
    import requests  # For the session and response types
    from wrapkit.io import FrameFormat  # For the output format type

    from pycftc.reports import (
        Dataset,  # For the dataset record type
    )


# Package name, also the logger name.
_PACKAGE = "pycftc"

# Distribution name, for the polars install hint.
_DIST = "pycftc-client"

#: Root of the CFTC Public Reporting Environment.
BASE_URL = "https://publicreporting.cftc.gov"

#: The portal's request limit: its robots.txt asks for one second between
#: requests (``Crawl-delay: 1``). Socrata publishes no number; requests without
#: an app token are throttled per IP. Every network request waits on it.
RATE_LIMIT = RateLimit(
    requests_per_second=1.0,
    source=(
        "https://publicreporting.cftc.gov/robots.txt Crawl-delay: 1 (read 2026-12-05)"
    ),
)

# Throttle key: every client in this process shares one budget for the host.
_HOST = "publicreporting.cftc.gov"

#: Environment variables read, in order, for an optional Socrata app token.
TOKEN_ENVS = ("CFTC_APP_TOKEN", "SODA_APP_TOKEN")

# Rows per page; Socrata's documented maximum for a single SODA 2 request.
_PAGE_SIZE = 50_000


# The most market codes in one request for the history of new markets, so that
# its address does not get too long.
_CODES_PER_REQUEST = 200

# The most markets looked up to tell futures only from combined figures.
_CODES_COMPARED = 50

# Socrata error messages quote the whole compiled query after "; position:".
_ERROR_TAIL = re.compile(r";\s*position:.*", re.DOTALL)

# A SoQL aggregate call in a $select, such as "count(*)" or "sum(x)". Without a
# $group such a query answers one row and refuses an $order on ":id".
_AGGREGATE = re.compile(
    r"\b(?:avg|count|max|min|sum|median|stddev_pop|stddev_samp)\s*\(", re.IGNORECASE
)


# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class CotClient(BaseClient):
    """
    This class is a client for the CFTC Commitments of Traders reports.

    One instance lists the reports and their markets, describes a report's
    columns and pulls rows into typed DataFrames, paging for you. The session
    (``close()`` and ``with``), the User-Agent, the timeout, the retries, the
    throttle and the optional app token (sent in the ``X-App-Token`` header
    and masked in logs) come from :class:`wrapkit.client.BaseClient`. Every
    call goes to the API; answers are not stored on disk.

    Args:
        app_token (str | None): Socrata app token. Not needed; it only raises
            the anonymous rate limit. Defaults to the ``CFTC_APP_TOKEN`` (or
            ``SODA_APP_TOKEN``) environment variable. It is sent as a header,
            never logged and never written to a file.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Rate of network requests.
            ``None`` (the default) or ``0`` means the
            portal's limit, :data:`RATE_LIMIT` (one per second); a slower rate
            is allowed, a faster one raises ``RateLimitError``. The throttle
            cannot be turned off.
        max_retries (int): Retries after a 429/5xx answer or a dropped
            connection, with exponential back-off.
        session (requests.Session | None): Optional pre-configured session.
            It keeps its own User-Agent, if it sets one.
    """

    distribution = _DIST
    project_url = "https://github.com/hmorao95/pycftc-client"
    default_base_url = BASE_URL
    default_timeout = 60.0
    rate_limit = RATE_LIMIT
    # Every client in this process shares one budget for the host.
    throttle_key = _HOST
    retry_policy = RetryPolicy()
    logger = _log
    error_class = RuntimeError
    key_env = TOKEN_ENVS
    key_header = "X-App-Token"
    # A caller's session keeps a User-Agent of its own, as it always has; the
    # client's is sent otherwise.
    force_user_agent = False

    def __init__(
        self,
        app_token: str | None = None,
        timeout: float = 60.0,
        requests_per_second: float | None = None,
        max_retries: int = 4,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method initialises the client; performs no network access.

        Args:
            app_token (str | None): Socrata app token; the ``CFTC_APP_TOKEN``
                or ``SODA_APP_TOKEN`` environment variable when ``None``.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Network-request rate;
                ``None`` for :data:`RATE_LIMIT`. A faster rate makes the
                throttle raise ``RateLimitError``.
            max_retries (int): Retries for 429/5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.
        """
        # A token given (even "") wins over the environment; a blank one
        # means none.
        super().__init__(
            api_key=app_token,
            timeout=timeout,
            requests_per_second=requests_per_second,
            max_retries=max_retries,
            session=session,
        )
        # Per-process memos of table metadata and market listings (as
        # published, one row per code and set of names, and one row per code).
        self._meta: dict[str, dict[str, Any]] = {}
        self._listings: dict[str, pd.DataFrame] = {}
        self._markets: dict[str, pd.DataFrame] = {}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method turns an HTTP error answer into a short ``RuntimeError``.

        Args:
            resp (requests.Response): The portal's answer.
            label (str): The request's path below :data:`BASE_URL`.

        Raises:
            RuntimeError: If the portal answers with an HTTP error.
        """
        if resp.status_code >= 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            msg = f"CFTC API error (HTTP {resp.status_code}) for {label}: {_error_text(resp)}"
            raise RuntimeError(msg)

    def _request(self, path: str, params: Sequence[tuple[str, str]] = ()) -> Any:  # ruff: ignore[any-type] - decoded JSON of any shape
        """
        This method performs one GET below :data:`BASE_URL` and returns the decoded JSON.

        Calls the portal through :meth:`~wrapkit.client.BaseClient._send`
        (waiting on the throttle, retrying 429/5xx answers and dropped
        connections); :meth:`_check` turns an HTTP error into a short message.

        Args:
            path (str): Path below the base URL, e.g. ``"resource/72hh-3qpy.json"``.
            params (Sequence[tuple[str, str]]): Query parameters.

        Returns:
            Any: The decoded JSON.

        Raises:
            RuntimeError: If the portal answers with an HTTP error.
        """  # ruff: ignore[extraneous-docstring-exception] - raised by _check
        return self._send("GET", path, params=list(params)).json()

    def _rows(
        self,
        dataset_id: str,
        params: Sequence[tuple[str, str]],
        max_rows: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """
        This method reads every row of a SoQL query, one page of :data:`_PAGE_SIZE` at a time.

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
        This method lists the COT report tables this package knows.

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
        This method returns a report table's Socrata metadata (name, description, columns).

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
        This method returns a table's lower-case column names in portal order.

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
        This method describes a report's columns and what each measure column holds.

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
        This method summarises a table's markets: one row per market code.

        Args:
            spec (Dataset): The table.

        Returns:
            pd.DataFrame: See :meth:`markets`, unfiltered and unsorted.
        """
        if spec.dataset_id in self._markets:
            return self._markets[spec.dataset_id]
        listed = [CODE_COLUMN, NAME_COLUMN, *_LABELS.values()]
        group = ",".join(listed)
        select = (
            f"{group},min({DATE_COLUMN}) as first_date,"
            f"max({DATE_COLUMN}) as last_date,count(*) as reports"
        )
        params = [
            ("$select", select),
            ("$group", group),
            ("$order", f"{CODE_COLUMN},last_date"),
        ]
        raw = _typed(self._rows(spec.dataset_id, params), listed)
        columns = ["market_code", "market", "commodity", "subgroup", "group",
                   "first_date", "last_date", "reports", "names"]  # fmt: skip
        if raw.empty:
            self._listings[spec.dataset_id] = raw
            return pd.DataFrame(columns=columns)
        raw["reports"] = pd.to_numeric(raw["reports"], errors="coerce")
        raw = raw.sort_values([CODE_COLUMN, "last_date"], kind="stable")
        by_code = raw.groupby(CODE_COLUMN, sort=True)
        latest = by_code.tail(1).set_index(CODE_COLUMN)
        labels = _complete_labels(raw)
        table = pd.DataFrame(
            {
                "market_code": latest.index,
                "market": latest[NAME_COLUMN].to_numpy(),
                **{name: labels[c].to_numpy() for name, c in _LABELS.items()},
                "first_date": by_code["first_date"].min().to_numpy(),
                "last_date": by_code["last_date"].max().to_numpy(),
                "reports": by_code["reports"].sum().to_numpy(),
                "names": by_code[NAME_COLUMN]
                .agg(lambda s: "; ".join(dict.fromkeys(reversed(list(s.dropna())))))
                .to_numpy(),
            },
            columns=columns,
        )
        self._listings[spec.dataset_id] = raw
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
        This method lists the markets (contracts) of a report, one row per market code.

        The CFTC renames markets (``CRUDE OIL, LIGHT SWEET`` became
        ``WTI-PHYSICAL`` in 2022) but keeps their code, so each code gets its
        latest name plus every name it has had (``names``), and the search
        looks through all of them. Six grain markets are an exception: they
        got a new code in January 1998 (corn ``002601`` became ``002602``), so
        the legacy report has their earlier years under another code, in
        thousand bushels instead of contracts of 5,000 bushels. The README
        lists the codes.

        ``commodity``, ``subgroup`` and ``group`` are the code's latest too.
        The CFTC publishes some markets without a subgroup and group, such as
        the E-mini S&P 500 and the Micro E-minis in the legacy and TFF
        reports. They get those of the other markets of the same commodity
        when these agree, and stay empty otherwise.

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
        This method resolves the ``markets`` and ``search`` arguments to market codes.

        Args:
            spec (Dataset): The table.
            markets (str | Iterable[str] | None): Market codes, or ``None``.
            search (str | Iterable[str] | None): Name searches, or ``None``.

        Returns:
            list[str] | None: The codes to filter on, or ``None`` for all.

        Raises:
            ValueError: If ``markets`` is given but empty, or the search
                matches no market (of those given).
        """
        codes = _codes(markets) if markets is not None else None
        if codes == []:
            msg = (
                "markets was given but holds no market code; "
                "pass None for every market."
            )
            raise ValueError(msg)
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

    def _label_exceptions(
        self,
        spec: Dataset,
        labels: Mapping[str, Sequence[str]],
        codes: Sequence[str] | None,
    ) -> tuple[dict[str, list[str]], list[str]]:
        """
        This method finds the markets that a filter on the published labels gets wrong.

        A market belongs to the commodity, subgroup and group that
        :meth:`markets` lists, whatever its rows say. A warning names the
        markets that a caller could expect and does not get.

        Args:
            spec (Dataset): The table.
            labels (Mapping[str, Sequence[str]]): The filters given
                (``commodity``, ``subgroup``, ``group``) and their upper-case
                values.
            codes (Sequence[str] | None): The codes already filtered on.

        Returns:
            tuple[dict[str, list[str]], list[str]]: For each filter's column
            the codes that pass it whatever their rows say, and the codes to
            leave out whatever their rows say.

        Raises:
            ValueError: If no market passes the filters.
        """
        if not labels:
            return {}, []
        table = self._market_table(spec).set_index("market_code")
        listing = self._listings[spec.dataset_id]
        if codes is not None:
            table = table[table.index.isin(codes)]
            listing = listing[listing[CODE_COLUMN].isin(codes)]
        match = _match_labels(listing, table, labels)
        asked = ", ".join(f"{name} {values}" for name, values in labels.items())
        if not match.chosen:
            among = f" among {codes}" if codes is not None else ""
            why = "; see markets()"
            if match.reasons:
                why = f": {'; '.join(match.reasons)}"
            msg = f"No {spec.key} market{among} has {asked}{why}."
            raise ValueError(msg)
        for reason in match.reasons:
            _log.warning("%s: %s leaves out %s.", spec.key, asked, reason)
        return match.also, match.without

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
        This method fetches a COT report into a DataFrame, paging automatically.

        The default (wide) frame is the report as the CFTC publishes it: one
        row per market and report date, every column under its CFTC field
        name (lower case), measures as float64, the report date
        (``report_date_as_yyyy_mm_dd``, the day the positions are as of) as a
        timestamp. Since 14 December 2026 a market has two reports a week, and
        the ``change`` columns count from the previous report. Rows are sorted
        by date, then market code.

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
                whole history (six grain markets had another code before
                January 1998: see :meth:`markets`).
            commodity (str | Iterable[str] | None): Commodity names
                (``"CRUDE OIL"``, ``"WHEAT"``), ignoring case. A market belongs
                to the commodity, subgroup and group that :meth:`markets`
                lists, with its whole history, whatever its rows say: the
                CFTC changes commodity names and leaves some subgroups and
                groups empty. A warning names the markets for which a
                subgroup or group is not known.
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

        An unknown report, a bad date bound, a filter given without a value
        or a search, commodity, subgroup or group that matches no market
        raises ``ValueError``; an error answer from the portal raises
        ``RuntimeError``.

        Returns:
            pd.DataFrame | pl.DataFrame: The rows.
        """
        spec = _resolve(report, combined=combined)
        labels = _label_filters(commodity=commodity, subgroup=subgroup, group=group)
        codes = self._market_codes(spec, markets, search)
        also, without = self._label_exceptions(spec, labels, codes)
        texts = {_LABELS[name]: values for name, values in labels.items()}
        clause = _build_where(codes, start, end, texts, where, also, without)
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
        This method runs :meth:`get_data` for a pandas result, ignoring ``as_polars``.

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
        This method fetches the legacy report: commercial and non-commercial traders.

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
        This method fetches the disaggregated report: physical and financial commodity traders.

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
        This method fetches the Traders in Financial Futures (TFF) report.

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
        This method fetches the supplemental (commodity index traders, CIT) report.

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
        This method runs any SoQL query against a report (or any table on the portal).

        Parameters are SoQL clauses named with or without the ``$``:
        ``select``, ``where``, ``order``, ``group``, ``having``, ``q``,
        ``limit`` (same as ``max_rows``) and ``offset``; any other name is a
        simple equality filter on that column. Results are paged; without an
        ``order`` the rows are ordered by ``group`` (when grouping) or by the
        row id, so pages never overlap. A ``select`` that starts with
        ``distinct`` is ordered by the columns it selects, since Socrata
        refuses the row id there. An aggregate ``select`` without a
        ``group`` (``count(*)``, ``sum(...)``) answers one row and gets no
        default order (Socrata refuses the row id there). Columns are
        lower-cased and typed like :meth:`get_data` (measures numeric,
        ``*_date`` and the report date as timestamps); aggregates such as
        ``count(*)`` stay text.

        Args:
            dataset (str): A key of :data:`DATASETS` or any Socrata id on the
                portal.
            max_rows (int | None): Stop after this many rows.
            **soql (str | int): The SoQL clauses and column filters.

        Returns:
            pd.DataFrame: The rows. A ``distinct`` select whose columns are
            not listed (``distinct *``) raises ``ValueError`` without an
            ``order``.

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
        select = params.get("$select", "")
        grouped = "$group" in params
        if "$order" in params:
            pass
        elif _DISTINCT.match(select) and (grouped or not _AGGREGATE.search(select)):
            params["$order"] = _distinct_order(select)
        elif grouped:
            params["$order"] = params["$group"]
        elif not _AGGREGATE.search(select):
            # An ungrouped aggregate answers a single row, so it needs no
            # order to page, and Socrata refuses ":id" there (HTTP 400).
            params["$order"] = ":id"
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
        This method fetches with :meth:`get_data` and writes the result.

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
        This method fetches with :meth:`get_data` and writes a CSV.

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
        This method fetches with :meth:`get_data` and writes an Excel workbook (sheet ``data``).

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
        This method fetches with :meth:`get_data` and writes a Parquet file.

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
        This method fetches with :meth:`get_data` and writes JSON records (ISO dates).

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
        This method returns the key, compared and date columns of an extract.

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
        This method fetches only the rows missing from an already-extracted set.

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

        An ``existing`` extract of another report, or of the report's other
        table (``combined``), raises ``ValueError``.
        """
        spec = _resolve(report, combined=bool(kwargs.get("combined")))
        tidy = bool(kwargs.get("tidy"))
        fresh = self._fetch(report, kwargs)
        keys, values, date_col = self._key_value(fresh, tidy=tidy)
        prior = read_existing(existing, fresh, _numeric(values))
        source = "The existing extract"
        if isinstance(existing, (str, Path)):
            source = str(existing)
        _refuse_other_report(prior, prior.columns, spec, source)
        if tidy:
            self._refuse_twin(prior, fresh, spec, source)
        new = select_new(
            fresh,
            prior,
            keys,
            values,
            include_revisions=include_revisions,
            date_cols=(date_col,),
        )
        _log.info(
            "%s: %d new/revised rows versus the existing extract", report, len(new)
        )
        return new

    def _refuse_twin(
        self, stored: pd.DataFrame, fresh: pd.DataFrame, spec: Dataset, source: str
    ) -> None:
        """
        This method refuses a tidy extract that holds figures of the report's other table.

        Nothing in a tidy row says whether it is futures only or combined. If
        the open interest of a stored week differs from the answer, the other
        table is asked: a stored figure that is its own is not a revision.

        Args:
            stored (pd.DataFrame): The stored tidy rows.
            fresh (pd.DataFrame): The tidy rows just fetched.
            spec (Dataset): The table asked for.
            source (str): What holds the stored rows, for the message.

        Raises:
            ValueError: If most of the differing figures are the other
                table's.
        """
        twin = _twin(spec)
        if twin is None or stored.empty or fresh.empty:
            return
        both = pd.concat(
            {"stored": _open_interest(stored), "fresh": _open_interest(fresh)},
            axis=1,
            join="inner",
        )
        both = both[both["stored"] != both["fresh"]]
        if both.empty:
            return
        codes = sorted(set(both.index.get_level_values(1)))[:_CODES_COMPARED]
        dates = both.index.get_level_values(0)
        other = self.get_data(
            twin.key, codes, dates.min().date(), dates.max().date(), tidy=True
        )
        both = both[both.index.get_level_values(1).isin(codes)]
        same = _open_interest(other).reindex(both.index).eq(both["stored"])
        if same.mean() > 0.5:  # ruff: ignore[magic-value-comparison] - most of them
            raise ValueError(_other_table(spec, source))

    def _ended_markets(
        self,
        spec: Dataset,
        options: Mapping[str, Any],
        first: pd.Timestamp,
        known: set[str],
    ) -> set[str]:
        """
        This method finds the markets asked for whose last report is before the look-back.

        The answer of an update cannot show that a file lacks them. The market
        listing can; it is asked for only when a filter needs it anyway, or a
        code in ``markets`` is not known.

        Args:
            spec (Dataset): The table.
            options (Mapping[str, Any]): The :meth:`get_data` arguments.
            first (pd.Timestamp): The file's first date.
            known (set[str]): The codes in the file or in the answer.

        Returns:
            set[str]: The other codes with a report on or after ``first``.
        """
        filters = [options.get(name) for name in ("search", *_LABELS)]
        filtered = any(values is not None for values in filters)
        codes = options.get("markets")
        asked = set() if codes is None else set(_codes(codes))
        if asked <= known and (asked or not filtered):
            return set()
        table = self.markets(spec.key, *filters)
        if asked:
            table = table[table["market_code"].isin(asked)]
        return set(table.loc[table["last_date"] >= first, "market_code"]) - known

    def _add_history(
        self,
        path: Path,
        spec: Dataset,
        options: Mapping[str, Any],
        stored: pd.DataFrame,
        fresh: pd.DataFrame,
        *,
        given: bool,
    ) -> pd.DataFrame:
        """
        This method fetches the markets that a file does not hold yet from the file's first date.

        Args:
            path (Path): The file, for the messages.
            spec (Dataset): The table.
            options (Mapping[str, Any]): The :meth:`get_data` arguments of the
                rows just fetched.
            stored (pd.DataFrame): The stored rows.
            fresh (pd.DataFrame): The rows just fetched.
            given (bool): Whether the caller chose ``start``; it is kept to
                then, and a warning names the markets it cuts.

        Returns:
            pd.DataFrame: The rows to store.
        """
        date_col, column = DATE_COLUMN, CODE_COLUMN
        if options.get("tidy"):
            date_col, column = "date", "market_code"
        first = stored[date_col].min()
        begin, _ = _bounds(options["start"], None)
        if begin is None or begin <= first:
            return fresh
        held = set(stored.get(column, []))
        found = set(fresh[column]) - held
        if not given:
            found |= self._ended_markets(spec, options, first, held | found)
        new = sorted(found)
        if not new:
            return fresh
        if given:
            _log.warning(
                "%s: %s new to the file, added from %s only; for their history since "
                "the file's first date run once with start=%r",
                path, _some(new), f"{begin:%Y-%m-%d}", f"{first:%Y-%m-%d}",
            )  # fmt: skip
            return fresh
        _log.info(
            "%s: %s new to the file; fetched from %s, its first date (for "
            "earlier reports run once with an earlier start)",
            path, _some(new), f"{first:%Y-%m-%d}",
        )  # fmt: skip
        every = dict.fromkeys(("search", *_LABELS))
        wider = {**options, **every, "start": first.date()}
        history = [
            self._fetch(spec.key, {**wider, "markets": codes})
            for codes in batched(new, _CODES_PER_REQUEST)
        ]
        return _join_markets(fresh, history, column)

    def update_csv(
        self,
        path: str | Path,
        report: str,
        lookback_days: int = 28,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method incrementally updates a CSV with new and revised reports.

        On the first run the full extract is written. Later runs re-fetch only
        from ``lookback_days`` before the last stored report date (the CFTC
        occasionally corrects recent weeks), but not from before the first
        one, then upsert on the key (report date and market code; in the tidy
        shape also measure, category, side and crop): new rows are appended
        and changed values overwrite stale ones; stored history is kept. A
        market that the file does not hold yet (added to ``markets``, or new
        to a search, commodity or group) is fetched from the file's first
        date, also if its last report is older than the look-back. The update
        is wrapkit's ``update_frame``: rows are sorted by the key (the date
        last in the tidy shape), the file has the same bytes on every run, and
        a stored file with other columns raises
        ``wrapkit.incremental.SchemaChangeError``.

        Use the same report, ``combined``, ``tidy`` and filters on every run.
        A file of another report raises ``ValueError``, and so does one of the
        report's other table (futures only or combined), which has the same
        columns. In the tidy shape no column names the table: the open
        interest of the weeks fetched again tells it, so figures of the other
        table further back in a file are not seen.

        Args:
            path (str | Path): CSV to create or update in place.
            report (str): A report family, table key or Socrata id.
            lookback_days (int): Days re-fetched before the last stored date.
            **kwargs (Any): Further :meth:`get_data` arguments (``markets``,
                ``group``, ``combined``, ``tidy``, ...). An explicit ``start``
                overrides the look-back, also for markets new to the file; a
                warning names them if it cuts their history.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        spec = _resolve(report, combined=bool(kwargs.get("combined")))
        tidy = bool(kwargs.get("tidy"))
        date_col = "date" if tidy else DATE_COLUMN
        options = dict(kwargs)
        for name in ("markets", "search", *_LABELS):
            # Read more than once below, which a generator does not allow.
            if not isinstance(options.get(name), (str, type(None))):
                options[name] = _as_list(options[name])
        stored = _stored_rows(path, date_col)
        if not stored.empty:
            header = pd.read_csv(path, nrows=0).columns
            _refuse_other_report(stored, header, spec, str(path))
            if "start" not in options:
                last = stored[date_col].max() - pd.Timedelta(days=lookback_days)
                options["start"] = max(last, stored[date_col].min()).date()
        fresh = self._fetch(report, options)
        if not stored.empty:
            if tidy:
                self._refuse_twin(stored, fresh, spec, str(path))
            fresh = self._add_history(
                path, spec, options, stored, fresh, given="start" in kwargs
            )
        keys, values, _ = self._key_value(fresh, tidy=tidy)
        result = update_frame(
            path,
            fresh,
            keys,
            [*keys[1:], date_col] if tidy else keys,
            value_cols=values,
            number_cols=_numeric(values),
            date_cols=(date_col,),
        )
        if result.created:
            _log.info("Created %s with %d rows", path, result.rows)
        elif not result.written:
            _log.info("%s is already up to date", path)
        else:
            _log.info(
                "Upserted %d new/revised rows into %s (%d rows total)",
                len(result.changes),
                path,
                result.rows,
            )
        return result.changes


def _error_text(resp: requests.Response) -> str:
    """
    This function extracts a short error message from a Socrata error answer.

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
