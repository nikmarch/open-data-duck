# Row-count estimates

Each queryable table can carry a dated row-count estimate:

```yaml
tables:
- id: co2_emissions
  ref: odd.owid.latest.co2_emissions
  rows_estimate: 56269
  rows_as_of: '2026-12-15'
  rows_basis: full
```

- `rows_estimate`: row count of the table the facade exposes. Non-negative integer.
- `rows_as_of`: UTC date of the measurement, quoted `'YYYY-MM-DD'`.
- `rows_basis`:
  - `full`: ODD counted the whole facade with `count(*)`.
  - `upstream-reported`: the publisher's own count, for tables too large or slow to count. The refresh never overwrites it.
  - `sample`: the facade is a fixed bounded slice (API smoke samples, `$limit`-capped SODA reads). The count describes the slice, not the dataset.

The three fields are all set or all absent; `odd validate` rejects a partial set. Leave them absent when the count is unknown. Never invent a number.

Source pages and `odd show` render the estimate as `~56.3k rows (2026-12-15, full)`.

## Weekly refresh

`.github/workflows/row-count-refresh.yml` runs `scripts/row_count_refresh.py --apply` every Monday and on `workflow_dispatch` (optional single `source` input). It:

- measures every candidate/verified table that has a `ref` and a validation pair, with `SELECT count(*) FROM <ref>` in a separate process per table and a per-table timeout
- keeps the previous values when a table times out, fails, or its upstream is unreachable
- edits only the three `rows_*` lines of each table, so the diff stays small
- opens or updates one draft PR from the `automation/row-count-refresh` branch, with the per-table report as a run artifact

How `rows_basis` is chosen for a table without one: `sample` when the table text calls the facade a fixed or bounded sample, or the source's discovery SQL caps its rows (`$limit=`, `resultRecordCount=`, `LIMIT n`); otherwise `full`. A basis already in the registry wins, so correct a wrong first guess once in review.

Run it locally for one source:

```text
uv run python scripts/row_count_refresh.py --source owid.co2-energy --apply
```
