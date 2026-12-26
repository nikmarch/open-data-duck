#pragma once

#include "duckdb.hpp"

namespace duckdb {

//! The isolated in-memory DuckDB instance that runs a source's `release.latest.resolve_sql` and
//! `discovery.discover_sql` (issue #1424). One instance per caller database, created on first use
//! and kept in the caller's ObjectCache, so it dies with the caller and `odd.tables` does not pay
//! a fresh startup plus extension load for every source.
//!
//! What the instance cannot see: the caller's tables, attached databases, variables, secrets and
//! settings. What it cannot do: read or write local files, except the system CA bundles httpfs needs
//! for TLS and the `.duckdb_extension` files `LOAD` reads; change any setting except `force_download`
//! (`lock_configuration` with `allowed_configs = ['force_download']`); autoload or autoinstall
//! extensions; persist secrets; spill to a temporary directory.
//!
//! What is carried over from the caller so remote readers keep working: `extension_directory`,
//! `allow_unsigned_extensions`, `allow_community_extensions`, `allow_extensions_metadata_mismatch`,
//! the core HTTP transport settings (`http_proxy*`, `ca_cert_file`, `enable_server_cert_verification`).
class SourceSqlSandbox {
public:
	//! The sandbox of the database `caller` belongs to. Creates it on first use.
	static SourceSqlSandbox &Get(ClientContext &caller);

	//! A fresh connection into the isolated instance. Session-local settings such as `force_download`
	//! live and die with it.
	unique_ptr<Connection> Connect();

	//! The isolated instance.
	DatabaseInstance &GetDatabase();

	//! Whether `extension_name` is loaded in the isolated instance.
	bool ExtensionIsLoaded(const string &extension_name);

	//! Local paths the sandbox file system lets a read-only open through. Exposed for tests.
	static bool IsReadableLocalPath(const string &path, const vector<string> &readable_files);

private:
	explicit SourceSqlSandbox(ClientContext &caller);

	unique_ptr<DuckDB> db;

	friend struct SourceSqlSandboxCacheEntry;
};

} // namespace duckdb
