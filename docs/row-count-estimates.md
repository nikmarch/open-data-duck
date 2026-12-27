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

## Weekly count

The [source contract canary](source-contract-canary.md) does the counting. Each provider has one stable count day per week (UTC), derived from the same key as its hourly shard. On that day the provider's hourly run also runs `SELECT count(*) FROM <ref>`, after the schema result is saved.

- Only tables whose direct schema read passed are counted. Counts never use `CANARY_HTTP_PROXY`.
- `upstream-reported` tables and tables that need a filter are skipped.
- Each count runs in its own process with a timeout. A timeout or error keeps the previous value and does not affect the source contract result.
- Results are saved under `row_count` in the canary report, with an exact `counted_at` time.
- If GitHub skips the provider's hourly run on its count day, the next count is a week later.

How `rows_basis` is chosen for a table without one: `sample` when the table text calls the facade a fixed or bounded sample, or the source's discovery SQL caps its rows (`$limit=`, `resultRecordCount=`, `LIMIT n`); otherwise `full`. A basis already in the registry wins, so correct a wrong first guess once in review.

### Suspicious drops

A `full` table that drops to 0 or loses more than 50% of `rows_estimate` is recounted once. If the recount agrees, the canary opens or updates one `row-count-drop` issue for the source. The issue also gets the `blocked` label, so no agent accepts the lower number on its own.

The issue closes when a later count recovers. To accept the new count, set `rows_estimate` and `rows_as_of` in the registry. The source's next daily check closes the issue.

## Weekly PR

`.github/workflows/row-count-refresh.yml` runs every Monday and on `workflow_dispatch`. It counts nothing. It downloads the canary reports of the last 14 days, picks the newest count per table, and opens or updates one draft PR from the `automation/row-count-refresh` branch.

The PR changes only `rows_*` lines. Suspicious drops, and counts not newer than `rows_as_of`, are left out and listed in the job log.

## Run it locally

For one source:

```text
uv run python scripts/source_contract_canary.py --source owid.co2-energy --count-day all
uv run python scripts/row_count_refresh.py source-contract-report.json
```
