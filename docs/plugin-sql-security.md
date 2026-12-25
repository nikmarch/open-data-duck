# Source SQL security boundary

Open Data Duck treats registry-provided SQL as untrusted input.

Three kinds of source-controlled SQL run inside the extension:

- `release.latest.resolve_sql`
- `discovery.discover_sql`
- table SQL: the query a discovery row returns when its reader is `sql`

User-facing SQL returned by `open_data_sql()` and `open_data_validation_sql()` is only rendered for the caller to inspect or run. Open Data Duck does not execute those recipes on the caller's behalf.

## Threat model

A malicious or compromised source definition, or a hostile upstream response used in discovery, must not be able to read or reuse private data from the caller's DuckDB session. This includes:

- tables or views in the caller's databases;
- attached databases or schemas that may contain private data;
- DuckDB user variables or settings that may contain tokens;
- DuckDB secrets/credentials;
- local files.

## Enforced boundary

The extension checks source SQL after `{release}` and the API key are filled in, so the query it checks is the query that runs.

### Statement guard

Source SQL is constrained to a single `SELECT`/`WITH` query. The guard rejects statement chaining and blocks session- or filesystem-mutating tokens such as `ATTACH`, `LOAD`, `INSTALL`, `CREATE`, `COPY`, `SET`, `RESET`, and `PRAGMA`. It also blocks explicit session/secret inspection through `getvariable`, `current_setting`, `duckdb_settings`, and `duckdb_secrets`.

### Parsed-tree check

DuckDB then parses the query, and `SourceSqlPolicy` (`src/source_sql_policy.cpp`) walks the parsed tree:

- **Tables.** A table name must be a CTE that is visible at that point in the query. For example, `SELECT * FROM private_table` is refused.
- **Table functions.** Only listed functions are allowed. `query()`, `query_table()` and `duckdb_*()` are not listed.
- **Reader URLs.** The first argument of a reader must start with a literal remote host. `'https://example.com/' || year || '.csv'` is accepted. `'https://' || host` is refused, because the host is not literal.
- **Reader options.** Only listed options are allowed. For example, `store_rejects` is refused because it creates tables in the caller's session.
- **Scalar functions.** Functions that read session state, such as `getvariable`, are refused. So are schema-qualified calls.
- **User macros.** A function name that resolves in one of the user's databases is refused, because a macro can read private tables. This also applies when a user macro has the same name as a built-in function. Only the extension can check this; `odd validate` cannot see the user's macros.

### Paths returned by discovery

A discovery row with a reader other than `sql` must use a listed reader and an allowed remote path. The check runs before the row is cached or listed in `odd.tables`.

Allowed path forms:

- `https://host/...`
- `s3://bucket/...`
- `zip://https://host/...`
- `/vsicurl/https://host/...` and `/vsizip/vsicurl/https://host/...` for `ST_Read`

Exceptions, listed by source:

- `gdelt.events` may use plain `http` for `data.gdeltproject.org`.
- `open-data-duck.csv-reader-options-fixture` may read `test/fixtures/`. No other source id can.

### Extensions

A source may only declare these DuckDB extensions: `encodings`, `excel`, `httpfs`, `parquet`, `rdf`, `spatial`, `stac`, `zipfs`.

### Separate connection

Release and discovery SQL runs through a separate DuckDB connection and loads only the source's declared DuckDB extensions into that discovery path.

The only session setting Open Data Duck changes there on a source's behalf is `force_download`, and only when the source declares `discovery.force_download: true` (for GET-only endpoints that answer DuckDB's HTTP `HEAD` probe with an error). The extension runs `SET force_download = true` itself on the separate discovery connection, after the guard has accepted the source SQL; the source SQL still cannot contain `SET`, and the caller's session keeps its own value because `force_download` is session-local.

Together these rules mean source-controlled SQL cannot attach new databases, mutate caller state, load arbitrary extensions, or call the known DuckDB session/secret inspection APIs.

## The same rules in CI

`odd validate` applies the same rules through `odd/source_sql_policy.py`. When a discovery query needs no network, it also runs the query with external access disabled and checks the returned rows.

`tests/test_source_sql_policy.py` fails when the Python and C++ lists differ. To allow a new reader, option or extension, add it to both files.

## Limitations

- The separate connection still opens the caller's database instance. The parsed-tree check is what stops discovery SQL from naming a user table. Running discovery in its own in-memory instance is the remaining part of issue #1409.
- The boundary limits what SQL can read. It does not judge whether a remote host is trustworthy; source review does that.
- A source's API key is sent wherever that source's own URLs point.
- This is not a complete sandbox for arbitrary plugins. If future sources need more powerful plugin code, they should get a separate reviewed capability model instead of widening these rules.
