# cftc-cot-api

[![CI](https://github.com/hmorao95/cftc-cot-api/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/cftc-cot-api/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A small, typed Python wrapper for the
[Commitments of Traders](https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm)
(COT) reports of the U.S. Commodity Futures Trading Commission (CFTC).

Every Friday the CFTC publishes, for each U.S. futures market, the open
interest as of the Tuesday before, broken down by trader category: commercials
and non-commercials; producers and merchants, swap dealers and managed money;
dealers, asset managers and leveraged funds; index traders. Its Public
Reporting Environment serves the reports through a keyless Socrata API. This
wrapper handles its habits for you:

- Reads the legacy, disaggregated, Traders in Financial Futures (TFF) and
  supplemental (commodity index traders) reports, futures only or combined
  with options, into typed `pandas` DataFrames, **paging** through long
  histories automatically.
- Filters by market code, market-name search, commodity, subgroup, group and
  report dates. Market names change (`CRUDE OIL, LIGHT SWEET` became
  `WTI-PHYSICAL` in 2022) but codes do not, so a name search resolves to
  codes and returns a market's **whole history**.
- Returns the wide frame as the CFTC publishes it (one row per market and
  week, numbers as numbers), or a **tidy long frame** with the measure, trader
  category, side (long, short, spread) and crop year decoded from the CFTC's
  irregular field names, plus units.
- Lists the markets of each report with every name they have had, and the
  columns of each report with what each one measures.
- Runs any SoQL query, returns polars on request, exports to
  CSV/Excel/Parquet/JSON and keeps a CSV current with incremental upserts.
- Caches raw JSON answers on disk (12 h), throttles requests and retries
  throttled or failed calls.

No API key is needed. An optional Socrata app token raises the rate limits.

## Quickstart

You need [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/) installed.

```bash
git clone https://github.com/hmorao95/cftc-cot-api.git
cd cftc-cot-api
uv sync

# Energy and grain markets, with their codes
uv run cftc-cot-api markets --search "wti-physical;brent last day;nat gas nyme;corn - chicago"

# Managed-money and producer positions in WTI since 2020, tidy, saved to outputs/
uv run cftc-cot-api disaggregated --markets 067651 --start 2020 --tidy --out wti.csv
```

A bare output filename is written into the repo's `outputs/` folder (its
contents are gitignored). Pass a path with a directory to write elsewhere.

The package is not on PyPI. It depends on
[wrapkit](https://github.com/hmorao95/wrapkit), which is installed from GitHub
by tag, so install it from a clone (as above) or from GitHub. The import name
is `pycftc`.

## Usage from Python

```python
from pycftc import CotClient

cot = CotClient()

# Reports and markets
cot.datasets()  # the seven tables and their Socrata ids
cot.markets(search="crude")  # disaggregated markets with "crude" in any name
cot.markets("legacy", group="agriculture", subgroup="grains")
cot.columns("disaggregated")  # each column, its CFTC title and what it measures

# Disaggregated report: WTI, Brent (NYMEX), Henry Hub natural gas
energy = cot.disaggregated(["067651", "06765T", "023651"], start="2010")

# Legacy report, futures and options combined, found by name
corn = cot.legacy(search="corn - chicago", start="2024", combined=True)

# The same in the tidy long shape
wheat = cot.disaggregated(search="wheat-srw", start="2015", tidy=True)

# Financial futures and the commodity index traders
spx = cot.tff("13874A", start="2024-Q1", end="2024-Q2")
cit = cot.supplemental(commodity=["corn", "wheat", "soybeans"], tidy=True)

# Any SoQL query
cot.query(
    "disaggregated",
    select="commodity_name, count(*) as reports",
    group="commodity_name",
)

# Export and incremental update
cot.to_parquet("grains.parquet", "disaggregated", group="agriculture", start="2020")
cot.update_csv("energy.csv", "disaggregated", markets=["067651", "023651"], tidy=True)
```

A single string is one value; pass a list for several. Filters combine with
AND; `search` and `markets` together keep the searched markets among those
codes.

Net positions are one pivot away in the tidy shape:

```python
mm = wheat[(wheat["measure"] == "positions") & (wheat["category"] == "managed_money")]
mm = mm[mm["crop"] == "all"].pivot(index="date", columns="side", values="value")
mm["net"] = mm["long"] - mm["short"]
```

## Data

### Reports

| Method | Table key (`combined=True`) | Socrata id | Since | Trader categories |
|---|---|---|---|---|
| `legacy` | `legacy` (`legacy_combined`) | `6dca-aqww` (`jun7-fc8e`) | 1986 (1995) | `commercial`, `noncommercial` |
| `disaggregated` | `disaggregated` (`disaggregated_combined`) | `72hh-3qpy` (`kh3c-gbw2`) | June 2006 | `producer_merchant`, `swap_dealer`, `managed_money`, `other_reportable` |
| `tff` | `tff` (`tff_combined`) | `gpe5-46if` (`yw9f-hn96`) | June 2006 | `dealer`, `asset_manager`, `leveraged_funds`, `other_reportable` |
| `supplemental` | `supplemental` (combined only) | `4zgm-a668` | 2006 | `index_traders`, `commercial_ex_index`, `noncommercial_ex_index` |

Every report also has `total_reportable` and `nonreportable` (small traders)
positions, and `all` for the market as a whole (open interest, all traders).
The disaggregated report covers agricultural and natural-resource markets
(energy, metals); TFF the financial ones; the legacy report all of them; the
supplemental report thirteen agricultural markets. `get_data(report, ...)`
reads any of them by family name, table key or Socrata id.

In the supplemental report the commercial and non-commercial categories leave
the index traders out (the CFTC's `NoCIT` columns); its totals include them.

### Markets

`markets(report, search, commodity, subgroup, group)` returns one row per
CFTC contract market code: `market_code`, the latest `market` name,
`commodity`, `subgroup`, `group`, `first_date`, `last_date`, `reports` (the
number of weekly reports) and `names` (every name the code has had, newest
first). `search` matches any of those names or the code, ignoring case.

Some codes for energy and agricultural markets:

| Market | Code |
|---|---|
| WTI crude oil (NYMEX, `WTI-PHYSICAL`) | `067651` |
| WTI crude oil (ICE Futures Europe) | `067411` |
| Brent crude oil (NYMEX, `BRENT LAST DAY`) | `06765T` |
| Natural gas, Henry Hub (NYMEX, `NAT GAS NYME`) | `023651` |
| Corn (CBOT) | `002602` |
| Wheat, soft red winter (CBOT) | `001602` |
| Wheat, hard red winter (CBOT, formerly Kansas City) | `001612` |
| Soybeans (CBOT) | `005602` |

ICE Futures Europe's Brent contract is not in the COT reports (the UK
regulator oversees it); use NYMEX Brent or ICE's own Commitments of Traders.

### What the columns measure

`parse_field(name)` decodes a CFTC field name into a `Field` of `measure`,
`category`, `side` and `crop`; `columns(report)` applies it to every column.

| `measure` | What | `unit` |
|---|---|---|
| `positions` | contracts held (open interest when `category` is `all`) | `contracts` |
| `change` | change in positions since the week before | `contracts` |
| `pct_of_oi` | percent of open interest | `percent` |
| `traders` | number of reportable traders | `traders` |
| `concentration_gross`, `concentration_net` | percent of open interest held by the largest four (`top_4`) or eight (`top_8`) traders | `percent` |

`side` is `long`, `short`, `spread` or `all`; `crop` is `all`, `old` or
`other` (the legacy and disaggregated reports split agricultural markets by
crop year; for markets without crop years `old` usually repeats `all` and
`other` is zero).
Contract sizes differ by market: see the wide frame's `contract_units`
(`(CONTRACTS OF 1,000 BARRELS)`).

## Output shapes

### Wide output

The default frame is one row per market and report date, as the CFTC
publishes it: every field under its CFTC name in lower case (misspellings
included, such as `noncomm_postions_spread_all`), measures as float64,
`report_date_as_yyyy_mm_dd` (the Tuesday the positions are as of) as a
timestamp, codes trimmed. Rows are sorted by date, then market code.

### Tidy output

`tidy=True` returns the long shape shared by these wrappers:

| Column | Holds |
|---|---|
| `date` | the report date (`datetime64[ns]`) |
| `market_code`, `market` | the CFTC contract market code and the name published that week |
| `measure`, `category`, `side`, `crop` | what the value measures (see above) |
| `value` | float; empty cells are dropped |
| `unit` | `contracts`, `percent` or `traders` |

Rows are sorted by market code, measure, category, side and crop, then date,
so a market's series stays together across renames.

### Polars

With the extra installed (`cftc-cot-api[polars]`), `as_polars=True` on the
report methods returns a `polars.DataFrame`, with or without `tidy`.

### Incremental updates

`update_csv(path, report, ...)` keeps a CSV of any report, wide or tidy. The
first run writes the full extract (from `start`, if given); later runs
re-fetch from `lookback_days` (28 by default) before the last stored report
date, upsert on the report date and market code (in the tidy shape also
measure, category, side and crop) and leave the file untouched when nothing
changed. It returns only the new or revised rows. Use the same filters on
every run. `new_observations(existing, report, ...)` returns that delta for a
DataFrame or CSV path without writing anything.

```python
cot.update_csv("grains.csv", "legacy", group="agriculture", start="2000", tidy=True)
delta = cot.new_observations(
    "grains.csv", "legacy", group="agriculture", start="2026-10", tidy=True
)
```

## App token

The API works without a key. A [Socrata app token](https://dev.socrata.com/docs/app-tokens.html)
raises the anonymous rate limit. The CFTC does not issue its own; a token
registered on a Socrata account should work, since Socrata tokens are not
tied to one portal. Put it in the `CFTC_APP_TOKEN` (or
`SODA_APP_TOKEN`) environment variable, or pass `CotClient(app_token=...)`.
It is sent in the `X-App-Token` header, never in the URL, never logged and
never part of a cache file name; the package logger and the HTTP loggers mask
it should it ever appear.

## Cache

Raw JSON answers are cached on disk and reused for `cache_ttl_hours` (12 by
default, so a cached Friday-morning answer does not hide the afternoon's
release for long). `cache_dir` chooses where:

```python
from pycftc import DEFAULT_CACHE_DIR, CotClient

CotClient()  # default: ~/.cache/pycftc
CotClient(cache_dir=DEFAULT_CACHE_DIR)  # the same, spelled out
CotClient(cache_dir="my_cache")  # a directory of your choice
CotClient(cache_dir=None)  # no on-disk cache
```

The default directory is resolved when the client is built. The CLI always
caches in the default directory.

## Request limits

The portal's [robots.txt](https://publicreporting.cftc.gov/robots.txt) sets
`Crawl-delay: 1`: one request per second (read 5 December 2026). Socrata
publishes no number; requests without an app token are throttled per IP
([app tokens](https://dev.socrata.com/docs/app-tokens.html)). The limit is
`pycftc.RATE_LIMIT`.

The client enforces it: requests go out one at a time, at least one second
apart, 50,000 rows per page. Every request waits, including each page and each
retry; cache hits do not. All clients in one process share that budget.
Separate processes are not coordinated, and neither are the per-IP limits.

To go slower, pass a lower rate:

```python
CotClient(requests_per_second=0.5)  # one request every 2 s
```

A faster rate raises `RateLimitError` (`from pycftc import RateLimitError`);
`None` or `0` means the limit's rate, so the throttle cannot be turned off.

A 429, 500, 502, 503 or 504 answer or a dropped connection is retried with
exponential back-off (`max_retries`); a numeric `Retry-After` is waited out in
full (up to 120 s; a longer one is not retried). The reports come out on
Fridays at 3:30 pm Eastern with positions as of the Tuesday before (holidays
shift the schedule).

## Command line

Every method of the CLI is a subcommand; run `uv run cftc-cot-api --help`.

```bash
uv run cftc-cot-api datasets
uv run cftc-cot-api markets --search crude
uv run cftc-cot-api markets legacy --group agriculture --out ag_markets.csv
uv run cftc-cot-api columns disaggregated

uv run cftc-cot-api disaggregated --markets "067651,06765T,023651" --start 2024
uv run cftc-cot-api disaggregated --search "wheat-srw" --start 2015 --tidy --out wheat.parquet
uv run cftc-cot-api legacy --markets 002602 --start 2024 --combined --out corn.xlsx
uv run cftc-cot-api tff --markets 13874A --start 2024-Q1
uv run cftc-cot-api supplemental --commodity "corn;wheat" --tidy
uv run cftc-cot-api get-data disaggregated_combined --group "natural resources" --start 2026-10

uv run cftc-cot-api query disaggregated --select "commodity_name, count(*) as n" --group commodity_name
uv run cftc-cot-api update-csv energy.csv disaggregated --markets "067651,023651" --start 2010 --tidy
```

Market codes are separated by `,` or `;`, other multi-value arguments by `;`
(market names contain commas). Printed wide frames show the date, the market
and the all-crop positions; `--out` writes every column and picks the format
from the suffix (`.csv`, `.xlsx`, `.parquet`, `.json`). A failed command
prints a one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `pycftc` logger and stays silent until you attach a
handler. Requests, cache hits, throttle sleeps and each page go out at
`DEBUG`; retries after a 429/5xx answer at `WARNING`; one summary line per
fetch, search, export or incremental update at `INFO`.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("pycftc").setLevel(logging.INFO)
```

On the command line, two flags work with any command (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
uv run cftc-cot-api disaggregated --markets 067651 --start 2024 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run cftc-cot-api update-csv energy.csv disaggregated --markets 067651 --log-file cot.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

## Development

```bash
uv sync
uv run pytest               # network-mocked tests + coverage
uv run pytest -m live       # one smoke test against the real API
```

Full quality gate (mirrors CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests   # docstring coverage >= 95%
uv run mypy
uv run ty check
uv run pytest
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

In a clone, `uv sync` uses Python 3.12, set in `.python-version` (uv downloads
it if needed). On Windows, avoid 3.10 and 3.11 in a clone whose path has
non-ASCII characters, such as `C:\Users\João\...`. Those versions read the
editable install's `.pth` file in the ANSI code page, so the path comes out
garbled and `import pycftc` fails with `ModuleNotFoundError`. On 3.10, setting
`PYTHONUTF8=1` fixes it. On 3.11 it does not, so move the clone to an
ASCII-only path or set `PYTHONPATH=src`. A regular, non-editable install is not
affected.

## Citation

If you use this wrapper, please cite it (see [CITATION.cff](CITATION.cff)):

> Morão, H. (2026). *cftc-cot-api* (v0.1.4) [Software].
> https://github.com/hmorao95/cftc-cot-api

Credit the data as set out in [Data and terms](#data-and-terms).

## Data and terms

The MIT License covers this code only, not the data.

Data: U.S. Commodity Futures Trading Commission (CFTC),
[Commitments of Traders](https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm)
reports, served by the
[Public Reporting Environment](https://publicreporting.cftc.gov/). The CFTC
[web policy](https://www.cftc.gov/WebPolicy/index.htm) (read 5 December 2026)
says government information on its website is in the public domain and may be
freely distributed and copied, and asks that the CFTC be acknowledged in any
later use. Credit:

> Source: U.S. Commodity Futures Trading Commission, Commitments of Traders
> reports, Public Reporting Environment (publicreporting.cftc.gov).

The CFTC seal may not be used outside the CFTC. The test fixtures are short
extracts of CFTC answers; see [tests/fixtures/NOTICE.md](tests/fixtures/NOTICE.md).

This project is not affiliated with or endorsed by the CFTC.
