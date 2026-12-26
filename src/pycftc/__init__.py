"""
This module is the public package interface for :mod:`pycftc`.

This package wraps the CFTC Public Reporting Environment, which publishes the
Commitments of Traders (COT) reports: open interest in U.S. futures
markets broken down by trader category (commercials and non-commercials;
producers and merchants, swap dealers, managed money; dealers, asset managers,
leveraged funds; index traders). The implementation lives in
:mod:`pycftc.client` (the client), :mod:`pycftc.exceptions`,
:mod:`pycftc.reports` (the tables), :mod:`pycftc.fields` (field names),
:mod:`pycftc.query` (SoQL), :mod:`pycftc.labels` (commodities and groups),
:mod:`pycftc.frames`, :mod:`pycftc.incremental` and :mod:`pycftc.cli` (the
command line); the names most callers need are re-exported here, so ``from
pycftc import CotClient`` is enough.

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
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from pycftc.cli import main  # For re-exporting the CLI entry point
from pycftc.client import (
    BASE_URL,  # For re-exporting the API URL
    RATE_LIMIT,  # For re-exporting the rate limit
    TOKEN_ENVS,  # For re-exporting the token variables
    CotClient,  # For re-exporting the client
)
from pycftc.exceptions import RateLimitError  # For re-exporting the rate-limit error
from pycftc.fields import (
    UNITS,  # For re-exporting the units
    Field,  # For re-exporting the field record
    parse_field,  # For re-exporting the field-name parser
)
from pycftc.reports import (
    CODE_COLUMN,  # For re-exporting the market code column
    DATASETS,  # For re-exporting the dataset registry
    DATE_COLUMN,  # For re-exporting the report date column
    NAME_COLUMN,  # For re-exporting the market name column
    REPORTS,  # For re-exporting the report families
    Dataset,  # For re-exporting the dataset record
)

#: The package version (also in pyproject.toml and CITATION.cff).
__version__ = "0.3.0"

__all__ = [
    "BASE_URL",
    "CODE_COLUMN",
    "DATASETS",
    "DATE_COLUMN",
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
