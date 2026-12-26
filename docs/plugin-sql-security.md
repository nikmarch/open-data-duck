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

With `enable_external_access = false`, DuckDB refuses GDAL `/vsi` paths. ODD then reads `/vsizip/vsicurl/https://host/...` as `zip://https://host/...`. Load `zipfs` and add `zip://https://` to `allowed_directories` before turning external access off.

Exceptions, listed by source:

- `gdelt.events` may use plain `http` for `data.gdeltproject.org`.
- `open-data-duck.csv-reader-options-fixture` may read `test/fixtures/`. No other source id can.

### Extensions

A source may only declare these DuckDB extensions: `encodings`, `excel`, `httpfs`, `parquet`, `rdf`, `spatial`, `stac`, `zipfs`.

### Isolated instance

Release and discovery SQL runs in its own in-memory DuckDB instance, not on the caller's database. The instance is created on first use, one per caller database, and lives in the caller's object cache so it goes away with the caller. It cannot see the caller's tables, attached databases, variables, secrets or settings, and the caller never sees anything it does.

Inside that instance:

- The local file system is closed. The only read-only exceptions are the `.duckdb_extension` files `LOAD` reads and the system CA bundles `httpfs` needs for TLS. Every write, directory listing and glob is refused.
- The configuration is locked (`lock_configuration`). The one setting still admitted is `force_download`, and only Open Data Duck itself sets it, after the guard has accepted the source SQL, for sources that declare `discovery.force_download: true` (hosts that answer DuckDB's HTTP `HEAD` probe or its range requests with an error). The same declaration makes the facade read those hosts with `force_download` in the caller's session, through a per-host answer on the connection's file opener rather than a `SET`, so the caller's own setting is never read or changed and a `lock_configuration` session is unaffected. The source SQL still cannot contain `SET`.
- Extensions do not autoload or autoinstall. `INSTALL` for a source's declared extensions runs on the caller's database, which is the one allowed to write the extension directory; only `LOAD` runs in the isolated instance, and only for the allowlisted names above.
- Persistent secrets are off. The `http.identify` User-Agent secret is created as a temporary secret in the instance, never on the caller.
- It runs single-threaded and has no temporary directory to spill to.

To reach the same hosts the caller can, the instance starts with a copy of the caller's extension directory, extension-signing settings and HTTP transport settings (`ca_cert_file`, `enable_server_cert_verification`, `http_proxy*`). Nothing about the caller's data is copied.

Table SQL (`reader: sql`) still binds on the caller's connection: it is what the caller's `SELECT` reads, and it is checked by the parsed-tree rules above plus the hostname and reader allowlists.

The isolation is the floor under the statement guard and the parsed-tree check, not a replacement for them. Together these rules mean source-controlled SQL cannot attach new databases, mutate caller state, load arbitrary extensions, or call the known DuckDB session/secret inspection APIs. `test/sql/source_sql_sandbox.test` proves the floor on its own: in a test build (`-DODD_TEST_HOOKS=ON`) the setting `odd_test_skip_sql_policy` turns the guard and tree check off, and injected discovery SQL still cannot read the caller's tables, variables, secrets or settings, or any local file, and leaves the caller's catalog unchanged.

## The same rules in CI

`odd validate` applies the same rules through `odd/source_sql_policy.py`. When a discovery query needs no network, it also runs the query with external access disabled and checks the returned rows.

`tests/test_source_sql_policy.py` fails when the Python and C++ lists differ. To allow a new reader, option or extension, add it to both files.

## Limitations

- The boundary limits what SQL can read. It does not judge whether a remote host is trustworthy; source review does that.
- A source's API key is sent wherever that source's own URLs point.
- This is not a complete sandbox for arbitrary plugins. If future sources need more powerful plugin code, they should get a separate reviewed capability model instead of widening these rules.
