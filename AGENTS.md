# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`pycftc-client` is a small, typed Python wrapper for the CFTC Commitments of
Traders (COT) reports, served by the CFTC Public Reporting Environment
(`publicreporting.cftc.gov`, a Socrata site): the open interest of U.S.
futures markets by trader category, in the legacy, disaggregated, Traders in
Financial Futures (TFF) and supplemental (commodity index traders) reports,
futures only or combined with options. The import package is `pycftc`. It
mirrors the design of [`eia-api`](https://github.com/hmorao95/eia-api): one
client class (`CotClient`), typed pandas DataFrames with an opt-in tidy shape
and polars output, automatic paging, CSV/Excel/Parquet/JSON export,
incremental CSV updates and a python-fire CLI. It keeps no cache of the
portal's answers on disk: every call goes to the API.

Layout:

- `src/pycftc/`: the package.
  - `__init__.py` re-exports the public names and defines `__version__`.
  - `client.py`: the `CotClient` client (a wrapkit `BaseClient`), the limit
    and the token; the only module that makes HTTP requests.
  - `exceptions.py`: wrapkit's `RateLimitError`, re-exported.
  - `reports.py`: `Dataset`, `DATASETS`, `REPORTS` and the shared columns.
  - `fields.py`: `Field`, `UNITS` and `parse_field`.
  - `query.py`: SoQL filters, date bounds and `$where`.
  - `labels.py`: the commodity, subgroup and group of each market, and the
    markets that a filter on them chooses.
  - `frames.py`: typed frames and the tidy shape.
  - `incremental.py`: what a stored extract holds (dates, markets, which
    table) and the compared columns of `update_csv`.
  - `cli.py`: the Fire CLI, `main()` and `cli()`, the console-script entry
    point (`pycftc-client = "pycftc.cli:cli"`).
  - `__main__.py` enables `python -m pycftc`.
  `client` may import the helper modules, never `cli`.
- `tests/`: network-mocked pytest suite, one `test_<module>.py` per module,
  shared fakes in `tests/fakes.py` and fixtures in `tests/conftest.py`, plus
  one test marked `live` (in `test_live.py`);
  `tests/fixtures/` holds small answers trimmed from the live API (rows for
  two report weeks, the column metadata of each report family, a market
  listing).
- `docs/`: Sphinx site (the Docs workflow builds it; Pages deploys only once
  the repo is public).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
pinned by git tag in `pyproject.toml`: `CotClient` subclasses
`wrapkit.client.BaseClient`, which owns the session (`close()`, `with`), the
User-Agent, the timeout, the retries, the throttle and the app token (read
from `TOKEN_ENVS`, sent in the `X-App-Token` header, masked in logs); wrapkit
also gives the package logger, the CLI log handlers and the `main()` runner,
period parsing,
the tidy frame and polars conversion, the incremental helpers
(`read_existing`, `select_new`, `upsert`), the file writer and the Fire
helpers. Fix shared bugs there, release a tag, then bump the pin here.

What stays here: the report registry (`DATASETS`: ids, families, combined
flag), the field-name decoder (`parse_field`: measure, trader category, side,
crop year), SoQL query building, the market listing collapsed by code
(`markets`), typing the rows, the tidy mapping (`_to_tidy`), the Socrata error
message and the CLI commands.

## Setup

```bash
uv sync
uv run pycftc-client --help
```

No API key is needed. An optional Socrata app token goes in the
`CFTC_APP_TOKEN` (or `SODA_APP_TOKEN`) environment variable; the test suite
does not need one.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # also checks pyproject == CITATION
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

`uv run pytest` also enforces test coverage >= 95% (`fail_under` in
`[tool.coverage.report]`). CI runs the checks and the docs build on Python
3.12.

`uv run pytest -m live` runs one smoke test against the real API; CI does not.

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell,
mypy and ty, they validate `pyproject.toml` (validate-pyproject), check that
`uv.lock` matches it (uv-lock) and check the workflows (zizmor, actionlint,
check-github-workflows). mypy and ty run through `uv run` at the locked
versions; every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.

`.python-version` pins the local environment to Python 3.12, the minimum
supported version. CI runs the checks there by setting `UV_PYTHON` for the
job. Keep that variable. A `--python` flag on `uv sync` alone does not hold,
because the next `uv run` reads `.python-version` and rebuilds `.venv` on 3.12.

## The API, as found

- Seven tables, ids confirmed on the CFTC's FAQ page and live: legacy
  `6dca-aqww` (futures only, from 1986-01-15) and `jun7-fc8e` (combined, from
  1995-03-21); disaggregated `72hh-3qpy` and `kh3c-gbw2`; TFF `gpe5-46if` and
  `yw9f-hn96` (all from 2006-06-13); supplemental CIT `4zgm-a668` (combined
  only, from 2006-01-03). A futures-only table and its combined twin have the
  same columns.
- Reports were weekly (Tuesday's positions, published on Friday) until 8
  December 2026. Since 16 December 2026 they come out twice a week, Monday's
  positions on Wednesday and Wednesday's on Friday (CFTC press release 9336-26).
  `change` columns count from the previous report, and `yyyy_report_week_ww`
  counts reports. No code may assume seven days or a Tuesday.
- Rows are keyed by report date (`report_date_as_yyyy_mm_dd`) and
  `cftc_contract_market_code`: checked unique in all four families with a
  `$group`/`$having count(*)>1` query. The `id` column is `YYMMDD` + code +
  `F`/`C`.
- Six grain markets changed code between 30 December 1997 and 6 January 1998,
  in the legacy tables only: `001601` to `001602`, `001611` to `001612`,
  `001621` to `001626`, `002601` to `002602`, `004601` to `004603` and `005601`
  to `005602`. The old codes are in thousand bushels, the new ones in contracts
  of 5,000 bushels. The package joins neither codes nor figures; the README
  tells how.
- Other markets are renamed but keep their code (`CRUDE OIL, LIGHT SWEET` became
  `WTI-PHYSICAL` in February 2022), so `search` resolves names to codes
  through `markets()` before filtering. ICE Brent is not in the COT; the
  Brent contract there is NYMEX `BRENT LAST DAY` (`06765T`).
- Labels are not constant per code: commodity names change (rice is `COAL`
  until July 1995; 81 of 974 legacy codes had more than one), and some legacy
  and TFF markets have no subgroup and group in any row (the E-mini S&P 500
  among them; the two are empty together). `labels.py` resolves both from the
  market listing: the text condition goes to the portal, with the codes it
  would miss (`OR ... IN`) and those it would wrongly bring (`NOT IN`).
- Every value is text; empty cells are left out of a row. Codes carry padding
  (`"067 "`, `"CBT "`), trimmed by `_typed`.
- Field names are irregular: misspellings (`noncomm_postions_spread_all`,
  `change_in_noncomm_spead_all`, `swap__positions_short_all`), crop years as
  `_old`/`_other` or `_1`/`_2`, and in the legacy table the bare
  `noncomm_positions_spread` is the **old** crop (the "all" one is the typo).
  The column titles in the metadata (`Prod_Merc_Positions_Long_Old`) are
  regular; a test checks `parse_field` against them for every column.
- The supplemental table answers some keys in mixed case
  (`NComm_Postions_Long_All_NoCIT`) although its metadata has them in lower
  case; `_typed` lower-cases keys. Its `_NoCIT` commercial/non-commercial
  columns exclude index traders; its total-reportable columns carry `_NoCIT`
  too but include them (they add up with the index traders).
- Pages are capped by `$limit` (50,000 here); `_rows` pages with `$offset`
  under a fixed `$order` until a short page.
- Errors are JSON: `{"message": ..., "errorCode": ...}` for a bad query (the
  message quotes the whole compiled query after `; position:`, which is cut)
  and `{"code": "dataset.missing", "message": "Not found"}` for an unknown id.
- The CFTC says it does not issue app tokens and the API works without one;
  a Socrata token from any Socrata account still raises the limits.

Keep live exploration small and polite: a few filtered requests, one at a
time.

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff `EM`).
- **HTTP**: every request goes through the single `CotClient._request` choke
  point, which sends it with `BaseClient._send` (throttle, retries, the token
  header, the DEBUG request line) and decodes the JSON. The overridden
  `_check` hook turns an error status into the short Socrata message
  (`RuntimeError`). Declare client behaviour through `BaseClient`'s settings
  and documented hooks rather than overriding its private methods. A
  caller's session keeps its own User-Agent (`force_user_agent = False`).
  Tests mock `_request` (or put a fake session underneath); never hit the
  network in the default test run.
- **Secrets**: the app token travels in the `X-App-Token` header. It is never
  logged or written to a file; `RedactFilter` masks it as
  a safety net.
- **No disk cache**: the client does not store the portal's answers on disk
  (the owner removed the cache on 2026-12-05). Do not add one back. The
  in-memory, per-client memos of table metadata (`_meta`) and market listings
  (`_listings`, `_markets`) stay: they save repeat requests within one client.
- **Imports**: this package never imports fire directly; wrapkit's CLI helpers
  import it lazily.

## Tests

- `tests/conftest.py` loads `wrapkit.testing`: its fixtures record wrapkit's
  throttle and retry sleeps instead of sleeping (the clock moves on by each
  sleep only, so waits are exact) and give each test a fresh shared throttle
  budget (autouse `throttle_sleeps`); `cli_logger_fixture` removes the CLI's
  log handlers after each test.
- Feed the fake Socrata service in `tests/fakes.py` (`FakeSocrata.request`,
  which applies the client's own filters in `$where` and pages the fixtures)
  by monkeypatching `CotClient._request` (the `client` fixture), or pass a
  `FakeSession`. `_made_up` makes up the rows of a market.
- New fixtures: trim live answers to a few rows; keep them small.
- CLI tests drive fire directly: `fire.Fire(cli._Cli, command=[...])`; they
  patch `pycftc.cli.CotClient`.
- Add tests for every new behavior; keep coverage healthy.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, the CFTC's web policy
and credit line are stated, and nothing that the CFTC's terms forbid
redistributing is committed or shipped in the package.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  produced them. Write them for that reader.
- Base public text on the final code and on facts you checked. Lead with the
  behaviour a user sees, or the problem being fixed, then the implementation.
  Spell functions, files and parameters exactly as the code does.
- Leave out discarded approaches, intermediate edits, the tools and local
  commands used, branch or draft status and the session's history, unless the
  reader needs them to follow the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what CI cannot show, such as a run against the live
  API or a decision about the source's data terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before finishing, reread each text you changed as a reader without the
  session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and departures from this guide.
- Number the findings and order them from most to least severe. Cite the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of it, and do not hold human authors to rules meant only for
  agents (committing as the repo owner, for example).

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer): move the `[Unreleased]` changelog items under a new
  version; bump the version in `pyproject.toml`, `src/pycftc/__init__.py`,
  `CITATION.cff`, the README citation and `uv.lock` (`uv lock`); commit, push, wait for CI; then
  `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- Publishing: a published GitHub release runs
  `.github/workflows/publish.yml` (`uv build` + `uv publish` via PyPI Trusted
  Publishing, no token), after checking that the tag, `pyproject.toml`,
  `CITATION.cff` and `__version__` agree. It has no manual trigger. The PyPI
  distribution is `pycftc-client`; wrapkit comes from PyPI. A Trusted Publisher and the
  `pypi` environment must exist before the first release.
