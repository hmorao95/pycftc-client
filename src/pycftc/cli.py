"""
This module provides the command-line interface: the ``pycftc-client`` console script and ``python -m pycftc``.

A small :class:`_Cli` facade over :class:`~pycftc.client.CotClient` that
`python-fire <https://github.com/google/python-fire>`_ turns into subcommands.
:func:`cli` is the console-script entry point: it sets UTF-8 on redirected
output and runs :func:`main`.

Command line:
    pycftc-client markets --search wheat
    pycftc-client disaggregated --markets 067651 --start 2024 --tidy --out wti.csv
    pycftc-client update-csv grains.csv disaggregated --group agriculture --tidy
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For rewrapping redirected output as UTF-8
import re  # For splitting multi-value arguments
import sys  # For the standard streams
from pathlib import Path  # For the update_csv output path
from typing import TYPE_CHECKING, Any  # For type hints

import requests  # For catching request errors to report them cleanly

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.cli import (
    as_text,  # For the parser that keeps arguments as text
    resolve_out,  # For routing bare output filenames into outputs/
    run,  # For running Fire with clean error reporting
    set_parse_fns,  # For attaching the parsers to the commands
)
from wrapkit.io import write_frame  # For writing a result to a file
from wrapkit.log import configure_logging  # For the CLI's console and log-file handlers

from pycftc.client import CotClient, _log  # For the default client and its logger
from pycftc.fields import parse_field  # For picking the main columns by field name
from pycftc.incremental import _last_date  # For the last stored report date
from pycftc.reports import (
    CODE_COLUMN,  # For the market code column
    DATE_COLUMN,  # For the report date column
    NAME_COLUMN,  # For the market name column
)

if TYPE_CHECKING:
    import pandas as pd  # For the DataFrame type


# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pycftc_cli_handler"


def _main_columns(frame: pd.DataFrame) -> list[str]:
    """
    This function picks the columns the CLI prints for a wide frame.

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
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy", "combined")

# CLI arguments kept as typed: python-fire would read ``002602`` as invalid
# Python, ``067651,023651`` as a tuple, ``1234-5678`` as a subtraction and
# ``2026.10`` as the number 2026.1.
_RAW_TEXT_ARGS = (
    "report",
    "dataset",
    "markets",
    "start",
    "end",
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
    This function splits a CLI multi-value argument.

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
    This class is the command-line facade over :class:`CotClient`, exposed through python-fire.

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
        This method sets up CLI logging and a default :class:`CotClient`.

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
        This method renders a frame as text, or writes it to ``out``.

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
        This method lists the COT report tables.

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
        This method lists a report's markets.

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
        This method describes a report's columns.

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
        This method fetches a report and prints it or writes it to ``out``.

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
        This method fetches the legacy report: commercial and non-commercial traders.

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
        This method fetches the disaggregated report: producers, swap dealers, managed money.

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
        This method fetches the Traders in Financial Futures report.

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
        This method fetches the supplemental (commodity index traders) report.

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
        This method runs a SoQL query against any table on the portal.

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
        This method incrementally updates a CSV and reports the row count.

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
        # --start applies until the file holds a report date: a missing or
        # header-only CSV is still a first run.
        date_col = "date" if tidy else DATE_COLUMN
        if start and _last_date(Path(path), date_col) is None:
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
    This function runs the Fire-generated command-line interface.

    An expected error (unknown report, bad date, a search without a match,
    HTTP failure) prints a concise ``Error: ...`` message on stderr and exits
    with code 1 (a :class:`SystemExit`); the traceback goes to the log.
    """
    run(
        _Cli,
        name="pycftc-client",
        logger=_log,
        expected=(ValueError, RuntimeError, requests.RequestException),
        bool_flags=_BOOL_FLAGS,
    )


def _utf8_pipes() -> None:
    """
    This function writes UTF-8 to stdout and stderr when they are pipes or files.

    On Windows, Python writes to a pipe or a file in the ANSI code page
    (cp1252), so text outside it piped to another program or redirected to a
    file arrives garbled. An interactive console is left alone: Python already
    writes Unicode to it. The original streams are changed, as colorama
    (imported with colorlog) wraps ``sys.stdout`` on Windows and writes
    through to them.
    """
    for stream in (sys.__stdout__, sys.__stderr__):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")


def cli() -> None:
    """
    This function runs the ``pycftc-client`` console script (and ``python -m pycftc``).

    The console-script wrapper passes the entry point's return value to
    ``sys.exit``; this returns ``None``, so a successful command exits 0
    after Fire has printed its output. Piped output is UTF-8.
    """
    _utf8_pipes()
    main()
