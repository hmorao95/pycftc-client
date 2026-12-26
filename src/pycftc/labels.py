"""
This module matches markets with commodity, subgroup and group filters (no HTTP).

A market belongs to the commodity, subgroup and group it is listed under now.
Its rows may say otherwise: the CFTC changes commodity names, and it publishes
some markets without a subgroup and group. Comparing the rows alone would cut
such a market's history, or miss it.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING, NamedTuple  # For type hints and the match record

import pandas as pd  # For the listing frames

from pycftc.reports import (
    _LABELS,  # For the columns of the label filters
    CODE_COLUMN,  # For the market code column
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Mapping, Sequence  # For argument types

# The most markets a message names.
_MAX_NAMED = 10


class _LabelMatch(NamedTuple):
    """
    This class holds the markets that pass a filter on labels.

    Attributes:
        chosen (list[str]): The codes that pass.
        also (dict[str, list[str]]): For each filter's column, the chosen
            codes with rows that hold another value or none.
        without (list[str]): The codes that do not pass although some of
            their rows hold the values asked for.
        reasons (list[str]): What a caller could expect and does not get, as
            the end of the sentence "the filter leaves out ...".
    """

    chosen: list[str]
    also: dict[str, list[str]]
    without: list[str]
    reasons: list[str]


def _complete_labels(listing: pd.DataFrame) -> pd.DataFrame:
    """
    This function gives each market code its commodity, subgroup and group.

    They are the latest the CFTC published for the code. It publishes some
    markets without a subgroup and group (the E-mini S&P 500 among them);
    these get the value that every other market of the same commodity has, by
    the code's latest commodity name first and its earlier ones next. A value
    that this does not settle stays empty.

    Args:
        listing (pd.DataFrame): The market listing, one row per code and set
            of names, sorted by code and last date.

    Returns:
        pd.DataFrame: The columns of ``_LABELS``, indexed by market code.
    """
    commodity, *classes = _LABELS.values()
    by_code = listing.groupby(CODE_COLUMN)
    labels = by_code[[commodity, *classes]].last().astype(object)
    for column in classes:
        published = listing.dropna(subset=[commodity, column])
        known = published.groupby(commodity)[column].agg(lambda s: list(s.unique()))
        for code in labels.index[labels[column].isna()]:
            names = by_code.get_group(code)[commodity].dropna()
            found = [known[n] for n in reversed(list(names)) if n in known.index]
            if found and len(found[0]) == 1:
                labels.loc[code, column] = found[0][0]
    return labels


def _match_labels(
    listing: pd.DataFrame, table: pd.DataFrame, labels: Mapping[str, Sequence[str]]
) -> _LabelMatch:
    """
    This function finds the markets that pass the label filters and where their rows disagree.

    Args:
        listing (pd.DataFrame): The market listing as published, one row per
            code and set of names.
        table (pd.DataFrame): The markets with their present labels, indexed
            by code.
        labels (Mapping[str, Sequence[str]]): The filters given
            (``commodity``, ``subgroup``, ``group``) and their upper-case
            values.

    Returns:
        _LabelMatch: The markets.
    """
    given = list(labels)
    now, rows = pd.DataFrame(index=table.index), pd.DataFrame(index=listing.index)
    for name, wanted in labels.items():
        now[name] = table[name].astype("string").str.upper().isin(wanted)
        rows[name] = listing[_LABELS[name]].astype("string").str.upper().isin(wanted)
    chosen = set(now.index[now.all(axis=1)])
    without = sorted(set(listing.loc[rows.all(axis=1), CODE_COLUMN]) - chosen)
    reasons = []
    if without:
        present = [
            repr(table.loc[code, name])
            for code in without
            for name in given
            if not now.loc[code, name]
        ]
        reasons.append(
            f"{_some(without)}, once listed so and now under "
            f"{_some(list(dict.fromkeys(present)))}"
        )
    # A subgroup or group that is not known fits none; the rest does.
    possible = now | table[given].isna()
    if unlabelled := sorted(set(now.index[possible.all(axis=1)]) - chosen):
        names = [f"{code} ({table.loc[code, 'commodity']})" for code in unlabelled]
        reasons.append(
            f"{_some(names)}, published without a subgroup or group (ask for such "
            "markets by their codes)"
        )
    also = {
        _LABELS[name]: sorted(chosen & set(listing.loc[~rows[name], CODE_COLUMN]))
        for name in given
    }
    return _LabelMatch(sorted(chosen), also, without, reasons)


def _some(items: Sequence[str]) -> str:
    """
    This function lists the first items of a message and counts the rest.

    Args:
        items (Sequence[str]): What to name.

    Returns:
        str: The items, such as ``"001602, 002602"`` or ``"001602 and 3 more"``.
    """
    rest = len(items) - _MAX_NAMED
    return ", ".join(items[:_MAX_NAMED]) + (f" and {rest} more" if rest > 0 else "")
