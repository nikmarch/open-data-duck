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

Skipped by design:

- `metadata-only` sources
- `connector-blocked` sources
- `deprecated` sources
- auth-required live checks when the needed key is not present

## Issue behavior

Breaking results upsert issues titled:

```text
Source contract broken: <source_id> / <table_id>
```

The issue body includes:

- source id
- table id
- table ref
- validation id
- expected columns from `columns_hint`
- observed DuckDB schema when available
- raw inspection error when schema binding fails

When a source/table becomes green again, the workflow closes the matching open canary issue.

## Runner IP blocks

Some upstreams answer HTTP 403 only to a subset of GitHub runner IP ranges (for example
`results.aec.gov.au`). With the repo secret `CANARY_HTTP_PROXY` set to one or more
`http://user:pass@host:port` URLs (comma separated), a table that fails with HTTP 403 directly is
inspected once more through each proxy in turn using DuckDB's httpfs `http_proxy` settings. Such
upstreams block most datacenter proxy IPs as well, so list every proxy that is known to pass. A pass through the proxy is reported as `"via_proxy": true` on the
result and files no issue; if the proxy also fails, the table is reported as `upstream-unreachable`
exactly as before. Only blocked tables touch the proxy. Without the secret, nothing changes.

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
`scripts/source_pr_gate.py`, run by the `Source PR gate` job in the Main Extension Distribution
Pipeline against the `open_data_duck` binary built from the PR itself:

- every table-level validation pair is executed: `direct_sql` and `odd_sql` must return the same
  rows (`compare: exact | set | count`; zero rows on both sides is a failure, not a pass);
- the canary schema probe (`SELECT * FROM <table ref> LIMIT 0` vs `columns_hint`) must report no
  breaking issue for the changed sources.

Only sources whose `registry/sources/<id>.yml` changed in the PR are gated; `metadata-only`,
`connector-blocked`, and auth-required sources without a key are skipped. A PR that touches no
registry source passes trivially. Run it locally the same way:

```
uv run python scripts/source_pr_gate.py --source <source-id> \
  --install-repository <dir with v2.0.0/<platform>/open_data_duck.duckdb_extension.gz>
```
