"""This module reads the CFTC's field names into measure, trader category, side and crop year (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

import functools  # For memoising the field-name parser
import re  # For parsing field names
from typing import NamedTuple  # For the Field record


# --------------------------------------------------------------------------- #
# Field names
# --------------------------------------------------------------------------- #
class Field(NamedTuple):
    """
    This class says what one numeric COT column measures, decoded from its field name.

    Attributes:
        measure (str): ``positions`` (contracts held), ``change`` (change in
            positions since the previous report), ``pct_of_oi`` (percent of open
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


#: Unit of each measure of :class:`Field`. In the tidy shape ``positions`` and
#: ``change`` have the unit ``thousand bushels`` instead where the CFTC counts
#: them so: in grain markets of earlier years, such as corn (``002601``) until
#: December 1997.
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
    This function undoes the spelling slips in the CFTC's field names.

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
    This function splits the crop-year suffix off a field name.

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
    This function decodes a numeric COT column name into what it measures.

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
