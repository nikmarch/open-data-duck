# Source contract canary

Open Data Duck runs a daily source contract canary to detect upstream changes before users find them.

## Daily check

The daily GitHub Action runs `scripts/source_contract_canary.py`.

For each queryable candidate/verified source table with a table validation pair, it:

- installs the latest published Open Data Duck extension from the GitHub Pages extension repository
- runs validation `odd_sql` setup statements, such as `LOAD` / `ATTACH`, needed for the table facade
- loads `open_data_duck` and attaches the ODD catalog in a fresh DuckDB connection
- binds `SELECT * FROM <table ref> LIMIT 0` to inspect the facade table schema
- compares the observed facade columns against registry `columns_hint`
- treats missing expected columns as breaking
- treats extra observed columns as informational
- creates, updates, or closes one GitHub issue per broken source/table

The daily check intentionally uses schema binding with `LIMIT 0` against the table facade, not broad row scans or validation aggregate output.

Once a week, each provider's run also counts its tables after the schema check. See
[row-count estimates](row-count-estimates.md).

Skipped by design:

- `metadata-only` sources
- `connector-blocked` sources
- `deprecated` sources
- auth-required live checks when the needed key is not present
- tables merged less than 24 hours ago that the published extension does not contain yet

## Tables not published yet

The canary reads the registry from `main`, but GitHub Pages publishes the extension some minutes after
a merge. Once per run it lists the table refs in the published extension. A selected table missing
from that list, whether its source is new or already published, is:

- `skipped` / `not-published-yet` when its ref landed on `main` less than 24 hours ago. It is not
  probed, and an existing issue for its source stays open even when the other tables are green.
- `breaking` when it landed earlier, or when the merge time is unknown, so a stuck Pages deploy is
  not hidden.

The merge time is the commit that added the ref to the registry file, not the file's first commit.

If the list cannot be read, every table is checked.

## Issue behavior

Breaking results upsert issues titled:

```text
Source contract broken: <source_id>
```

There is one issue per source, however many of its tables broke. The issue body includes the source
id and, for each broken table:

- table id
- table ref
- validation id
- expected columns from `columns_hint`
- observed DuckDB schema when available
- raw inspection error when schema binding fails

When every table of the source is green again, the workflow closes the issue.

## Unreachable upstreams and the proxy fallback

Timeouts, 5xx responses, HTTP 401/403 refusals, and data files that redirect to a web page are
reported as `unreachable`, not `breaking`.
They open one held `upstream-unreachable` issue per provider, the second part of
`odd.<provider>.<release>.<table>`, listing every affected table. For example, an ABS outage is one
`abs` issue even though ABS has five registry sources. It escalates to `source-contract-broken` after
three consecutive failing daily runs and closes when every table of the provider answers. The issue
keeps its `blocked` label after escalation, so no agent picks it up until a person removes the label.

A manual run with a single `source` input leaves an existing provider issue alone when it did not
check all of that provider's sources. The next full run updates or closes it.

Some upstreams (for example `results.aec.gov.au`) answer HTTP 403 to a subset of GitHub Actions
runner IP ranges while serving everyone else. For those, the canary has an optional proxy fallback:

- Set the repository secret `CANARY_HTTP_PROXY` to `http://user:pass@host:port` (plain HTTP
  proxies only, which is what DuckDB httpfs supports). Locally, pass `--http-proxy` or export the
  same variable.
- Each table is still inspected directly first. Only when the direct attempt fails with HTTP
  401/403 is it retried once through the proxy (`SET http_proxy` / `http_proxy_username` /
  `http_proxy_password` on a fresh connection), so proxy bandwidth stays near zero. Timeouts,
  5xx, and 404s never touch the proxy.
- A table that only passed through the proxy is reported with `via_proxy: true`, and the summary
  gains a `via_proxy` count, so runner-IP blocks stay visible without filing issues.
- If the proxy attempt fails as well, the direct error is reported exactly as before.
- With `CANARY_HTTP_PROXY` unset, the canary behaves and reports exactly as it did without this
  feature.

Sources with `auth.required: true` are skipped unless their `auth.env_var` is set. The canary and
the Source PR gate read these repository secrets into the step environment, and the extension
picks them up from the environment: `FRED_API_KEY` (`fred.series-observations`), `CENSUS_API_KEY`
(`census.acs-api`), `BLS_API_KEY` (`bls.series`, optional: raises the daily quota). An unset secret
is an empty variable, so forks and fork PRs keep skipping those sources.

## Weekly next step

The next layer should be a separate weekly result-value canary.

That weekly job should run each table's validation pair as a real query:

- execute `direct_sql`
- execute `odd_sql`
- compare deterministic expected result shape/count/sample
- retry once before filing
- use stricter timeouts and sharding than the daily schema job

Keep this weekly check separate from the daily schema canary. A slow provider or broad scan should not hide the cheap signal that a table no longer binds or a column disappeared.

## Pre-merge gate for source PRs

The daily canary only sees `main` after merge. Source PRs get the same probe before merge from
`scripts/source_pr_gate.py`, run by the `Source PR gate` job in the DuckDB extension sqllogictest
workflow against the `open_data_duck` binary built natively from the PR itself (same DuckDB v2.0.0
commit as the distribution build, stamped `v2.0.0` so the released `duckdb` package loads it):

- every table-level validation pair is executed: `direct_sql` and `odd_sql` must return the same
  rows (`compare: exact | set | count`; zero rows on both sides is a failure, not a pass);
- the canary schema probe (`SELECT * FROM <table ref> LIMIT 0` vs `columns_hint`) must report no
  breaking issue for the changed sources;
- tables that declare `key_columns` or `pushed_filter` must pass the value checks below.

### Value checks

Both checks are optional, per table, and off by default. The daily canary does not run them.

`key_columns` lists columns that must have at least one non-NULL value in the first 10,000 rows.
It catches a field renamed inside upstream JSON: the column still exists, but every value is NULL.
Leave sparse columns out.

`pushed_filter` is for facades that send `WHERE` filters to an API. `narrow` must select a non-empty
strict subset of `wide`:

```yaml
key_columns: [year, period, value]
pushed_filter:
  wide: series_id IN ('LNS14000000', 'CES0000000001') AND year BETWEEN 2023 AND 2024
  narrow: series_id = 'LNS14000000' AND year = 2024
```

DuckDB applies the `WHERE` clause again after the scan, so the query result hides an ignored filter.
The gate reads the scan's row count from `EXPLAIN ANALYZE` instead. Every row the API returned for
`narrow` must match it, and there must be fewer of them than for `wide`.

FRED responses do not name their series; ODD fills `series_id` from the request. The FRED check
therefore covers the date filter only.

An all-NULL key column or an ignored filter is reported as `breaking`. Zero rows is reported as
`empty`. Either one fails the gate.

Only sources whose `registry/sources/<id>.yml` changed in the PR are gated; `metadata-only`,
`connector-blocked`, and auth-required sources without a key are skipped. A PR that touches no
registry source passes trivially. Run it locally the same way:

```
uv run python scripts/source_pr_gate.py --source <source-id> \
  --install-repository <dir with v2.0.0/<platform>/open_data_duck.duckdb_extension.gz>
```
