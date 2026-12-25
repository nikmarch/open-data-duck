#pragma once

#include "duckdb.hpp"

namespace duckdb {

class QueryNode;

//! What source-controlled SQL may read. Mirrors odd/source_sql_policy.py, which applies the same
//! rules in `odd validate`; tests/test_source_sql_policy.py keeps the lists identical.
class SourceSqlPolicy {
public:
	//! Parses one SELECT. Throws unless it only reads its own CTEs, listed table functions and remote URLs.
	//! Needs an active transaction: function names are looked up in the context's search path.
	static unique_ptr<QueryNode> ParseQuery(ClientContext &context, const string &source_id, const string &purpose,
	                                        const string &sql);
	//! Throws unless a discovery row pairs a listed reader with a remote path.
	static void CheckTable(const string &source_id, const string &table_name, const string &reader, const string &path);
	//! Throws unless the DuckDB extension is one that sources may load.
	static void CheckExtension(const string &source_id, const string &extension_name);
	//! Whether url, or the literal start of a computed one, names a complete remote host.
	static bool IsAllowedUrl(const string &source_id, const string &url);
};

} // namespace duckdb
