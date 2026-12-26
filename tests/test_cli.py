"""This module tests :mod:`pycftc.cli`: the Fire commands and the entry point."""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For reading the printed JSON
import sys  # For the command-line arguments and streams
from pathlib import Path  # For the temporary output paths
from typing import TYPE_CHECKING, Any  # For type hints

import fire  # For driving the CLI facade
import pandas as pd  # For building the test frames
import pytest  # For parametrising and raises
from wrapkit.incremental import SchemaChangeError  # For the refused header-only file

from pycftc import CODE_COLUMN, DATE_COLUMN, NAME_COLUMN  # For the column names
from pycftc import cli as cli_module  # For the CLI facade and entry points
from tests.fakes import FakeSocrata  # For the fake Socrata service

if TYPE_CHECKING:
    pass


def test_cli_browsing(cli: Any) -> None:
    """This function checks the CLI's browsing commands."""
    assert "kh3c-gbw2" in fire.Fire(cli, command=["datasets"])
    listing = fire.Fire(cli, command=["markets", "--search", "brent;corn"])
    assert "06765T" in listing
    assert "002602" in listing
    assert "names" not in listing
    assert "Prod_Merc_Positions_Long_Old" in fire.Fire(
        cli, command=["columns", "disaggregated", "--combined"]
    )


def test_cli_get_data_and_out(cli: Any, tmp_path: Path, fake: FakeSocrata) -> None:
    """This function checks the CLI's get-data command and its ``--out`` option."""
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
    """This function checks the CLI's report commands."""
    fire.Fire(cli, command=[*command, "--out", "x.csv"])
    assert fake.wheres() == [where]
    assert f"resource/{dataset_id}.json" in [p for p, _ in fake.calls]


def test_cli_query(cli: Any, fake: FakeSocrata) -> None:
    """This function checks the CLI's query command."""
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
    """This function checks the CLI's update-csv command."""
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
    # On later runs the look-back applies, not --start, up to the first date.
    assert fake.wheres()[-1].endswith(
        "report_date_as_yyyy_mm_dd >= '2026-10-20T00:00:00'"
    )


@pytest.mark.parametrize("tidy", [False, True])
def test_cli_update_csv_start_applies_to_header_only_file(
    cli: Any, tmp_path: Path, fake: FakeSocrata, *, tidy: bool
) -> None:
    """This function checks that a CSV holding only a header is a first run, so ``--start`` applies, and that its columns are checked."""
    out = tmp_path / "outputs"
    out.mkdir()
    column = "date" if tidy else DATE_COLUMN
    tail = ["disaggregated", "--markets", "067651", *(["--tidy"] if tidy else [])]
    fire.Fire(cli, command=["update-csv", "full.csv", *tail])
    header = (out / "full.csv").read_text(encoding="utf-8").splitlines()[0]
    (out / "wti.csv").write_text(header + "\n", encoding="utf-8")
    fire.Fire(cli, command=["update-csv", "wti.csv", *tail, "--start", "2026-10-27"])
    assert fake.wheres()[-1].endswith(
        "report_date_as_yyyy_mm_dd >= '2026-10-27T00:00:00'"
    )
    assert not pd.read_csv(out / "wti.csv").empty
    (out / "other.csv").write_text(f"{column},{CODE_COLUMN}\n", encoding="utf-8")
    with pytest.raises(SchemaChangeError):
        fire.Fire(
            cli, command=["update-csv", "other.csv", *tail, "--start", "2026-10-27"]
        )
    assert (out / "other.csv").read_text(
        encoding="utf-8"
    ) == f"{column},{CODE_COLUMN}\n"


@pytest.mark.parametrize("option", ["--commodity", "--group", "--markets"])
def test_cli_refuses_an_empty_filter(
    cli: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    option: str,
) -> None:
    """This function checks that a filter left empty, as by an unset shell variable, writes no file."""
    argv = ["pycftc-client", "update-csv", "x.csv", "disaggregated", option, ""]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main()
    assert excinfo.value.code == 1
    assert f"Error: {option[2:]} was given but holds no" in capsys.readouterr().err
    assert not (tmp_path / "outputs" / "x.csv").exists()


def test_cli_keeps_a_month_as_typed(
    cli: Any, fake: FakeSocrata, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that 2026.10 stays October: as a number it is 2026.1, read as January."""
    argv = ["pycftc-client", "tff", "--start", "2026.10", "--end", "2026.10"]
    monkeypatch.setattr(sys, "argv", argv)
    cli_module.main()
    assert fake.wheres()[-1] == (
        "report_date_as_yyyy_mm_dd >= '2026-10-01T00:00:00' "
        "AND report_date_as_yyyy_mm_dd < '2026-11-01T00:00:00'"
    )


def test_split() -> None:
    """This function checks the splitting of multi-value arguments."""
    assert cli_module._split(None) is None
    assert cli_module._split("a; b;;") == ["a", "b"]
    assert cli_module._split("067651,023651;06765T", ",;") == [
        "067651",
        "023651",
        "06765T",
    ]


def test_main_turns_errors_into_exit_code(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that main turns errors into an exit code."""
    monkeypatch.setattr(sys, "argv", ["pycftc-client", "get-data", "nope"])
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main()
    assert excinfo.value.code == 1
    assert "Error: Unknown report 'nope'" in capsys.readouterr().err


def test_main_runs_and_logs_to_file(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that main runs and logs to a file."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "tff", "--start", "2026", "--log-file", "run.log", "--log-level", "info"],
    )
    cli_module.main()
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert "tff: fetched 2 rows" in log


def test_main_columns() -> None:
    """This function checks the main columns the CLI prints."""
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
    assert cli_module._main_columns(frame) == [
        DATE_COLUMN,
        CODE_COLUMN,
        NAME_COLUMN,
        "open_interest_all",
    ]


def test_cli_entry_point_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that ``cli()`` sets UTF-8 pipes, runs ``main()`` and returns None (exit 0)."""
    calls: list[str] = []
    monkeypatch.setattr(cli_module, "_utf8_pipes", lambda: calls.append("pipes"))
    monkeypatch.setattr(cli_module, "main", lambda: calls.append("main"))
    assert cli_module.cli() is None  # type: ignore[func-returns-value]
    assert calls == ["pipes", "main"]


def test_utf8_pipes(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that redirected streams are switched to UTF-8; a console is left alone."""

    class Stream:
        """This class is a stand-in for a text stream."""

        def __init__(self, *, tty: bool) -> None:
            self.tty = tty
            self.encoding = "cp1252"

        def isatty(self) -> bool:
            return self.tty

        def reconfigure(self, encoding: str) -> None:
            self.encoding = encoding

    piped, console = Stream(tty=False), Stream(tty=True)
    monkeypatch.setattr("pycftc.cli.io.TextIOWrapper", Stream)
    monkeypatch.setattr(sys, "__stdout__", piped)
    monkeypatch.setattr(sys, "__stderr__", console)
    cli_module._utf8_pipes()
    assert piped.encoding == "utf-8"
    assert console.encoding == "cp1252"
