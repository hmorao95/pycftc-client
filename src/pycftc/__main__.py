"""
This module runs the command-line interface as ``python -m pycftc``.

The ``pycftc-client`` console script runs the same :func:`pycftc.cli.cli`.
"""

from pycftc.cli import cli  # For the console script run by ``python -m``

if __name__ == "__main__":
    cli()
