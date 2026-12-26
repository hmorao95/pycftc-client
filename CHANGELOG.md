# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.4.0] - 2026-12-26

### Changed

- `update_csv` and `new_observations` refuse, with a `ValueError`, a stored
  extract of another report or of the report's other table (futures only
  against `combined`). It names both and says what to do.
- `get_data` (and the report methods, exports and updates built on it) with a
  `commodity`, `subgroup` or `group` that no market has now raises a
  `ValueError`, as a `search` without a match does, instead of returning an
  empty frame. The message names the new commodity name where the CFTC changed
  it. Report dates without data still give an empty frame. These filters now
  read the market listing first: one more request per client and table.

### Fixed

- `group` and `subgroup` left out markets that the CFTC publishes without a
  subgroup and group: the E-mini S&P 500 (`13874A`), the Nasdaq and Dow Jones
  minis, the Micro E-minis and several digital assets in the legacy and TFF
  reports, so `tff(group="financial instruments")` missed the largest stock
  index markets.
  Such a market now gets the subgroup and group that the other markets of its
  commodity have, in `markets()` as well; the rows themselves stay as
  published, with empty cells. Where that does not settle it, as in a few
  new digital-asset and single-company markets, the market is left out and a
  warning names it.
- `commodity` compared the name in each row, so a market whose commodity name
  the CFTC changed lost the part of its history under the other name, and
  brought it into the other commodity: rice (`039601`) is listed under `COAL`
  until July 1995, and the credits and carbon markets left `POLLUTION` in July
  2026. A market now belongs to its latest commodity name, the one
  `markets()` shows, with its whole history; a warning names the markets that
  an older name leaves out. A market that ended under a wrong name keeps it:
  the rough rice contract of 1986 to September 1994 (`039781`) is still under
  `COAL` and has to be asked for by its code. For the rows that carry a name,
  as these filters chose them before, use `where="commodity_name = 'COAL'"`.

  All releases so far have both faults. **Files to fetch again:** legacy and
  TFF files made with `group` or `subgroup` that should hold financial markets,
  and files made with a `commodity` whose name the CFTC changed. To see whether
  a file is one of them, compare its markets, their first dates and numbers of
  reports with `markets(report, group=...)` or `markets(report, commodity=...)`.
  Run `update_csv` once from Python with `start` set to the date from which the
  file should run, which adds the missing rows. The first date in the file may be
  too late for that: a file of rice begins on 1 August 1995, the day of the new
  name.
  A file with rows of a market that belongs elsewhere (rice in a file of coal)
  must be deleted and fetched again. Use the present commodity name in later
  updates.
- `update_csv` stored only the look-back (28 days) of a market that the file did
  not hold yet, whether it was added to `markets` or came in through a search,
  commodity or group, and later runs never filled the gap; one whose last report
  is older it did not store at all. It now fetches such a market from the file's
  first date, and says so in the log. With an explicit
  `start` it keeps to that date, and a warning names the markets. All releases
  so far have the fault. **Files to complete:** those to which a market was
  added after the first run; compare the first date of each market, and run
  `update_csv` once from Python with `start` set to the first date of the file.
- `update_csv` replaced the last weeks of a file by figures of another kind when
  one run left out `combined=True`, or added it, and in the tidy shape also when
  it named another report: the columns are the same, so nothing stopped it (see
  Changed). In the wide shape `futonly_or_combined` shows such rows; in the tidy
  shape nothing does, and an update sees them only in the weeks it fetches
  again. **A file that was once updated so must be deleted and fetched again.**
- A second, identical `update_csv` no longer adds reports from before the first
  date of a file that is shorter than the look-back.
- A date with two readings, such as `01/11/2026`, now raises a `ValueError` that
  asks for `YYYY-MM-DD`. It was read month first (11 January), while
  `30/11/2026` was read day first. On the command line `--start 2026.10` is
  October, not January. **Files made with such dates** may cover other weeks than
  meant; fetch them again with the date written as `YYYY-MM-DD`.
- A market code given as a number (`67651`) gets its leading zero back
  (`067651`); it was sent without.
- An empty `commodity`, `subgroup` or `group` filter (`[]`, `""`, an unset
  variable in `--commodity "$NAME"`) now raises a `ValueError`, as an empty
  `markets` does. It was dropped, so the whole table was fetched, and
  `update_csv` wrote every market into the file. A file updated so holds
  markets that were not asked for: delete it and fetch it again.
- The tidy shape called the positions and changes of early grain markets
  `contracts` where the CFTC counts thousand bushels (`contract_units` is
  `(THOUSAND BUSHELS)`), so corn seemed to fall from 1,600,420 to 325,296
  contracts in January 1998. The `unit` is now `thousand bushels` for these
  rows; the values are as published, as before. It concerns the codes
  `001601`, `001611`, `001621`, `002601`, `004601` and `005601` of the legacy
  report, which end on 30 December 1997, a few small markets until 2000, and
  mini soybeans (`005603`) until April 2010. All releases so far have the
  fault. **Stored tidy files with such rows keep the old unit until these are
  fetched again**, so an old grain code added to such a file gets the new unit
  beside the old one: run `update_csv` once from Python with `start` set to the
  first date of the file, which corrects the unit and no figure. Wide files, and
  files that begin later, are not concerned.

### Documentation

- The CFTC publishes the reports twice a week since 16 December 2026 (reports of
  14, 16 and 21 December and so on). The documentation still said weekly, as of
  Tuesday, and called `change` the change since the week before; it is the
  change since the previous report, two or five days. The code never assumed a
  week: stored files are right and need no rebuild. For a weekly series choose one
  report per week from 14 December 2026.
- The README and the docstrings said that market codes never change, so that a
  search returns the whole history. Six grain markets of the legacy report got
  new codes in January 1998 (corn `002601` became `002602`): their years 1986 to
  1997 are under the old code, in thousand bushels. The README now lists the
  codes and says how to join them. No stored file is wrong; one meant to hold
  these years needs the old code too, with its figures divided by five.

## [0.3.0] - 2026-12-24

### Changed

- Require wrapkit 0.11.2 (`wrapkit>=0.11.2,<0.12`), whose `update_frame`
  checks the columns of a CSV that holds only a header. `update_csv` no
  longer empties such a file first: one in the columns the update writes is
  still a first run (so `--start` applies), but one in other columns now
  raises `wrapkit.incremental.SchemaChangeError` and is left as it is, like a
  stored file with rows, instead of being overwritten.
- `update_csv` now runs on wrapkit's shared update,
  `wrapkit.incremental.update_frame`, instead of chaining its steps here. What
  it adds, keeps and returns is unchanged, and so are the look-back window, a
  header-only file counting as a first run, and the CLI's status line, but:
  - the first run's file is now sorted by the key (report date and market
    code; in the tidy shape market code, measure, category, side and crop,
    then the date), as later runs already were (it used to keep the fetch
    order);
  - a stored file with other columns raises
    `wrapkit.incremental.SchemaChangeError` instead of being merged into a
    mixed file.
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`). Nothing changes for users of this package: 0.11 adds a shared update engine (`wrapkit.incremental.update_frame`) that a later release may use.
- Require wrapkit 0.10 (`wrapkit>=0.10,<0.11`). Every answer the client receives is now recorded with its time and hashes, the client can record and replay snapshots, and files written through `wrapkit.io.write_frame` are now the same bytes on every run and OS (CSV with `\n` line endings).

### Fixed

- `query(select="distinct commodity_name")`, and any other `select` that starts
  with `distinct`, works without an `order`. The client added its default order
  by row id, which Socrata answers with HTTP 500 for such a query. The rows are
  now ordered by the selected columns, so pages still do not overlap.
  `distinct *` names no columns to order by and raises a `ValueError` asking for
  an `order`. The CLI's `query` command changes the same way.

## [0.2.0] - 2026-12-19

The first release on PyPI (`pip install pycftc-client`).

### Removed

- **Breaking:** the on-disk response cache is gone. `CotClient` no longer
  takes `cache_dir` or `cache_ttl_hours` and no longer has a `cache_dir`
  attribute (its repr shows only whether an app token is set), and
  `DEFAULT_CACHE_DIR` is no longer exported from `pycftc` or `pycftc.core`.
  Every call now goes to the API; nothing is stored under `~/.cache/pycftc`,
  which can be deleted by hand. Repeat calls therefore make more requests;
  each one still waits on the strict wrapkit `Throttle` (`RATE_LIMIT`, one
  request per second, shared by all clients in a process). Table metadata and
  market listings are still memoised in memory for the life of a client.

### Changed

- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `CotClient` is built on wrapkit's `BaseClient` (`wrapkit.client`), which
  now provides the session handling, the User-Agent, the timeout, the
  retries, the throttle and the app token: read from `CFTC_APP_TOKEN` or
  `SODA_APP_TOKEN`, sent in the `X-App-Token` header and masked in logs. The
  constructor, methods, return values, error messages, log lines, the rate
  limit and the CLI are unchanged. Small differences:
  - `repr(client)` shows the settings: `CotClient(api_key=set, timeout=60.0)`
    (it was `CotClient(app_token=set)`);
  - the client can be closed (`close()`, or a `with` block), which closes a
    session it created; `session` is now a read-only property, and the
    client has `user_agent`, `retries` and `base_url` attributes;
  - the User-Agent is sent with each request rather than set on the
    client's own session, and carries the installed version (it said
    `pycftc-client/0.1`); a caller's session that sets a User-Agent of its
    own still keeps it, but one left with requests' default now sends the
    client's;
  - an app token is stripped of surrounding spaces, and a blank one (also in
    the environment) counts as no token;
  - a transport error (`requests.ConnectionError`, ...) is re-raised as the
    same type without the original exception chained to it.
- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.
- Code moved to the standard wrapper layout: `core.py` is split into `client.py` (`CotClient`, the limit and the token), `exceptions.py` (wrapkit's `RateLimitError`), `reports.py` (`Dataset`, `DATASETS`, `REPORTS` and the shared columns), `fields.py` (`Field`, `UNITS`, `parse_field`), `query.py` (SoQL filters), `frames.py` (typed frames and the tidy shape), `incremental.py` (`update_csv` helpers) and `cli.py` (the Fire CLI). The console script now targets `pycftc.cli:cli`, and `pycftc.__version__` gives the version. Public imports from `pycftc` and the `pycftc-client` command are unchanged.
- Renamed to `pycftc-client` (was `cftc-cot-api`): the PyPI distribution and the repository (and the console command, where it carried the old name). The import package is unchanged.
- Published to PyPI as `pycftc-client`; wrapkit now comes from PyPI
  (`wrapkit>=0.4,<0.5`).
- **Breaking:** Python 3.12 is now the minimum supported version (3.10
  reached end of life in October 2026); 3.10 and 3.11 users keep 0.1.4, the
  last release that supports them.
- Lock refreshed; soupsieve 4.x (security fixes).
- The author e-mail in `pyproject.toml` and `CITATION.cff` is now the GitHub
  no-reply address.
- README: "Data source & license" becomes "Data and terms". It says the MIT
  License covers the code only, quotes the CFTC web policy (public domain,
  acknowledgement requested, no use of the CFTC seal) and gives the credit
  line. `tests/fixtures/NOTICE.md` states the source and terms of the test
  fixtures and how they were trimmed.
- The portal's request limit is now enforced: `RATE_LIMIT`, one request per
  second, from the `Crawl-delay: 1` in its robots.txt. The default rate drops
  from two requests per second to one. `requests_per_second` may only be
  slower: a faster rate raises `RateLimitError`, and `None` (or `0`), which
  used to turn the throttle off, now means the limit's rate. All clients in a
  process share one budget. See "Request limits" in the README.
- wrapkit is now pinned at
  [v0.3.1](https://github.com/hmorao95/wrapkit/releases/tag/v0.3.1) (was
  v0.2.10): `RateLimit` and the shared throttle above, and a server's
  `Retry-After` is now waited out in full (up to 120 s) instead of being cut
  to 30 s.
- Maintenance: pre-commit hooks are pinned to commit SHAs and also check
  `pyproject.toml`, `uv.lock` and the GitHub workflows; `.editorconfig`, a
  pull-request template and "Writing for human readers" and "Code review"
  sections in `AGENTS.md` are added. No change to the package.

### Security

- `CotClient.to_excel` and the CLI's `--out` with an `.xlsx` file store text
  that starts with `=`, in a cell or a column header, as text rather than as
  a live formula, so a value such as `=HYPERLINK(...)` in the API's data
  cannot run when the workbook is opened. The sheet name (`data`) and the
  columns are unchanged. wrapkit is now required at `>=0.5,<0.6` (was
  `>=0.4,<0.5`); its `write_frame` carries the fix.
- With wrapkit 0.5, the app token is also masked in records from the
  package's child loggers, and an unexpected error in the `pycftc-client`
  command (one that is not an API, network or argument error) prints its
  traceback with the app token masked instead of reaching Python's own
  handler; it exits 1 as before.
- GitHub Actions are pinned to commit SHAs, checkouts no longer keep the
  token, workflows get a read-only token by default (the Pages deploy job
  alone can write), and Dependabot waits seven days before proposing a
  new release.

## [0.1.4] - 2026-12-01

### Fixed

- wrapkit is now pinned at
  [v0.2.10](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.10) (was
  v0.2.9): a cached answer whose file time is ahead of the clock is now
  fetched again instead of being served as fresh.
- `markets=[]` (or only blank codes, or an empty `--markets` flag) now raises
  `ValueError` instead of being dropped, which fetched the whole table.

## [0.1.3] - 2026-11-18

### Fixed

- `cftc-cot-api update-csv` ignored `--start` when the CSV existed but held
  only a header (no report date yet), so that run fetched the whole history.
  `--start` now applies until the file holds a report date.
- `query()` with an aggregate `select` and no `group` (for example
  `select="count(*) as n"`) always failed with HTTP 400 ("Column ':id' is
  not in group by"), because a default `$order=:id` was added. Such a query
  answers a single row, so it now gets no default order and works.
- On Windows, a clone whose path has non-ASCII characters (such as
  `C:\Users\João\...`) left `pycftc` unimportable when `uv sync` built the
  environment on Python 3.10 or 3.11, which read the editable install's `.pth`
  file in the ANSI code page. The development environment now defaults to
  Python 3.12 (`.python-version`), which reads it as UTF-8. CI still runs the
  checks on 3.10. The README gives workarounds for 3.10 and 3.11.

### Security

- wrapkit is now pinned at
  [v0.2.9](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.9) (was
  v0.2.6), which brings these fixes:
  - Cache entries are written through a temp file created exclusively under a
    random name, owner-only on POSIX. Another account that can write the
    cache directory can no longer redirect the write to another file. An
    entry that is not a regular file is ignored.
  - The CLI's one-line error message and the records of urllib3's
    `connection` and `poolmanager` loggers are now masked by the app-token
    filter too. The token goes in the `X-App-Token` header, which neither
    quotes, so this is a second layer; the output is unchanged.
  - Also from v0.2.7 and v0.2.8:
    - Month bounds written `2024-6`, `06/2024`, `Jun 2024` or `2024.06` now
      cover the whole month; as an `end` they used to stop at the month's
      first day.
    - The SDMX month spelling `2024-M06` now means June 2024. It was read as
      1 January 2024, so an `end` bound kept only that day.
    - With `--log-file`, the traceback of a failed command now has the same
      secrets masked as the log lines. The app token is sent in a header, not
      the URL, so no traceback is known to have shown it.
    - A failed TLS certificate check now fails at once. It used to be retried
      four times, about 15 s of waiting, before the same error.
    - A cache lifetime of 0 now always refetches. An entry written a moment
      earlier could still be served when its file time was a hair ahead of
      the clock.
    - `--out ./data.csv` now writes to the current directory, as a path with
      a folder should; it used to land in `outputs/data.csv`.

## [0.1.2] - 2026-11-04

### Fixed

- wrapkit is now pinned at v0.2.6 (was v0.2.2), which brings these fixes:
  - Codes such as `"NA"` (Namibia) stay text when the stored CSV is read back;
    they used to turn blank, so those rows were re-added as duplicates.
  - Stored numbers read back exactly, so on pandas before 3.1 unchanged values
    no longer count as revisions and rewrite the file on every run.
  - Comparing a column that goes between missing and a value no longer crashes
    the update.
  - A numeric key matches whether it reads `110` or `110.0`, so a revised row
    replaces the stored one instead of being added next to it.
  - A cache entry left half-written by a crash is fetched again instead of
    raising.

## [0.1.1] - 2026-11-03

### Changed

- `.gitignore` now also ignores LaTeX build files (`*.aux`, `*.log`,
  `*.synctex.gz`, `*.fdb_latexmk` and the like) and Jupyter checkpoints
  (`.ipynb_checkpoints/`). No change to the package.

## [0.1.0] - 2026-11-03

### Added

- `CotClient` for the CFTC Public Reporting Environment (Socrata) API: the
  seven Commitments of Traders tables (`DATASETS`: legacy, disaggregated and
  TFF, futures only or combined, and the supplemental CIT report), report
  helpers (`legacy`, `disaggregated`, `tff`, `supplemental`, with
  `combined=True`), `get_data`, `markets`, `columns`, `metadata`, any SoQL
  query (`query`), the `to_csv`/`to_excel`/`to_parquet`/`to_json` writers,
  `new_observations` and `update_csv`.
- Filters by market code, market-name search, commodity, subgroup, group and
  inclusive report-date periods (`2024`, `2024-Q2`, `2024-06`, a day);
  searches resolve to market codes through every name a market has had, so a
  renamed market keeps its whole history.
- `markets()`: one row per market code with its latest and former names, the
  first and last report dates and the number of reports.
- The wide frame as the CFTC publishes it (lower-case field names, numeric
  measures, timestamps, trimmed codes), and a tidy long frame (`tidy=True`)
  with `measure`, `category`, `side`, `crop` and `unit` decoded from the
  irregular field names (`parse_field`, `Field`, `UNITS`); polars output
  (`as_polars=True`, `polars` extra).
- Paging in 50,000-row pages; short messages for Socrata error answers.
- Optional Socrata app token from `CFTC_APP_TOKEN` or `SODA_APP_TOKEN`, sent
  in the `X-App-Token` header and masked in logs.
- Incremental CSV updates (wide or tidy) that re-fetch a look-back window and
  upsert on report date and market (plus measure, category, side and crop in
  the tidy shape).
- On-disk JSON cache (12 h), client-side throttle, retries with back-off.
- python-fire CLI (`cftc-cot-api`) with one command per report, `markets`,
  `columns`, `query` and `update-csv`, `--out` to CSV/Excel/Parquet/JSON,
  `--log-level` and `--log-file`.
- Shared plumbing from [wrapkit](https://github.com/hmorao95/wrapkit) v0.2.1
  (logging and redaction, cache, retries and throttle, tidy and polars
  helpers, incremental upserts, writers, the CLI runner).
- Network-mocked test suite with fixtures trimmed from live answers, one
  opt-in live test, Sphinx docs.

[Unreleased]: https://github.com/hmorao95/pycftc-client/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/hmorao95/pycftc-client/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hmorao95/pycftc-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/pycftc-client/compare/v0.1.4...v0.2.0
[0.1.4]: https://github.com/hmorao95/pycftc-client/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/hmorao95/pycftc-client/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/hmorao95/pycftc-client/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/hmorao95/pycftc-client/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/hmorao95/pycftc-client/releases/tag/v0.1.0
