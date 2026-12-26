# pycftc-client
*This project is independent and not affiliated with or endorsed by the U.S. Commodity Futures Trading Commission (CFTC).*
*It was built to make research data extraction from the U.S. Commodity Futures Trading Commission (CFTC) less burdensome and more reproducible: every request is rate-limited, logged and recorded with its provenance.*

[![PyPI](https://img.shields.io/pypi/v/pycftc-client.svg)](https://pypi.org/project/pycftc-client/)
[![Downloads](https://static.pepy.tech/badge/pycftc-client/month)](https://pepy.tech/projects/pycftc-client)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/pycftc-client)](https://github.com/hmorao95/pycftc-client/releases)
[![CI](https://github.com/hmorao95/pycftc-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/pycftc-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/pycftc-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/pycftc-client/actions/workflows/docs.yml)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit)](https://github.com/pre-commit/pre-commit)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](https://keepachangelog.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://opensource.org/licenses/MIT)

A small, typed Python wrapper for the
[Commitments of Traders](https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm)
(COT) reports of the U.S. Commodity Futures Trading Commission (CFTC).

Twice a week (once a week until December 2026) the CFTC publishes, for each U.S.
futures market, the open interest broken down by trader category: commercials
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
  `WTI-PHYSICAL` in 2022) but the code stays, so a name search resolves to
  codes and returns a market's **whole history**. The exception is six grain
  markets, which got [new codes in January 1998](#grain-codes-before-1998).
- Returns the wide frame as the CFTC publishes it (one row per market and
  report, numbers as numbers), or a **tidy long frame** with the measure, trader
  category, side (long, short, spread) and crop year decoded from the CFTC's
  irregular field names, plus units.
- Lists the markets of each report with every name they have had, and the
  columns of each report with what each one measures.
- Runs any SoQL query, returns polars on request, exports to
  CSV/Excel/Parquet/JSON and keeps a CSV current with incremental upserts.
- Throttles requests to the portal's limit and retries throttled or failed
  calls. Answers are not stored on disk: every call goes to the API.

No API key is needed. An optional Socrata app token raises the rate limits.

## Quickstart

You need [uv](https://docs.astral.sh/uv/) installed.

```bash
uv add pycftc-client      # in a uv project
pip install pycftc-client  # or with pip
```

For polars output (`as_polars=True`), install the extra:
`uv add "pycftc-client[polars]"` or `pip install "pycftc-client[polars]"`.

Then, from a uv project (with pip, drop the `uv run` prefix):

```bash
# Energy and grain markets, with their codes
uv run pycftc-client markets --search "wti-physical;brent last day;nat gas nyme;corn - chicago"

# Managed-money and producer positions in WTI since 2020, tidy, saved to outputs/
uv run pycftc-client disaggregated --markets 067651 --start 2020 --tidy --out wti.csv
```

A bare output filename is written into an `outputs/` folder under the current
directory (created if needed). Pass a path with a directory to write elsewhere.

It depends on [wrapkit](https://pypi.org/project/wrapkit/), which is
installed with it. The import name is `pycftc`.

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
codes. A filter given without a value (`[]`, `""`) or that no market meets raises
a `ValueError`.

`start` and `end` are inclusive periods: a year (`2024`), a quarter (`2024-Q2`),
a month (`2024-06`) or a day (`2024-06-04`). A date with two readings, such as
`01/11/2026`, is refused.

`query` pages through the rows in a fixed order: the one you pass, else the
`group` columns or the row id. A `select` that starts with `distinct` is ordered
by the columns it lists; `distinct *` needs an `order`.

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

### Report dates

The report date is the day the positions are as of. Until 8 December 2026 the
reports came out once a week, on Fridays, with the positions of the Tuesday
before (now and then another day). Since 16 December 2026 the CFTC [publishes all
of them twice a week](https://www.cftc.gov/PressRoom/PressReleases/9336-26):
Monday's positions on Wednesday and Wednesday's on Friday. So from the report of
14 December 2026 on

- a market has two rows a week; for a weekly series choose one report per week;
- `change` covers the two or five days since the previous report, not a week;
- the CFTC's `yyyy_report_week_ww` counts reports, not weeks (14, 16 and
  21 December 2026 are "weeks" 50, 51 and 52).

The legacy report was not weekly in its first years either: it has 437 reports
for 1986 to 1997.

### Markets

`markets(report, search, commodity, subgroup, group)` returns one row per
CFTC contract market code: `market_code`, the latest `market` name,
`commodity`, `subgroup`, `group`, `first_date`, `last_date`, `reports` (the
number of reports) and `names` (every name the code has had, newest
first). `search` matches any of those names or the code, ignoring case.

A market belongs to the `commodity`, `subgroup` and `group` listed here, with
its whole history, also when these filter the data. They are the latest: the
CFTC changes commodity names now and then (rice was listed under `COAL` until
July 1995). It publishes some markets without a subgroup and group, such as
the E-mini S&P 500 in the legacy and TFF reports; these get the ones of the
other markets of their commodity. Where that does not settle it, both stay
empty, and a warning names the market when a `subgroup` or `group` filter
leaves it out; ask for it by its code. In the rows the labels are as published,
so they may differ from the listing; `where="commodity_name = 'COAL'"` chooses
by the name in the row. A market that ended under a wrong name keeps it: rough
rice from 1986 to September 1994 (`039781`) is listed under `COAL`.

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

#### Grain codes before 1998

In January 1998 the CFTC gave six grain markets new codes, so `legacy` data
before 6 January 1998 are under another code (the other reports begin later):

| Market | Until 30 December 1997 | Since 6 January 1998 |
|---|---|---|
| Wheat (CBOT) | `001601` | `001602` |
| Wheat (Kansas City) | `001611` | `001612` |
| Wheat (Minneapolis) | `001621` | `001626` |
| Corn (CBOT) | `002601` | `002602` |
| Oats (CBOT) | `004601` | `004603` |
| Soybeans (CBOT) | `005601` | `005602` |

A search by the present name (`wheat-srw`) finds the new code only. Ask for both
codes to get the whole history, and **divide the positions and changes under the
old code by five** before joining them: they are in thousand bushels, the new ones
in contracts of 5,000 bushels. This holds for these six codes, not for every
market in thousand bushels: a contract of mini soybeans (`005603`, in that unit
until April 2010) is 1,000 bushels.

```python
corn = cot.legacy(["002601", "002602"], tidy=True)
corn.loc[corn["unit"] == "thousand bushels", "value"] /= 5
```

### What the columns measure

`parse_field(name)` decodes a CFTC field name into a `Field` of `measure`,
`category`, `side` and `crop`; `columns(report)` applies it to every column.

| `measure` | What | `unit` |
|---|---|---|
| `positions` | contracts held (open interest when `category` is `all`) | `contracts` (early grains: `thousand bushels`) |
| `change` | change in positions since the previous report | as `positions` |
| `pct_of_oi` | percent of open interest | `percent` |
| `traders` | number of reportable traders | `traders` |
| `concentration_gross`, `concentration_net` | percent of open interest held by the largest four (`top_4`) or eight (`top_8`) traders | `percent` |

`side` is `long`, `short`, `spread` or `all`; `crop` is `all`, `old` or
`other` (the legacy and disaggregated reports split agricultural markets by
crop year; for markets without crop years `old` usually repeats `all` and
`other` is zero).
Contract sizes differ by market: see the wide frame's `contract_units`
(`(CONTRACTS OF 1,000 BARRELS)`). In some grain markets of earlier years the
CFTC counts thousand bushels instead of contracts (`(THOUSAND BUSHELS)`), among
them corn and wheat in the legacy report until December 1997. The figures stay
as published; the tidy shape gives those positions and changes the unit
`thousand bushels`.

## Output shapes

### Wide output

The default frame is one row per market and report date, as the CFTC
publishes it: every field under its CFTC name in lower case (misspellings
included, such as `noncomm_postions_spread_all`), measures as float64,
`report_date_as_yyyy_mm_dd` (the day the positions are as of) as a
timestamp, codes trimmed. Rows are sorted by date, then market code.

### Tidy output

`tidy=True` returns the long shape shared by these wrappers:

| Column | Holds |
|---|---|
| `date` | the report date (`datetime64[ns]`) |
| `market_code`, `market` | the CFTC contract market code and the name in that report |
| `measure`, `category`, `side`, `crop` | what the value measures (see above) |
| `value` | float; empty cells are dropped |
| `unit` | `contracts`, `percent` or `traders`; `thousand bushels` in some grain markets of earlier years |

Rows are sorted by market code, measure, category, side and crop, then date,
so a market's series stays together across renames.

### Polars

With the extra installed (`pycftc-client[polars]`), `as_polars=True` on the
report methods returns a `polars.DataFrame`, with or without `tidy`.

### Incremental updates

`update_csv(path, report, ...)` keeps a CSV of any report, wide or tidy. The
first run writes the full extract (from `start`, if given); later runs
re-fetch from `lookback_days` (28 by default) before the last stored report
date (never from before the first one), upsert on the report date and market code (in the tidy shape also
measure, category, side and crop) and leave the file untouched when nothing
changed. It returns only the new or revised rows. A market that the file does
not hold yet, added to `markets` or new to a search, commodity or group, is
fetched from the file's first date, also if it has ended since; for its earlier
reports run the update once from Python with an earlier `start`. An explicit `start` wins over both rules, and
a warning names the new markets whose history it cuts. The update is wrapkit's
`update_frame`: the file is sorted by that key (the date last in the tidy
shape) and has the same bytes on every run.

Use the same report, `combined`, shape and filters on every run. A stored file
with other columns raises `wrapkit.incremental.SchemaChangeError` instead of
mixing rows. A file of another report, or of futures only when `combined=True`
is asked for (and the other way round), raises a `ValueError`. A tidy row does
not say whether it is combined: the open interest of the weeks fetched again
tells it, so figures of the other table further back in a file go unseen.

`new_observations(existing, report, ...)` returns that delta for a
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
never written to a file; the package logger and the HTTP loggers mask it
should it ever appear.

## Request limits

The portal's [robots.txt](https://publicreporting.cftc.gov/robots.txt) sets
`Crawl-delay: 1`: one request per second (read 5 December 2026). Socrata
publishes no number; requests without an app token are throttled per IP
([app tokens](https://dev.socrata.com/docs/app-tokens.html)). The limit is
`pycftc.RATE_LIMIT`.

The client enforces it: requests go out one at a time, at least one second
apart, 50,000 rows per page. Every request waits, including each page and each
retry. All clients in one process share that budget.
Separate processes are not coordinated, and neither are the per-IP limits.

To go slower, pass a lower rate:

```python
CotClient(requests_per_second=0.5)  # one request every 2 s
```

A faster rate raises `RateLimitError` (`from pycftc import RateLimitError`);
`None` or `0` means the limit's rate, so the throttle cannot be turned off.

A 429, 500, 502, 503 or 504 answer or a dropped connection is retried with
exponential back-off (`max_retries`); a numeric `Retry-After` is waited out in
full (up to 120 s; a longer one is not retried). The reports come out at 3:30 pm
Eastern on Wednesdays and Fridays (see "Report dates" above; holidays
shift the schedule).

## Command line

Every method of the CLI is a subcommand; run `uv run pycftc-client --help`.

```bash
uv run pycftc-client datasets
uv run pycftc-client markets --search crude
uv run pycftc-client markets legacy --group agriculture --out ag_markets.csv
uv run pycftc-client columns disaggregated

uv run pycftc-client disaggregated --markets "067651,06765T,023651" --start 2024
uv run pycftc-client disaggregated --search "wheat-srw" --start 2015 --tidy --out wheat.parquet
uv run pycftc-client legacy --markets 002602 --start 2024 --combined --out corn.xlsx
uv run pycftc-client tff --markets 13874A --start 2024-Q1
uv run pycftc-client supplemental --commodity "corn;wheat" --tidy
uv run pycftc-client get-data disaggregated_combined --group "natural resources" --start 2026-10

uv run pycftc-client query disaggregated --select "commodity_name, count(*) as n" --group commodity_name
uv run pycftc-client update-csv energy.csv disaggregated --markets "067651,023651" --start 2010 --tidy
```

Market codes are separated by `,` or `;`, other multi-value arguments by `;`
(market names contain commas). Printed wide frames show the date, the market
and the all-crop positions; `--out` writes every column and picks the format
from the suffix (`.csv`, `.xlsx`, `.parquet`, `.json`). A failed command
prints a one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `pycftc` logger and stays silent until you attach a
handler. Requests, throttle sleeps and each page go out at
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
uv run pycftc-client disaggregated --markets 067651 --start 2024 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run pycftc-client update-csv energy.csv disaggregated --markets 067651 --log-file cot.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

## Layout

<!-- docs-layout-start -->

The package follows the [layout shared by every wrapkit-based
wrapper](https://github.com/hmorao95/wrapkit#wrapper-layout): `client.py` is
the only module that makes HTTP requests and `cli.py` holds the command line
and its entry point `pycftc.cli:cli`.

```text
src/pycftc/
  __init__.py          Public package interface for `pycftc`.
  __main__.py          Run the command-line interface as `python -m pycftc`.
  cli.py               Command-line interface: the `pycftc-client` console
                       script and `python -m pycftc`.
  client.py            Client for the CFTC Commitments of Traders reports
                       (Socrata API).
  exceptions.py        Exceptions raised by `pycftc`.
  fields.py            Reading the CFTC's field names into measure, trader
                       category, side and crop year (no HTTP).
  frames.py            Typing Socrata rows into DataFrames and the tidy long
                       shape (no HTTP).
  incremental.py       Incremental updates: what a stored extract holds and the
                       compared columns (no HTTP).
  labels.py            The commodity, subgroup and group of markets, and the
                       filters on them (no HTTP).
  query.py             Building SoQL queries: filters, date bounds and the
                       `$where` clause (no HTTP).
  reports.py           The registry of the Commitments of Traders tables on the
                       CFTC Public Reporting Environment (no HTTP).
tests/
  __init__.py          Tests for pycftc (never the network, but for the
                       live-marked test).
  conftest.py          Shared pytest fixtures.
  fakes.py             Fakes shared by the tests: an in-memory Socrata service
                       and a fake HTTP session.
  test_cli.py          Tests for `pycftc.cli`: the Fire commands and the entry
                       point.
  test_client.py       Tests for `pycftc.client`, never on the network.
  test_exceptions.py   Tests for `pycftc.exceptions`.
  test_fields.py       Tests for `pycftc.fields`: field names.
  test_frames.py       Tests for `pycftc.frames`.
  test_incremental.py  Tests for `pycftc.incremental`.
  test_init.py         Tests for `pycftc` itself: the version and the public
                       names.
  test_labels.py       Tests for `pycftc.labels`: the commodity, subgroup and
                       group of markets.
  test_live.py         One live smoke test (opt in with `-m live`).
  test_main.py         Tests for `pycftc.__main__` (`python -m pycftc`).
  test_query.py        Tests for `pycftc.query`: SoQL filters and bounds.
  test_reports.py      Tests for `pycftc.reports`: the registry and its
                       resolution.
  fixtures/            Recorded or synthetic answers; NOTICE.md gives their
                       source.
docs/                  Sphinx site.
```

<!-- docs-layout-end -->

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
it if needed). Python 3.12 is the minimum supported version.

## Citation

If you use this wrapper, please cite it (see `CITATION.cff`):

> Morão, H. (2026). *pycftc-client* (v0.3.0) [Software].
> https://github.com/hmorao95/pycftc-client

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
extracts of CFTC answers; see `tests/fixtures/NOTICE.md` in the source repository.

This project is not affiliated with or endorsed by the CFTC.
