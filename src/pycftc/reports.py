"""
This module holds the registry of the Commitments of Traders tables on the CFTC Public Reporting Environment (no HTTP).

:data:`DATASETS` describes the seven tables (four report families, futures
only or futures and options combined); :data:`DATE_COLUMN`,
:data:`CODE_COLUMN` and :data:`NAME_COLUMN` name the columns they share.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For recognising Socrata dataset ids
from dataclasses import dataclass  # For the immutable Dataset record

#: The report date: the day the positions are as of, a Tuesday until 8 December
#: 2026 (with few exceptions), a Monday or a Wednesday since.
DATE_COLUMN = "report_date_as_yyyy_mm_dd"

#: The CFTC contract market code, stable across a market's renames (but six
#: grain markets got a new one in January 1998).
CODE_COLUMN = "cftc_contract_market_code"

#: The market and exchange name as published in that report.
NAME_COLUMN = "market_and_exchange_names"


# The label filters, and the column each is compared with.
_LABELS = {
    "commodity": "commodity_name",
    "subgroup": "commodity_subgroup_name",
    "group": "commodity_group_name",
}

# The trader categories that only this report family has.
_CATEGORIES = {
    "legacy": {"commercial", "noncommercial"},
    "disaggregated": {"producer_merchant", "swap_dealer", "managed_money"},
    "tff": {"dealer", "asset_manager", "leveraged_funds"},
    "supplemental": {
        "index_traders",
        "commercial_ex_index",
        "noncommercial_ex_index",
    },
}

# The column that says which table a row is from: "FutOnly" or "Combined"
# (not in the supplemental report, which is combined only).
_TABLE_COLUMN = "futonly_or_combined"

# A Socrata dataset id: two groups of four lower-case letters or digits.
_DATASET_ID = re.compile(r"^[a-z0-9]{4}-[a-z0-9]{4}$")


# --------------------------------------------------------------------------- #
# Report registry
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Dataset:
    """
    This class describes one COT report table on the Public Reporting Environment.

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
    This function turns a report name, table key or Socrata id into its :class:`Dataset`.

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


def _twin(spec: Dataset) -> Dataset | None:
    """
    This function returns the table with the same report and the other choice of ``combined``.

    Args:
        spec (Dataset): A table.

    Returns:
        Dataset | None: Its twin; ``None`` for the supplemental report, which
        has one table.
    """
    others = [d for d in DATASETS.values() if d.report == spec.report and d != spec]
    return others[0] if others else None


def _dataset_id(dataset: str) -> str:
    """
    This function turns a table key or any Socrata id on the portal into the id.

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
