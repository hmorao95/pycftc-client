"""This module tests :mod:`pycftc` itself: the version and the public names."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the repository files
from typing import TYPE_CHECKING  # For the type-checking-only import block

import pycftc  # For the version and the public names

if TYPE_CHECKING:
    pass


def test_version_matches_citation() -> None:
    """This function checks that the version in pyproject.toml and CITATION.cff agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation


def test_package_version() -> None:
    """This function checks that ``pycftc.__version__`` is the version in pyproject.toml."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    assert pycftc.__version__ == pyproject.split('version = "', 1)[1].split('"', 1)[0]


def test_public_names() -> None:
    """This function checks that every exported name is importable from the package."""
    assert sorted(pycftc.__all__) == [
        "BASE_URL",
        "CODE_COLUMN",
        "CotClient",
        "DATASETS",
        "DATE_COLUMN",
        "Dataset",
        "Field",
        "NAME_COLUMN",
        "RATE_LIMIT",
        "REPORTS",
        "RateLimitError",
        "TOKEN_ENVS",
        "UNITS",
        "main",
        "parse_field",
    ]
    for name in pycftc.__all__:
        assert hasattr(pycftc, name)
