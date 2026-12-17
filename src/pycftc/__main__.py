"""
Run the command-line interface as ``python -m pycftc``.

The ``pycftc-client`` console script runs the same :func:`pycftc.cli.cli`.
"""

from pycftc.cli import cli

if __name__ == "__main__":
    cli()
