# Source contract canary

Open Data Duck runs a daily source contract canary to detect upstream changes before users find them.

## Daily check

The daily GitHub Action runs `scripts/source_contract_canary.py`.

For each queryable candidate/verified source table with a table validation pair, it:

- installs the latest published Open Data Duck extension from the GitHub Pages extension repository
- runs the setup statements from the table's `odd_sql` validation SQL
- inspects `SELECT * FROM <table ref> LIMIT 0` against the ODD facade table
- compares the observed facade columns against registry `columns_hint`
- treats missing expected columns as breaking
- treats extra observed columns as informational
- creates, updates, or closes one GitHub issue per broken source/table

The daily check intentionally uses schema binding and tiny validation SQL, not broad row scans.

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

## Weekly next step

The next layer should be a separate weekly result-value canary.

That weekly job should run each table's validation pair as a real query:

- execute `direct_sql`
- execute `odd_sql`
- compare deterministic expected result shape/count/sample
- retry once before filing
- use stricter timeouts and sharding than the daily schema job

Keep this weekly check separate from the daily schema canary. A slow provider or broad scan should not hide the cheap signal that a table no longer binds or a column disappeared.
