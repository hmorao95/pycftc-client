"""
Public package interface for :mod:`pycftc`.

This package wraps the CFTC Public Reporting Environment, which publishes the
weekly Commitments of Traders (COT) reports: open interest in U.S. futures
markets broken down by trader category (commercials and non-commercials;
producers and merchants, swap dealers, managed money; dealers, asset managers,
leveraged funds; index traders). The implementation lives in
:mod:`pycftc.core`; the names most callers need are re-exported here, so
``from pycftc import CotClient`` is enough.

Exports:
    CotClient: The client for report listings, markets and positions.
    Dataset: Immutable description of one report table.
    DATASETS: The report tables by key (``legacy``, ``disaggregated_combined``, ...).
    REPORTS: The report families (``legacy``, ``disaggregated``, ``tff``,
        ``supplemental``).
    Field: What a numeric column measures (measure, category, side, crop).
    parse_field: Decode a CFTC field name into a :class:`Field`.
    UNITS: The unit of each measure.
    DATE_COLUMN: The report-date column of the wide frames.
    CODE_COLUMN: The market-code column of the wide frames.
    NAME_COLUMN: The market-name column of the wide frames.
    BASE_URL: Root of the Public Reporting Environment.
    RATE_LIMIT: The portal's request limit, enforced by every client.
    RateLimitError: Raised when a client is asked to go faster than
        ``RATE_LIMIT``.
    TOKEN_ENVS: Environment variables read for an optional app token.
    DEFAULT_CACHE_DIR: Default ``cache_dir`` (``~/.cache/pycftc``); pass
        ``cache_dir=None`` instead to turn the on-disk cache off.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations

from pycftc.core import (
    BASE_URL,
    CODE_COLUMN,
    DATASETS,
    DATE_COLUMN,
    DEFAULT_CACHE_DIR,
    NAME_COLUMN,
    RATE_LIMIT,
    REPORTS,
    TOKEN_ENVS,
    UNITS,
    CotClient,
    Dataset,
    Field,
    RateLimitError,
    main,
    parse_field,
)

__all__ = [
    "BASE_URL",
    "CODE_COLUMN",
    "DATASETS",
    "DATE_COLUMN",
    "DEFAULT_CACHE_DIR",
    "NAME_COLUMN",
    "RATE_LIMIT",
    "REPORTS",
    "TOKEN_ENVS",
    "UNITS",
    "CotClient",
    "Dataset",
    "Field",
    "RateLimitError",
    "main",
    "parse_field",
]
