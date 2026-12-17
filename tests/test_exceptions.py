"""Tests for :mod:`pycftc.exceptions`."""

from __future__ import annotations

from wrapkit import http

from pycftc import RateLimitError, exceptions


def test_rate_limit_error_is_wrapkits() -> None:
    """RateLimitError is re-exported from wrapkit."""
    assert RateLimitError is http.RateLimitError is exceptions.RateLimitError
