"""
Module entry point enabling ``python -m pycftc``.

Running the package as a module delegates to :func:`pycftc.core.main`, which
launches the Fire-generated command-line interface, the same as the
``pycftc-client`` console script.
"""

from __future__ import annotations

from pycftc.core import main

if __name__ == "__main__":
    main()
