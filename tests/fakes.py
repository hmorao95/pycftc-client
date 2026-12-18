"""
This module provides fakes shared by the tests: an in-memory Socrata service and a fake HTTP session.

The fake service answers with metadata, rows and market listings trimmed from
live answers of the CFTC Public Reporting Environment (``tests/fixtures``).
"""

from __future__ import annotations  # For postponed evaluation of annotations

import copy  # For fresh copies of the fixtures
import json  # For reading and serving the fixtures
import re  # For parsing the SoQL filters
from pathlib import Path  # For the fixture directory
from typing import TYPE_CHECKING, Any, cast  # For type hints and casts

import requests  # For the session type in casts

from pycftc import (
    DATASETS,  # For the dataset registry
    REPORTS,  # For the report families
    CotClient,  # For the client the fakes build
    reports,  # For resolving a report name
)

if TYPE_CHECKING:
    pass


FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> Any:
    """This function reads one fixture."""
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
    """This function applies the market-code and date parts of a ``$where`` clause to a row."""
    date = row["report_date_as_yyyy_mm_dd"][:19]
    if (m := _CODES.search(where)) and row[
        "cftc_contract_market_code"
    ] not in re.findall(r"'([^']*)'", m[1]):
        return False
    if (m := _FROM.search(where)) and date < m[1]:
        return False
    return not ((m := _UNTIL.search(where)) and date >= m[1])


class FakeSocrata:
    """This class is an in-memory stand-in for the Public Reporting Environment."""

    def __init__(self) -> None:
        """This method sets up the fake."""
        self.rows: dict[str, Any] = {k: _load(v) for k, v in _ROW_FILES.items()}
        self.rows["yw9f-hn96"] = []
        self.markets: list[dict[str, Any]] = _load("markets_disaggregated.json")
        self.calls: list[tuple[str, dict[str, str]]] = []

    def wheres(self) -> list[str]:
        """This method returns the ``$where`` clauses of the data requests so far."""
        return [p["$where"] for path, p in self.calls if "$where" in p]

    def data_calls(self) -> list[dict[str, str]]:
        """This method returns the parameters of the row (not grouped) requests so far."""
        return [
            p
            for path, p in self.calls
            if path.startswith("resource/") and "$group" not in p
        ]

    def request(self, path: str, params: Any = ()) -> Any:
        """This method answers one request like the portal would."""
        query = dict(params)
        self.calls.append((path, query))
        if path.startswith("api/views/"):
            dataset_id = path.removeprefix("api/views/").removesuffix(".json")
            return _META_BY_FAMILY[DATASETS[reports._resolve(dataset_id).key].report]
        dataset_id = path.removeprefix("resource/").removesuffix(".json")
        rows = self.markets if "$group" in query else self.rows[dataset_id]
        if not isinstance(rows, list):
            return rows
        if "$where" in query and "$group" not in query:
            rows = [r for r in rows if _matches(r, query["$where"])]
        offset, limit = int(query["$offset"]), int(query["$limit"])
        return copy.deepcopy(rows[offset : offset + limit])


class FakeResponse:
    """This class is a minimal stand-in for :class:`requests.Response`."""

    def __init__(self, status: int, body: Any = None, text: str = "") -> None:
        """This method sets up the fake."""
        self.status_code = status
        self._body = body
        self.text = text if body is None else json.dumps(body)
        self.reason = "Reason"
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        """This method returns the decoded body, or fails like a non-JSON answer."""
        if self._body is None:
            msg = "not JSON"
            raise ValueError(msg)
        return self._body


class FakeSession:
    """This class answers GETs from a queue of responses and records the calls."""

    def __init__(self, *responses: FakeResponse) -> None:
        """This method sets up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """This method returns the next queued response."""
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def _session_client(session: FakeSession, **kwargs: Any) -> CotClient:
    """This function builds a client on a fake session, throttled at the portal's limit."""
    return CotClient(
        requests_per_second=None,
        session=cast("requests.Session", session),
        **kwargs,
    )
