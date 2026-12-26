# Open Data Duck

<p align="center">
  <img src="docs/assets/brand/odd-wordmark.svg" alt="Open Data Duck" width="360">
</p>

**Query public data by name, in DuckDB.** No hunting for files or guessing formats. The data comes straight from the publisher.

For example, DuckDB cannot open the Census Bureau's county population file with its default settings:

```sql
SELECT count(*)
FROM 'https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/counties/totals/co-est2025-alldata.csv';
-- CSV Error on Line: 1838 ... This file is not utf-8 encoded.
```

Open Data Duck knows where the file is and how to read it:

```sql
INSTALL open_data_duck FROM community;
LOAD open_data_duck;
ATTACH ':memory:' AS odd (TYPE open_data_duck);

SELECT CTYNAME AS county, STNAME AS state,
       POPESTIMATE2025 - ESTIMATESBASE2020 AS change
FROM odd.census_popest.v2025.county_totals
WHERE SUMLEV = '050'
ORDER BY change DESC
LIMIT 3;
```

| county | state | change |
| --- | --- | ---: |
| Harris County | Texas | 314618 |
| Maricopa County | Arizona | 264256 |
| Collin County | Texas | 230978 |

- **One naming pattern.** Every table is `odd.<publisher>.<release>.<table>`, so you can join data from different publishers in ordinary SQL.
- **Notes on the traps.** Every table comes with warnings, such as "this file mixes state and county rows, so an unfiltered sum double counts".
- **Daily checks.** An automated job looks for sources that moved, changed or went down.
- **No copies.** DuckDB reads from the publisher when you run the query. If the publisher is down, so is the table.

Some API-backed tables return a fixed sample instead of the full dataset. Their descriptions say so.

[Browse the sources](https://nikmarch.github.io/open-data-duck/sources.html)

## Quick start: install Open Data Duck

Use the signed DuckDB community build when you want the normal stable install path:

```sql
INSTALL open_data_duck FROM community;
LOAD open_data_duck;
SELECT open_data_duck_ping();
SELECT count(*) > 0 FROM open_data_sources();
```

For the latest build from this repository, install directly from nikmarch's temporary DuckDB custom extension repository published by GitHub Pages. It serves the newest published Open Data Duck build for the current DuckDB version and platform, so it can be ahead of the community build.

```sql
-- Start DuckDB as: duckdb -unsigned :memory:
FORCE INSTALL open_data_duck FROM 'https://nikmarch.github.io/open-data-duck/extensions';
LOAD open_data_duck;
SELECT open_data_duck_ping();
SELECT count(*) > 0 FROM open_data_sources();
```

Expected output includes:

```text
open_data_duck: pong
true
```

The nikmarch builds are temporary unsigned builds, not signed community artifacts. Start DuckDB with unsigned extensions enabled when using that direct latest-build path.

## Query with the ODD catalog

After loading the extension, attach the virtual ODD catalog and query table facades directly. You should not need to write `read_parquet`, `ST_Read`, or source-specific release/path plumbing for the common Overture, Census, and NOAA flows.

```sql
LOAD open_data_duck;

-- Attach the virtual ODD catalog.
ATTACH ':memory:' AS odd (TYPE open_data_duck);

-- Search the attached index view. Every source carries 1-3 categories (primary first);
-- the vocabulary is the domain list in docs/source-coverage.yml.
SELECT id, name, categories
FROM odd.index
WHERE list_contains(categories, 'property-housing')
   OR name ILIKE '%building%';

-- Sources per country. States and cities roll up: US-CA and US-IL count as US.
SELECT split_part(place.code, '-', 1) AS country, count(DISTINCT id) AS sources
FROM (SELECT id, unnest(geography) AS place FROM odd.index)
WHERE place.level IN ('country', 'state', 'city')
GROUP BY country
ORDER BY sources DESC;

-- Whole-word search: 'rent' matches "rents" but not "current"; every term must match.
SELECT id, name FROM open_data_search('rent france');

-- Inspect available data tables (discovered lazily from each source, cached per process).
SELECT table_reference, resolved_table_reference, reader, path, auth_required, auth_status
FROM odd.tables
WHERE table_reference = 'odd.overturemaps.latest.building';

-- Query the matched table through an ODD table facade.
SELECT id, bbox
FROM odd.overturemaps.latest.building
WHERE bbox.xmin <= -149
  AND bbox.xmax >= -150
  AND bbox.ymin <= 61
  AND bbox.ymax >= 60
LIMIT 10;
```

`odd.index` is the SQL-searchable catalog view. Each source that exposes data tables carries a `namespace` such as `odd.overturemaps.latest`. The native extension exposes the catalog through `ATTACH ... (TYPE open_data_duck)` and resolves `namespace.<table>` references with replacement scans into DuckDB readers. Query `odd.tables` first and copy either the `table_reference` alias or the `resolved_table_reference` exact-release path; quoted release segments such as `"2026-12-16.0"` are normal DuckDB identifiers. Overture facade table names are singular, for example `place`, `building`, `address`, and `segment`. Keep bbox filters tight; Overture tables are large.

### How `latest` tables are discovered

The registry stores no table paths. Each source with a namespace carries two SQL snippets:

- `release.latest.resolve_sql` returns the current release id (Overture: the `latest` child of `https://stac.overturemaps.org/catalog.json`; Census: the newest `GENZ<year>` directory; NOAA: the newest `by_year` file).
- `duckdb.tables.discover_sql` returns one `(name, reader, path)` row per table for a given `{release}` (Overture: every STAC collection of the release; Census: every county/tract shapefile at every scale). CSV-backed facades may return optional trailing `layer` and `reader_options` columns; `reader_options` is a JSON object of whitelisted DuckDB CSV reader arguments such as `delim`, `columns`, `encoding`, and `ignore_errors`.

Some public hosts reject DuckDB's default HTTP `User-Agent` but accept any agent that names a maintainer contact (CMS `data.cms.gov` and BLS `download.bls.gov` are two; BLS additionally rejects agents that mention `github.com`, so the contact is an e-mail, not a URL). A source may opt in with `http: {identify: true, scopes: [https://<host>/]}`; before release lookup, discovery, and reader binding the extension then creates one scoped `TEMP SECRET (TYPE http)` per host carrying `open-data-duck/<version> (nik@marchen.co)`. Sources cannot choose the agent string or add other headers, and the secret applies only under the declared `https://<host>/` scope.

On the first touch of `odd.tables` or of any `namespace.<table>` in a process, the extension runs both snippets on its own connection and caches the rows for that `source@release`. A source whose discovered paths expire (the FBI Crime Data Explorer hands out 15-minute pre-signed S3 URLs from a signer endpoint) sets `discovery.cache_ttl_seconds` below that lifetime so a long session re-runs discovery instead of reading a dead URL; a source whose hosts reject DuckDB's HTTP `HEAD` probe or its range requests sets `discovery.force_download: true`; the extension then runs discovery with `force_download` on its own connection and, when the facade binds a reader in the caller's session, answers `force_download = true` for that source's hosts through the connection's file opener (the caller's own setting is never read or changed, `lock_configuration` sessions are unaffected, and no `SET` is needed before `FROM odd.<provider>.<release>.<table>`). `odd.tables` discovers sources during scan rather than bind, so `LIMIT` and early catalog browsing do not force every source to resolve up front. Required API-key sources without a usable key still appear in `odd.tables` from registry metadata with `auth_required = true` and `auth_status = 'missing_key'`; inspect `odd.auth` / `open_data_auth()` for the detailed setup metadata. Directly querying a key-gated facade still fails fast with the source-specific `SET <setting> = '<secret>'` / environment-variable guidance before discovery touches the API. Pin a release with the source's `release.pinned.duckdb_setting` variable; the pin always wins over the lookup and gets its own cache entry:

```sql
SET VARIABLE overture_release = '2026-12-16.0';
SELECT open_data_release('overture.maps.release');  -- 2026-12-16.0
RESET VARIABLE overture_release;
SELECT open_data_release('overture.maps.release');  -- resolved from the STAC catalog, then cached
SELECT table_reference, resolved_table_reference, source_release, path FROM odd.tables WHERE source_id = 'overture.maps.release';
```

One upstream being down does not take the catalog down with it. When a source's `resolve_sql` or `discover_sql` fails during an `odd.tables` scan (an HTTP 403 on its manifest, no network, a reader extension that cannot be installed), the scan lists that source's registry-declared `table_reference` rows with `discovery_status = 'unreachable'` and the error text in `discovery_error`, then moves on; healthy sources report `discovery_status = 'discovered'` and key-gated sources without a key report `'auth_required'`. The failure is remembered for five minutes, so repeated scans in the same session do not go back out to a slow or rate-limiting upstream; pinning the release or configuring a key retries at once. Reading an unreachable facade directly still raises the real error, and pinning its release restores it. `SET odd_strict_discovery = true;` brings back fail-fast behaviour for CI and canaries:

```sql
SELECT source_id, discovery_error FROM odd.tables WHERE discovery_status = 'unreachable';
SET odd_strict_discovery = true;  -- the next odd.tables scan raises on the first unreachable source
```

Shapefile-backed facades (`census.cartographic.*`, `naturalearth.*`, `usgs.gnis.*`) read over HTTPS through the `spatial` extension, whose bundled libcurl does not find the system certificates on Windows or Debian/Ubuntu. Before loading `spatial` for such a source the extension points it at the OS store itself: `CURL_SSL_BACKEND=schannel` on Windows and `CURL_CA_BUNDLE=<system bundle>` on Linux. Any of these variables you set yourself (`CURL_CA_BUNDLE`, `SSL_CERT_FILE`, `GDAL_CURL_CA_BUNDLE`, `CURL_SSL_BACKEND`) are left untouched, and sessions that never read a spatial facade keep their environment unchanged.

## Inspect sources and generated SQL

The extension still exposes registry metadata and SQL snippets for debugging, comparison, and release validation. Treat these as inspection surfaces; user-facing examples should prefer the ODD catalog facade above.

```sql
LOAD open_data_duck;

SELECT id, name, status FROM open_data_sources();
SELECT id, name, namespace FROM open_data_search('building');
SELECT table_reference, resolved_table_reference, reader, path, auth_required, auth_status FROM open_data_tables();
SELECT open_data_sql('overture.maps.release');
SELECT open_data_validation_sql('overture.maps.release');
```

From the repo CLI, you can inspect the same registry-backed SQL without loading the extension:

```bash
uv run odd search overture
uv run odd show overture.maps.release
uv run odd sql overture.maps.release
uv run odd sql overture.maps.release --validation --no-install
```

## Native SQL surfaces

Implemented native functions:

- `open_data_duck_ping()`
- `open_data_duck_version()`
- `open_data_duck_user_agent()` (the `open-data-duck/<version> (<maintainer e-mail>)` string sent to `http.identify` hosts)
- `open_data_duck_registry_source_count()`
- `open_data_duck_registry_json()`
- `open_data_sources()`
- `open_data_search(query)`
- `open_data_tables()`
- `open_data_sql(id)`
- `open_data_validation_sql(id)`
- `open_data_release(id)`
- `open_data_nasa_power_daily_point_get(url)` — bounded GET-only wrapper for the NASA POWER daily point API
- `open_data_pxweb_v1_post(table_url, query_json)` — PxWeb API v1 POST wrapper (needs `httpfs`). Sends the JSON `query` array to a `https://.../api/v1/...` table (with or without a `.px` suffix) with `response.format = json` forced, and returns long rows: one `VARCHAR` column per dimension, one `DOUBLE` column per measure, `..` as `NULL`.
- `open_data_bls_series(url)` / `open_data_fred_series(url)` — WHERE-parameterized BLS and FRED series scans; see the parameterized facades table below.

Table namespaces today, each discovered from the source at first use. The replacement scan binds discovered tables to DuckDB reader functions internally:

| namespace | tables | reader | pin variable |
| --- | --- | --- | --- |
| `odd.overturemaps.latest` | every STAC collection of the release (`building`, `place`, `segment`, `address`, `division`, `land`, `water`, ...) | `read_parquet` | `overture_release` |
| `odd.census.latest` | `county_20m`, `county_5m`, `county_500k`, `tract_5m`, `tract_500k`, ... | `st_read` (needs `LOAD spatial`) | `census_cartographic_year` |
| `odd.noaa.latest` | `ghcn_daily`, `storm_events_details`, `storm_events_fatalities`, `storm_events_locations` | `read_csv` | `noaa_ghcn_year`, `noaa_storm_events_year` |
| `odd.wri.latest` | `global_power_plants` | `read_csv` | `wri_global_power_plants_release` |

Parameterized API facades read the WHERE clause instead of a fixed file. The scan receives DuckDB's pushed-down constant filters on `series_id` (`=`, `IN`) and on the time column (`=`, `<`, `<=`, `>`, `>=`, `BETWEEN`), turns them into one bounded API request, and DuckDB re-applies every filter to the returned rows. A query without a constant `series_id` filter is refused instead of fetching the world:

| table | reader | pushed filters | key |
| --- | --- | --- | --- |
| `odd.bls.latest.series` | `open_data_bls_series` | `series_id` (≤25 ids, 50 keyed), `year` (≤10 year span, 20 keyed) | optional `odd_bls_api_key` / `BLS_API_KEY` |
| `odd.fred.latest.series` | `open_data_fred_series` | `series_id` (≤10 ids, one request each), `date` | required `odd_fred_api_key` / `FRED_API_KEY` |

```sql
SELECT series_id, year, period, value
FROM odd.bls.latest.series
WHERE series_id IN ('CES0000000001', 'LNS14000000') AND year >= 2025
ORDER BY series_id, year, period;
```

### Registry validation pairs

The registry contract uses proof instead of brochure metadata. The old registry shape required descriptive fields such as `description` and `homepage`; those are now optional. The required source fields are the smaller legal/execution core: `id`, `name`, `status`, `source_type`, `authority`, `license_url`, `attribution`, and `duckdb`.

There is no separate `freshness` contract. If a source needs update logic, keep it in release discovery or a validation pair.

For queryable facade work, prefer table-level validation pairs over extra prose. Each `tables[]` entry can carry `validations` where every validation `id` is the canonical ODD table reference for that table, or a quoted exact-release version of the same table. The `odd_sql` side is the user-facing example snippet; the `direct_sql` side is only the control query used to prove ODD returns the same data:

```yaml
tables:
  - id: place
    ref: odd.overturemaps.latest.place
    description: Places and points of interest. One row per Overture place feature.
    validations:
      - id: odd.overturemaps.latest.place
        direct_sql: |
          SELECT ... FROM read_parquet('s3://.../theme=places/type=place/*')
        odd_sql: |
          SELECT ... FROM odd.overturemaps.latest.place
        compare: exact
```

For exact releases, keep the upstream release readable and quote only the identifier segment that DuckDB cannot parse unquoted:

```sql
SELECT * FROM odd.overturemaps."2026-12-16.0".place;
```

The same validation should select the same columns, filters, ordering, and limit in direct SQL and ODD SQL so the result sets can be compared.

## Latest nikmarch build repository

If the community build lags behind the repository, GitHub Pages publishes the latest nikmarch DuckDB custom repository:

```text
https://nikmarch.github.io/open-data-duck/extensions/v2.0.0/linux_amd64/open_data_duck.duckdb_extension.gz
https://nikmarch.github.io/open-data-duck/extensions/v2.0.0/osx_arm64/open_data_duck.duckdb_extension.gz
https://nikmarch.github.io/open-data-duck/extensions/v2.0.0/windows_amd64/open_data_duck.duckdb_extension.gz
```

```sql
-- Start DuckDB as: duckdb -unsigned :memory:
FORCE INSTALL open_data_duck FROM 'https://nikmarch.github.io/open-data-duck/extensions';
LOAD open_data_duck;
SELECT open_data_duck_ping();
```

Use this path when you need the latest repository build instead of the community build. It fetches the latest GitHub Pages-published build for the current DuckDB version and platform. This is still a temporary unsigned bridge; use `INSTALL open_data_duck FROM community;` when you want the signed community install path.

## Development

```bash
uv sync --extra dev
uv run pytest
uv run odd validate
```

Build the native extension:

```bash
git submodule update --init --recursive
make release
make test-extension-sql
```

Source definitions live one-per-file under `registry/sources/`. Keep `registry/sources.yml` as the small index file so parallel source PRs stay additive.

The native build generates the embedded registry header as needed. To exercise derived registry outputs without committing them:

```bash
uv run odd generate-extension-registry --output /tmp/open_data_duck_registry.generated.hpp
uv run odd generate-index --output-dir /tmp/odd-docs
uv run odd generate-site --output /tmp/odd-site-index.html
```

Useful CLI commands:

```bash
uv run odd search overture
uv run odd show overture.maps.release
uv run odd index
uv run odd index --format json
```

MCP-compatible clients can query ODD through an existing DuckDB MCP server or inspect ODD registry metadata through the bundled MCP server. See [Open Data Duck with MCP clients](docs/mcp.md).

Render a local Overture spatial-query map from a pre-community release:

```bash
scripts/render_spatial_map.py \
  --lat 61.60757040082204 \
  --lon -149.38067090928263 \
  --radius-m 100 \
  --limit 5 \
  --release-tag v0.1.0-pre.N \
  --output /tmp/odd-spatial-map.png
```

The helper downloads DuckDB v2.0.0 plus the selected `open_data_duck` release asset, resolves the Overture release through ODD, runs bounded spatial queries, and writes both a PNG map and a Markdown report.

Optional network smoke tests:

```bash
ODD_DUCKDB_NETWORK_TESTS=1 uv run --extra dev pytest tests/test_duckdb_execution.py -k real_duckdb_can_install_and_load_supported_extensions
ODD_ARCGIS_NETWORK_TESTS=1 uv run --extra dev pytest tests/test_arcgis_engine.py
ODD_SOCRATA_NETWORK_TESTS=1 uv run --extra dev pytest tests/test_socrata_engine.py
```

## Project notes

- Source lifecycle: `metadata-only` means legal/table metadata without queryable ODD facades; `candidate -> verified -> deprecated` are queryable facade states; `connector-blocked` means the source is authoritative but the DuckDB engine path still needs work.
- Candidate sources come from existing open-data catalogs; see [registry-backed source scouting](docs/source-harvesting.md).
- Engine work is tracked in the [Engine maintenance track](docs/engine-maintenance.md).
- Architecture maps live in [docs/architecture](docs/architecture/README.md), with diagrams for the CLI/registry flow, generated registry header, schema manifest, and native ODD facade replacement scans.
- Source-controlled discovery SQL runs inside the [source SQL security boundary](docs/plugin-sql-security.md), isolated from the caller's session secrets and attached databases.
- AI capability metadata maps table provenance to schema.org and keeps ODD analytics hints in [docs/ai-capability-metadata.md](docs/ai-capability-metadata.md).
- Community submission notes live in [`docs/community-extension-submission.md`](docs/community-extension-submission.md), with the descriptor at [`docs/community-extensions/open_data_duck/description.yml`](docs/community-extensions/open_data_duck/description.yml).
- Legal/project policy docs: [Terms](TERMS.md), [Privacy](PRIVACY.md), [Security](SECURITY.md), [Contributing](CONTRIBUTING.md), [Code of Conduct](CODE_OF_CONDUCT.md), and [data source policy](docs/legal/data-source-policy.md).
- MCP server for AI clients: `uv sync --extra mcp && uv run open-data-duck-mcp`. For real SQL execution through Claude, Hermes, and other MCP-compatible clients, see [`docs/mcp.md`](docs/mcp.md).

Non-goals:

- no copied public datasets in this repo
- no private, paid, gray-area, or key-gated sources
- no scraping where terms do not allow it
