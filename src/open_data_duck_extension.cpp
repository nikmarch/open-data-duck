#define DUCKDB_EXTENSION_MAIN

#include "open_data_duck_extension.hpp"
#include "open_data_duck_registry.generated.hpp"
#include "source_sql_policy.hpp"
#include "source_sql_sandbox.hpp"
#include "duckdb.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/common/file_opener.hpp"
#include "duckdb/common/json_document.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/common/types/date.hpp"
#include "duckdb/common/types/time.hpp"
#include "duckdb/common/types/timestamp.hpp"
#include "duckdb/common/unordered_set.hpp"
#include "duckdb/common/vector_operations/unary_executor.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/function/table_function.hpp"
#include "duckdb/function/replacement_scan.hpp"
#include "duckdb/catalog/default/default_views.hpp"
#include "duckdb/catalog/duck_catalog.hpp"
#include "duckdb/catalog/catalog_entry/duck_schema_entry.hpp"
#include "duckdb/catalog/catalog_entry/view_catalog_entry.hpp"
#include "duckdb/main/client_config.hpp"
#include "duckdb/main/client_context_state.hpp"
#include "duckdb/main/client_data.hpp"
#include "duckdb/main/config.hpp"
#include "duckdb/main/connection.hpp"
#include "duckdb/main/database.hpp"
#include "duckdb/main/secret/secret_manager.hpp"
#include "duckdb/main/http/http_retry_budget.hpp"
#include "duckdb/main/http/http_transport_manager.hpp"
#include "duckdb/main/http/http_util.hpp"

#include "duckdb/main/attached_database.hpp"
#include "duckdb/main/extension/extension_loader.hpp"
#include "duckdb/main/extension_helper.hpp"
#include "duckdb/parser/parser.hpp"
#include "duckdb/parser/expression/columnref_expression.hpp"
#include "duckdb/parser/expression/comparison_expression.hpp"
#include "duckdb/parser/expression/constant_expression.hpp"
#include "duckdb/parser/expression/function_expression.hpp"
#include "duckdb/parser/parsed_data/attach_info.hpp"
#include "duckdb/parser/tableref.hpp"
#include "duckdb/parser/tableref/subqueryref.hpp"
#include "duckdb/parser/tableref/table_function_ref.hpp"
#include "duckdb/execution/expression_executor.hpp"
#include "duckdb/planner/expression/bound_between_expression.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_comparison_expression.hpp"
#include "duckdb/planner/expression/bound_conjunction_expression.hpp"
#include "duckdb/planner/expression/bound_constant_expression.hpp"
#include "duckdb/planner/expression/bound_function_expression.hpp"
#include "duckdb/planner/expression/bound_operator_expression.hpp"
#include "duckdb/planner/operator/logical_get.hpp"
#include "duckdb/storage/storage_extension.hpp"
#include "duckdb/transaction/duck_transaction_manager.hpp"
#include <duckdb/parser/parsed_data/create_scalar_function_info.hpp>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <deque>
#include <future>
#include <limits>
#include <mutex>
#include <unordered_map>
#ifndef _WIN32
#include <unistd.h>
#endif

namespace duckdb {

//===--------------------------------------------------------------------===//
// Embedded registry (issue #31 contract, parsed once per process)
//===--------------------------------------------------------------------===//
struct DuckDBExtensionRequirement {

	string name;
	string repository;
};

struct OpenDataStaticTable {
	string ref;
	string name;
	//! tables[].api as JSON text (issue #1427): dialect, path, filters, columns for open_data_api_query.
	string api_json;
	//! tables[].pushed_filter.narrow, the WHERE example in the required-filter error.
	string api_example;
};

//! One place a source covers. code is ISO 3166-1 (country) or 3166-2 (state, city); empty when global.
struct SourcePlace {
	string level;
	string code;
	string name;
	string wikidata;
};

struct OpenDataSource {

	string id;
	string name;
	string source_type;
	string status;
	string authority;
	string license_url;
	string attribution;
	//! Topic categories from the registry's fixed vocabulary; the first is primary.
	vector<string> categories;
	vector<SourcePlace> geography;
	//! Every string under tables[] (descriptions, column hints, warnings, ...), searchable but not a column.
	vector<string> table_text;
	vector<DuckDBExtensionRequirement> extensions;
	//! discovery.namespace: odd.<provider>.<version> prefix of this source's data tables.
	string tables_namespace;
	//! Static table refs from registry metadata, used for catalog browsing before auth is configured.
	vector<OpenDataStaticTable> static_tables;
	//! discovery.discover_sql: SQL returning (name, reader, path) rows, with {release} substituted.
	string tables_discover_sql;
	//! discovery.cache_ttl_seconds: re-run discovery after this many seconds (0 = cache for the process lifetime).
	//! Sources whose discovered paths expire (pre-signed S3 URLs) set this below the signer's lifetime.
	int64_t discovery_cache_ttl_seconds = 0;
	//! discovery.force_download: the source's hosts answer DuckDB's HTTP HEAD probe or range requests with an
	//! error, so every read of them downloads the whole file. Applied on ODD's own discovery connection for
	//! resolve_sql/discover_sql, and on the facade read path through a per-host FileOpener answer
	//! (ForceDownloadFileOpener). The caller's session setting is never touched.
	bool discovery_force_download = false;
	//! First table validation's odd_sql, used as the source-level example SQL.
	string example_query;
	//! First table validation rendered as direct control + ODD facade SQL.
	string validation_query;
	//! auth metadata for sources that require user-provided values in discovered paths.
	string auth_type;
	string auth_placeholder;
	string auth_variable;
	string auth_env_var;
	string auth_query_parameter;
	string auth_url;
	bool auth_required = false;
	//! http.scopes: https://<host>/ prefixes that receive ODD's identifying User-Agent
	//! through a scoped TEMP http secret (http.identify: true). Empty when unset.
	vector<string> http_identify_scopes;
	//! release.latest.resolve_sql: SQL returning the current release id of a `latest` table.
	string latest_resolve_sql;
	//! release.pinned.duckdb_setting: user variable that pins the release instead.
	string pinned_variable;
	//! Lowercase whole-word tokens used by open_data_search(); mirrors odd.registry_model.Source.search_tokens().
	unordered_set<string> search_tokens;
};

static string JsonString(const JSONValue &object, const string &key) {
	auto member = object.GetMember(key);
	if (!member.IsValid() || !member.IsString()) {
		return string();
	}
	return member.GetString();
}

static vector<string> JsonStringArray(const JSONValue &object, const string &key) {
	vector<string> result;
	auto member = object.GetMember(key);
	if (!member.IsValid() || !member.IsArray()) {
		return result;
	}
	member.IterateArray([&](JSONValue item) {
		if (item.IsString()) {
			result.push_back(item.GetString());
		}
	});
	return result;
}

static bool JsonBoolean(const JSONValue &object, const string &key) {
	auto member = object.GetMember(key);
	return member.IsValid() && member.GetType() == JSONValueType::BOOLEAN && member.GetBoolean();
}

//! Non-negative integer member, or `fallback` when absent or not an integer.
static int64_t JsonNonNegativeInteger(const JSONValue &object, const string &key, int64_t fallback) {
	auto member = object.GetMember(key);
	if (!member.IsValid()) {
		return fallback;
	}
	if (member.GetType() == JSONValueType::SIGNED_INTEGER) {
		auto value = member.GetSignedInteger();
		return value < 0 ? fallback : value;
	}
	if (member.GetType() == JSONValueType::UNSIGNED_INTEGER) {
		auto value = member.GetUnsignedInteger();
		return value > static_cast<uint64_t>(std::numeric_limits<int64_t>::max()) ? fallback
		                                                                            : static_cast<int64_t>(value);
	}
	return fallback;
}

//! Every key and scalar under a JSON value, in document order. Mirrors odd.registry_model._flatten_text.
static void CollectJsonText(const JSONValue &value, vector<string> &out) {
	if (value.IsObject()) {
		value.IterateObject([&](const string &key, JSONValue child) {
			out.push_back(key);
			CollectJsonText(child, out);
		});
	} else if (value.IsArray()) {
		value.IterateArray([&](JSONValue child) { CollectJsonText(child, out); });
	} else if (value.IsString()) {
		out.push_back(value.GetString());
	} else if (value.IsNumber()) {
		out.push_back(value.ToString());
	}
}

static string Stripped(string value) {
	StringUtil::Trim(value);
	return value;
}

static vector<DuckDBExtensionRequirement> JsonDuckDBExtensions(const JSONValue &requirements_value) {
	vector<DuckDBExtensionRequirement> result;
	auto member = requirements_value.GetMember("duckdb_extensions");
	if (!member.IsValid() || !member.IsArray()) {
		return result;
	}
	member.IterateArray([&](JSONValue item) {
		DuckDBExtensionRequirement requirement;
		if (item.IsString()) {
			requirement.name = Stripped(item.GetString());
		} else if (item.IsObject()) {
			requirement.name = Stripped(JsonString(item, "name"));
			requirement.repository = Stripped(JsonString(item, "repository"));
		}
		if (!requirement.name.empty()) {
			result.push_back(std::move(requirement));
		}
	});
	return result;
}

static string ExtensionDisplayString(const DuckDBExtensionRequirement &extension) {
	if (extension.repository.empty()) {
		return extension.name;
	}
	return extension.name + " FROM " + extension.repository;
}

static vector<string> ExtensionDisplayStrings(const vector<DuckDBExtensionRequirement> &extensions) {
	vector<string> result;
	result.reserve(extensions.size());
	for (auto &extension : extensions) {
		result.push_back(ExtensionDisplayString(extension));
	}
	return result;
}

//===--------------------------------------------------------------------===//
// Source-controlled SQL sandbox
//===--------------------------------------------------------------------===//

static vector<string> TokenizeSourceSql(const string &sql) {
	vector<string> tokens;
	string current;
	for (auto c : sql) {
		if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_') {
			current.push_back(char(std::tolower(static_cast<unsigned char>(c))));
			continue;
		}
		if (!current.empty()) {
			tokens.push_back(current);
			current.clear();
		}
	}
	if (!current.empty()) {
		tokens.push_back(current);
	}
	return tokens;
}

static bool SourceSqlHasToken(const vector<string> &tokens, const string &needle) {
	for (auto &token : tokens) {
		if (token == needle) {
			return true;
		}
	}
	return false;
}

static void ValidateSourceControlledSql(ClientContext &context, const string &source_id, const string &purpose,
                                        const string &sql) {
	auto stripped = Stripped(sql);
	while (!stripped.empty() && stripped.back() == ';') {
		stripped.pop_back();
		stripped = Stripped(stripped);
	}
	if (stripped.empty()) {
		throw InvalidInputException("open_data_duck: source '%s' has empty %s SQL", source_id, purpose);
	}
	if (StringUtil::Contains(stripped, ";")) {
		throw InvalidInputException("open_data_duck: source '%s' %s SQL must be a single statement", source_id,
		                            purpose);
	}

	auto tokens = TokenizeSourceSql(stripped);
	if (!SourceSqlHasToken(tokens, "select") && !SourceSqlHasToken(tokens, "with")) {
		throw InvalidInputException("open_data_duck: source '%s' %s SQL must be a SELECT query", source_id,
		                            purpose);
	}
	const char *blocked_tokens[] = {"attach", "detach", "load",   "install", "create", "drop",  "alter",
	                                "insert", "update", "delete", "copy",    "export", "import", "call",
	                                "pragma", "set",    "reset",  "vacuum",  "checkpoint"};
	for (auto token : blocked_tokens) {
		if (SourceSqlHasToken(tokens, token)) {
			throw InvalidInputException("open_data_duck: source '%s' %s SQL uses blocked token '%s'", source_id,
			                            purpose, token);
		}
	}
	const char *secret_tokens[] = {"getvariable", "current_setting", "duckdb_settings", "duckdb_secrets"};
	for (auto token : secret_tokens) {
		if (SourceSqlHasToken(tokens, token)) {
			throw InvalidInputException("open_data_duck: source '%s' %s SQL may not inspect session state via '%s'",
			                            source_id, purpose, token);
		}
	}

	// The words above catch obvious misuse early. The parsed tree decides what the query may read.
	SourceSqlPolicy::ParseQuery(context, source_id, purpose, stripped);
}

static string ValidateExtensionIdentifier(const string &source_id, const string &kind, const string &value) {
	auto stripped = Stripped(value);
	if (stripped.empty()) {
		return stripped;
	}
	for (auto c : stripped) {
		if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_')) {
			throw InvalidInputException("open_data_duck: source '%s' declares invalid DuckDB extension %s '%s'",
			                            source_id, kind, value);
		}
	}
	return stripped;
}

static bool IsSafeHttpScope(const string &scope) {
	// https://<host>/ only: whole-host scope, no path, no credentials, no ports.
	const string prefix = "https://";
	if (!StringUtil::StartsWith(scope, prefix) || scope.back() != '/' || scope.size() <= prefix.size() + 1) {
		return false;
	}
	auto host = scope.substr(prefix.size(), scope.size() - prefix.size() - 1);
	for (auto c : host) {
		if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '-')) {
			return false;
		}
	}
	return true;
}

static string OpenDataDuckVersionString() {
#ifdef EXT_VERSION_OPEN_DATA_DUCK
	return EXT_VERSION_OPEN_DATA_DUCK;
#else
	return "dev";
#endif
}

//! Maintainer contact carried in ODD's User-Agent. Public hosts that police bots
//! want a return address: download.bls.gov answers 403 unless the agent carries an
//! e-mail and also 403s any agent that mentions github.com, so this is an e-mail
//! only, no project URL. data.cms.gov accepts the same string.
static constexpr const char *OPEN_DATA_DUCK_CONTACT_EMAIL = "nik@marchen.co";

//! ODD's own identifying User-Agent: `open-data-duck/<version> (<maintainer e-mail>)`.
static string OpenDataDuckUserAgent() {
	return "open-data-duck/" + OpenDataDuckVersionString() + " (" + OPEN_DATA_DUCK_CONTACT_EMAIL + ")";
}

static string HttpIdentitySecretName(const string &source_id, idx_t index) {
	string secret_name = "open_data_duck_http_";
	for (auto c : source_id) {
		if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) {
			secret_name.push_back(char(std::tolower(static_cast<unsigned char>(c))));
		} else {
			secret_name.push_back('_');
		}
	}
	return secret_name + "_" + std::to_string(index);
}

//! http.identify: create one scoped TEMP http secret per declared scope so every
//! httpfs request under that host carries ODD's User-Agent. Runs on the given
//! fresh connection (see ApplyTableOptions for why not the calling context);
//! TEMP secrets live in the database instance, so the caller's session sees them.
//! The `http` secret type is core DuckDB; httpfs reads it when it makes requests.
// Creates ODD's identity secret for each declared scope, carrying ODD's own User-Agent.
//
// persist_type matters here. A facade bind runs inside the user's statement, which
// already holds a catalog snapshot: a TEMPORARY secret committed by a side connection
// is invisible to it (the first read of a query()-nested facade went out unidentified)
// and re-creating the same name from the user's transaction is a write-write conflict.
// TRANSACTION secrets live in the calling transaction itself, so the statement that
// triggers the bind sees them with no catalog write. The discovery side connection
// has no transaction of its own yet, so it commits a TEMPORARY secret before running
// the source SQL.
static void EnsureSourceHttpIdentity(ClientContext &context, const OpenDataSource &source,
                                     SecretPersistType persist_type) {
	if (source.http_identify_scopes.empty()) {
		return;
	}
	auto &secret_manager = DatabaseInstance::GetDatabase(context).GetSecretManager();
	for (idx_t index = 0; index < source.http_identify_scopes.size(); index++) {
		const auto &scope = source.http_identify_scopes[index];
		if (!IsSafeHttpScope(scope)) {
			throw InvalidInputException("open_data_duck: source '%s' declares invalid http scope '%s'", source.id, scope);
		}
		CreateSecretInput input;
		input.type = Identifier("http");
		input.name = Identifier(HttpIdentitySecretName(source.id, index));
		input.scope = {scope};
		input.on_conflict = OnCreateConflict::REPLACE_ON_CONFLICT;
		input.persist_type = persist_type;
		// Accept-Encoding: identity alongside the User-Agent. httpfs never decompresses
		// bodies, and some CDNs (CloudFront on stac.overturemaps.org) answer a gzip-capable
		// request with a weak ETag (W/"...") but a range read with the strong one; httpfs
		// compares the two as strings and aborts with "ETag ... was initially ... and now".
		input.options["extra_http_headers"] =
		    Value::MAP(LogicalType::VARCHAR, LogicalType::VARCHAR, {Value("User-Agent"), Value("Accept-Encoding")},
		               {Value(OpenDataDuckUserAgent()), Value("identity")});
		try {
			secret_manager.CreateSecret(context, input);
		} catch (std::exception &ex) {
			ErrorData error(ex);
			// "http" stays lowercase here on purpose: the DuckDB sqllogictest runner skips
			// (not fails) any statement whose error message contains "HTTP".
			throw InvalidInputException("open_data_duck: could not create http.identify secret for source '%s': %s",
			                            source.id, error.RawMessage());
		}
	}
}

static constexpr const char *SOURCE_EXTENSION_INSTALL_ERROR = "open_data_duck: could not install DuckDB extension";
static constexpr const char *SOURCE_EXTENSION_LOAD_ERROR = "open_data_duck: could not load DuckDB extension";

//! Issue #1407: the libcurl bundled in DuckDB's `spatial` extension does not find
//! the system certificates on Windows and Debian/Ubuntu, so every `ST_Read` over
//! `/vsicurl/https://` fails with a bare "Could not open GDAL dataset" (macOS is
//! fine). GDAL reads these variables from the process environment on each
//! request, so pointing them at the system store is enough. Only variables the
//! user has NOT set are touched, and only when a source that needs `spatial`
//! is about to be read, so a session that never queries a shapefile-backed
//! table keeps its environment exactly as it started.
//!   Windows: CURL_SSL_BACKEND=schannel selects the OS certificate store.
//!            libcurl reads it at first use, so it has no effect if `spatial`
//!            already made an HTTPS request before ODD ran.
//!   Linux:   CURL_CA_BUNDLE=<first existing system bundle>.
static void ConfigureSpatialTlsEnvironment() {
	static std::mutex env_mutex;
	std::lock_guard<std::mutex> guard(env_mutex);
#ifdef _WIN32
	if (!std::getenv("CURL_SSL_BACKEND")) {
		_putenv_s("CURL_SSL_BACKEND", "schannel");
	}
#elif defined(__linux__)
	for (const char *name : {"CURL_CA_BUNDLE", "SSL_CERT_FILE", "GDAL_CURL_CA_BUNDLE"}) {
		if (std::getenv(name)) {
			return;
		}
	}
	// Same candidates as odd/source_contract_canary.py SYSTEM_CA_BUNDLE_CANDIDATES.
	for (const char *candidate : {"/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
	                              "/etc/ssl/ca-bundle.pem", "/etc/pki/tls/cacert.pem", "/etc/ssl/cert.pem",
	                              "/usr/lib/ssl/cert.pem"}) {
		if (access(candidate, R_OK) == 0) {
			setenv("CURL_CA_BUNDLE", candidate, 0);
			return;
		}
	}
#endif
}

//! True when the source lists `name` under requirements.duckdb_extensions (case-insensitive).
static bool SourceDeclaresExtension(const OpenDataSource &source, const string &name) {
	for (auto &extension : source.extensions) {
		if (StringUtil::CIEquals(extension.name, name)) {
			return true;
		}
	}
	return false;
}

//! Install (on the caller's instance) and load (into `target`) the DuckDB extensions a source
//! declares. `install_connection` belongs to the caller's database: INSTALL writes the extension
//! directory, which the isolated discovery instance may not touch. `target` is the connection the
//! source SQL will run on - the caller's own database for a facade bind, the sandbox for
//! release/discovery SQL - and LOAD only reads the installed `.duckdb_extension` file.
static void EnsureSourceExtensions(Connection &install_connection, Connection &target, const OpenDataSource &source) {
	auto &caller_db = DatabaseInstance::GetDatabase(*install_connection.context);
	auto &target_db = DatabaseInstance::GetDatabase(*target.context);
	for (auto &extension : source.extensions) {
		auto extension_name = ValidateExtensionIdentifier(source.id, "name", extension.name);
		if (extension_name.empty()) {
			continue;
		}
		SourceSqlPolicy::CheckExtension(source.id, extension_name);
		if (StringUtil::Lower(extension_name) == "spatial") {
			ConfigureSpatialTlsEnvironment();
		}
		if (target_db.ExtensionIsLoaded(extension_name)) {
			continue;
		}
		// INSTALL touches the local file system even for an installed extension, which
		// a caller session with disabled_filesystems = 'LocalFileSystem' refuses. An
		// extension the caller already loaded is installed (or statically linked, which
		// the sandbox inherits through linked_extensions), so skip INSTALL for it.
		if (!caller_db.ExtensionIsLoaded(extension_name)) {
			auto repository_name = ValidateExtensionIdentifier(source.id, "repository", extension.repository);
			string install_sql = "INSTALL " + extension_name;
			if (!repository_name.empty()) {
				install_sql += " FROM " + repository_name;
			}
			auto install_result = install_connection.Query(install_sql);
			if (install_result->HasError()) {
				throw InvalidInputException(string(SOURCE_EXTENSION_INSTALL_ERROR) + " '%s' for source '%s': %s",
				                            ExtensionDisplayString(extension), source.id, install_result->GetError());
			}
		}
		auto load_result = target.Query("LOAD " + extension_name);
		if (load_result->HasError()) {
			throw InvalidInputException(string(SOURCE_EXTENSION_LOAD_ERROR) + " '%s' for source '%s': %s",
			                            extension_name, source.id, load_result->GetError());
		}
	}
}

static void EnsureSourceExtensions(ClientContext &context, const OpenDataSource &source) {
	Connection connection(DatabaseInstance::GetDatabase(context));
	EnsureSourceExtensions(connection, connection, source);
	EnsureSourceHttpIdentity(context, source, SecretPersistType::TRANSACTION);
}

#ifdef ODD_TEST_HOOKS
//! Test builds only (-DODD_TEST_HOOKS=ON): skip the statement guard and parsed-tree check so a
//! test can prove the isolated instance alone keeps discovery SQL away from the caller's data.
static constexpr const char *TEST_SKIP_SQL_POLICY_SETTING = "odd_test_skip_sql_policy";

static bool TestSkipsSqlPolicy(ClientContext &caller) {
	Value value;
	return caller.TryGetCurrentSetting(Identifier(TEST_SKIP_SQL_POLICY_SETTING), value) && !value.IsNull() &&
	       value.GetValue<bool>();
}
#else
static bool TestSkipsSqlPolicy(ClientContext &) {
	return false;
}
#endif

//! Run `release.latest.resolve_sql` / `discovery.discover_sql` for `source`. The SQL runs in the
//! isolated in-memory instance (SourceSqlSandbox), never on the caller's database: it cannot see
//! the caller's tables, attached databases, variables, secrets or settings, and cannot read local
//! files. The statement guard and parsed-tree check still run first; the isolation is the floor
//! under them, not a replacement.
static unique_ptr<QueryResult> RunSourceControlledSql(ClientContext &context, const OpenDataSource &source,
                                                     const string &purpose, const string &sql) {
	auto &sandbox = SourceSqlSandbox::Get(context);
	auto connection_ptr = sandbox.Connect();
	auto &connection = *connection_ptr;
	if (!TestSkipsSqlPolicy(context)) {
		// Check against the caller's catalog: that is where a macro the SQL could name would live.
		// The sandbox has no user objects at all, so a check there could not see one.
		if (context.HasActiveTransaction()) {
			ValidateSourceControlledSql(context, source.id, purpose, sql);
		} else {
			context.RunFunctionInTransaction([&]() { ValidateSourceControlledSql(context, source.id, purpose, sql); });
		}
	}
	// Release resolution and discovery SQL is often a constant SELECT that needs
	// none of the source's reader extensions. Only surface an install/load failure
	// when the SQL itself then fails, so offline catalog reads (open_data_release,
	// odd.tables) keep working without httpfs. Reading the table still installs
	// the extensions strictly at bind time.
	string extension_error;
	try {
		Connection install_connection(DatabaseInstance::GetDatabase(context));
		EnsureSourceExtensions(install_connection, connection, source);
	} catch (InvalidInputException &ex) {
		extension_error = ErrorData(ex).RawMessage();
	}
	connection.context->RunFunctionInTransaction(
	    [&]() { EnsureSourceHttpIdentity(*connection.context, source, SecretPersistType::TEMPORARY); });
	if (source.discovery_force_download && SourceDeclaresExtension(source, "httpfs")) {
		// Some GET-only signer endpoints (FBI CDE) answer DuckDB's HTTP HEAD probe with
		// 404. force_download is a LOCAL httpfs setting and the one setting the sandbox's
		// locked configuration still admits, so applying it on this connection leaves the
		// caller's session untouched. The guard above still rejects SET inside the
		// source-controlled SQL itself. A source that does not load httpfs cannot read
		// over HTTP here at all, so the setting has nothing to apply to and is skipped
		// (the local fixtures that prove the facade half of this contract take that path).
		auto setting_result = connection.Query("SET force_download = true");
		if (setting_result->HasError() && extension_error.empty()) {
			throw InvalidInputException("open_data_duck: could not enable force_download for %s of '%s': %s", purpose,
			                            source.id, setting_result->GetError());
		}
		// With httpfs not installable the setting does not exist yet. Like the install
		// failure itself, that is only reported if the source SQL then fails: a constant
		// resolve_sql (`SELECT 'daily' AS release`) still resolves offline.
	}
	auto result = connection.Query(sql);
	if (result->HasError() && !extension_error.empty()) {
		throw InvalidInputException(extension_error);
	}
	return result;
}

static void JsonDiscovery(const JSONValue &source_value, OpenDataSource &source) {
	auto discovery_value = source_value.GetMember("discovery");
	if (!discovery_value.IsValid() || !discovery_value.IsObject()) {
		return;
	}
	auto ns = Stripped(JsonString(discovery_value, "namespace"));
	auto discover_sql = Stripped(JsonString(discovery_value, "discover_sql"));
	if (ns.empty() || discover_sql.empty()) {
		return;
	}
	source.tables_namespace = std::move(ns);
	source.tables_discover_sql = std::move(discover_sql);
	source.discovery_cache_ttl_seconds = JsonNonNegativeInteger(discovery_value, "cache_ttl_seconds", 0);
	source.discovery_force_download = JsonBoolean(discovery_value, "force_download");
}

static void JsonStaticTables(const JSONValue &source_value, OpenDataSource &source) {
	auto tables_value = source_value.GetMember("tables");
	if (!tables_value.IsValid() || !tables_value.IsArray() || source.tables_namespace.empty()) {
		return;
	}
	auto namespace_prefix = StringUtil::Lower(source.tables_namespace) + ".";
	tables_value.IterateArray([&](JSONValue table_value) {
		if (!table_value.IsObject()) {
			return;
		}
		auto ref = Stripped(JsonString(table_value, "ref"));
		if (ref.empty()) {
			return;
		}
		auto lower_ref = StringUtil::Lower(ref);
		if (!StringUtil::StartsWith(lower_ref, namespace_prefix)) {
			return;
		}
		OpenDataStaticTable table;
		table.ref = ref;
		table.name = ref.substr(source.tables_namespace.size() + 1);
		auto api_value = table_value.GetMember("api");
		if (api_value.IsValid() && api_value.IsObject()) {
			table.api_json = api_value.ToString();
			auto pushed_filter = table_value.GetMember("pushed_filter");
			if (pushed_filter.IsValid() && pushed_filter.IsObject()) {
				table.api_example = Stripped(JsonString(pushed_filter, "narrow"));
			}
		}
		if (!table.name.empty()) {
			source.static_tables.push_back(std::move(table));
		}
	});
}

static void JsonFirstValidationPair(const JSONValue &source_value, OpenDataSource &source) {
	auto tables_value = source_value.GetMember("tables");
	if (!tables_value.IsValid() || !tables_value.IsArray()) {
		return;
	}
	bool found = false;
	tables_value.IterateArray([&](JSONValue table_value) {
		if (found || !table_value.IsObject()) {
			return;
		}
		auto validations_value = table_value.GetMember("validations");
		if (!validations_value.IsValid() || !validations_value.IsArray()) {
			return;
		}
		validations_value.IterateArray([&](JSONValue validation_value) {
			if (found || !validation_value.IsObject()) {
				return;
			}
			auto direct_sql = Stripped(JsonString(validation_value, "direct_sql"));
			auto odd_sql = Stripped(JsonString(validation_value, "odd_sql"));
			if (direct_sql.empty() || odd_sql.empty()) {
				return;
			}
			auto validation_id = Stripped(JsonString(validation_value, "id"));
			if (validation_id.empty()) {
				validation_id = source.id;
			}
			auto release = Stripped(JsonString(validation_value, "release"));
			auto source_release = Stripped(JsonString(validation_value, "source_release"));
			vector<string> metadata_lines;
			if (!release.empty()) {
				metadata_lines.push_back("-- release: " + release);
			}
			if (!source_release.empty()) {
				metadata_lines.push_back("-- source_release: " + source_release);
			} else if (JsonBoolean(validation_value, "source_release_floats")) {
				metadata_lines.push_back("-- source_release: intentionally floating");
			}
			auto metadata = metadata_lines.empty() ? string() : StringUtil::Join(metadata_lines, "\n") + "\n";
			source.example_query = odd_sql;
			source.validation_query = "-- direct DuckDB control for " + validation_id + "\n" + metadata + direct_sql +
			                          "\n\n-- ODD facade example for " + validation_id + "\n" + metadata + odd_sql;
			found = true;
		});
	});
}

static void JsonAuth(const JSONValue &source_value, OpenDataSource &source) {
	auto auth_value = source_value.GetMember("auth");
	if (!auth_value.IsValid() || !auth_value.IsObject()) {
		return;
	}
	source.auth_type = Stripped(JsonString(auth_value, "type"));
	source.auth_placeholder = Stripped(JsonString(auth_value, "placeholder"));
	source.auth_variable = Stripped(JsonString(auth_value, "duckdb_setting"));
	source.auth_env_var = Stripped(JsonString(auth_value, "env_var"));
	source.auth_query_parameter = Stripped(JsonString(auth_value, "query_parameter"));
	source.auth_url = Stripped(JsonString(auth_value, "url"));
	source.auth_required = JsonBoolean(auth_value, "required");
}

static void JsonHttp(const JSONValue &source_value, OpenDataSource &source) {
	auto http_value = source_value.GetMember("http");
	if (!http_value.IsValid() || !http_value.IsObject()) {
		return;
	}
	if (!JsonBoolean(http_value, "identify")) {
		throw InvalidInputException("open_data_duck: source '%s' http.identify must be true", source.id);
	}
	for (auto &scope : JsonStringArray(http_value, "scopes")) {
		auto stripped = Stripped(scope);
		if (!IsSafeHttpScope(stripped)) {
			throw InvalidInputException("open_data_duck: source '%s' declares invalid http scope '%s'", source.id, scope);
		}
		source.http_identify_scopes.push_back(stripped);
	}
	if (source.http_identify_scopes.empty()) {
		throw InvalidInputException("open_data_duck: source '%s' http.scopes must list at least one https://<host>/ scope",
		                            source.id);
	}
}

//! Lowercase runs of ASCII letters and digits. Shared rule with odd/search_terms.py.
static vector<string> SearchTerms(const string &text) {
	vector<string> terms;
	string current;
	for (unsigned char c : text) {
		if (std::isalnum(c)) {
			current.push_back(static_cast<char>(std::tolower(c)));
		} else if (!current.empty()) {
			terms.push_back(current);
			current.clear();
		}
	}
	if (!current.empty()) {
		terms.push_back(current);
	}
	return terms;
}

static string BuildSearchText(const OpenDataSource &source) {
	vector<string> parts {source.id,   source.name,       source.status,      source.source_type,
	                      source.authority, source.license_url, source.attribution};
	for (auto &category : source.categories) {
		parts.push_back(category);
	}
	for (auto &text : source.table_text) {
		parts.push_back(text);
	}
	for (auto &extension : source.extensions) {
		parts.push_back(ExtensionDisplayString(extension));
	}
	parts.push_back(source.auth_type);
	parts.push_back(source.auth_variable);
	parts.push_back(source.auth_env_var);
	parts.push_back(source.auth_query_parameter);
	parts.push_back(source.auth_url);
	for (auto &scope : source.http_identify_scopes) {
		parts.push_back(scope);
	}
	parts.push_back(source.tables_namespace);
	for (auto &table : source.static_tables) {
		parts.push_back(table.ref);
	}
	parts.push_back(source.tables_namespace.empty() ? "metadata-only" : "queryable");
	parts.push_back(source.example_query);
	parts.push_back(source.validation_query);
	return StringUtil::Lower(StringUtil::Join(parts, " "));
}

static unordered_set<string> BuildSearchTokens(const OpenDataSource &source) {
	auto terms = SearchTerms(BuildSearchText(source));
	return unordered_set<string>(terms.begin(), terms.end());
}

//! Whole-word match: the term equals a token, or the token is the term plus a trailing "s".
static bool SearchTokensMatch(const unordered_set<string> &tokens, const vector<string> &terms) {
	for (auto &term : terms) {
		if (tokens.count(term) == 0 && tokens.count(term + "s") == 0) {
			return false;
		}
	}
	return true;
}

static vector<OpenDataSource> ParseEmbeddedRegistry() {
	auto json = string(open_data_duck::REGISTRY_JSON);
	auto document = JSONDocument::Parse(json.c_str(), json.size());
	auto root = document->GetRoot();
	auto sources_value = root.GetMember("sources");
	if (!sources_value.IsValid() || !sources_value.IsArray()) {
		throw InternalException("open_data_duck: embedded registry JSON has no 'sources' array");
	}

	vector<OpenDataSource> sources;
	sources_value.IterateArray([&](JSONValue item) {
		OpenDataSource source;
		source.id = JsonString(item, "id");
		source.name = JsonString(item, "name");
		source.source_type = JsonString(item, "source_type");
		source.status = JsonString(item, "status");
		source.authority = JsonString(item, "authority");
		source.license_url = JsonString(item, "license_url");
		source.attribution = JsonString(item, "attribution");
		source.categories = JsonStringArray(item, "categories");
		auto geography_value = item.GetMember("geography");
		if (geography_value.IsValid() && geography_value.IsArray()) {
			geography_value.IterateArray([&](JSONValue place) {
				source.geography.push_back({JsonString(place, "level"), JsonString(place, "code"),
				                            JsonString(place, "name"), JsonString(place, "wikidata")});
			});
		}
		auto tables_value = item.GetMember("tables");
		if (tables_value.IsValid()) {
			CollectJsonText(tables_value, source.table_text);
		}

		auto requirements_value = item.GetMember("requirements");
		if (requirements_value.IsValid() && requirements_value.IsObject()) {
			source.extensions = JsonDuckDBExtensions(requirements_value);
		}
		JsonDiscovery(item, source);
		JsonStaticTables(item, source);
		JsonFirstValidationPair(item, source);
		JsonAuth(item, source);
		JsonHttp(item, source);
		auto release_value = item.GetMember("release");
		if (release_value.IsValid() && release_value.IsObject()) {
			auto latest_value = release_value.GetMember("latest");
			if (latest_value.IsValid() && latest_value.IsObject()) {
				source.latest_resolve_sql = Stripped(JsonString(latest_value, "resolve_sql"));
			}
			auto pinned_value = release_value.GetMember("pinned");
			if (pinned_value.IsValid() && pinned_value.IsObject()) {
				source.pinned_variable = Stripped(JsonString(pinned_value, "duckdb_setting"));
			}
		}
		source.search_tokens = BuildSearchTokens(source);
		sources.push_back(std::move(source));
	});

	if (sources.size() != static_cast<size_t>(open_data_duck::REGISTRY_SOURCE_COUNT)) {
		throw InternalException("open_data_duck: embedded registry declares %d sources but JSON has %llu",
		                        open_data_duck::REGISTRY_SOURCE_COUNT, (unsigned long long)sources.size());
	}
	return sources;
}

static const vector<OpenDataSource> &GetEmbeddedRegistry() {
	static const vector<OpenDataSource> registry = ParseEmbeddedRegistry();
	return registry;
}

static const OpenDataSource *FindSource(const string &source_id) {
	for (auto &source : GetEmbeddedRegistry()) {
		if (source.id == source_id) {
			return &source;
		}
	}
	return nullptr;
}

static const OpenDataSource &FindSourceOrThrow(const string &source_id) {
	auto source = FindSource(source_id);
	if (source) {
		return *source;
	}
	throw InvalidInputException("open_data_duck: unknown source id '%s'. Use open_data_sources() or "
	                            "open_data_search('<terms>') to list known ids.",
	                            source_id);
}

//! Mirrors odd.registry.render_source_sql(): first table validation odd_sql, or direct+ODD validation pair.
static string RenderSourceSql(const OpenDataSource &source, bool validation) {
	auto query = Stripped(validation ? source.validation_query : source.example_query);
	if (query.empty()) {
		throw InvalidInputException("open_data_duck: source '%s' has no table validation %s", source.id,
		                            validation ? "direct_sql/odd_sql pair" : "odd_sql");
	}
	return query + "\n";
}

//===--------------------------------------------------------------------===//
// SQL table-reference helpers
//===--------------------------------------------------------------------===//

static vector<string> DotParts(const string &value) {
	vector<string> parts;
	for (auto &part : StringUtil::Split(value, '.')) {
		parts.push_back(part);
	}
	return parts;
}

static vector<string> QualifiedNameParts(const QualifiedName &name) {
	vector<string> parts;
	for (auto &component : name.Path()) {
		if (!component.empty()) {
			parts.push_back(component.GetIdentifierName());
		}
	}
	return parts;
}

static bool IsUnquotedIdentifier(const string &value) {
	if (value.empty()) {
		return false;
	}
	const auto first = value[0];
	if (!((first >= 'a' && first <= 'z') || (first >= 'A' && first <= 'Z') || first == '_')) {
		return false;
	}
	for (auto c : value) {
		if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_')) {
			return false;
		}
	}
	return true;
}

static string QuoteIdentifierIfNeeded(const string &value) {
	if (IsUnquotedIdentifier(value)) {
		return value;
	}
	return "\"" + StringUtil::Replace(value, "\"", "\"\"") + "\"";
}

static string TableReferenceForRelease(const string &tables_namespace, const string &release, const string &table_name) {
	auto namespace_parts = DotParts(tables_namespace);
	if (namespace_parts.size() != 3 || release.empty()) {
		return tables_namespace + "." + table_name;
	}
	return namespace_parts[0] + "." + namespace_parts[1] + "." + QuoteIdentifierIfNeeded(release) + "." + table_name;
}

//===--------------------------------------------------------------------===//
// Latest release resolution
//===--------------------------------------------------------------------===//

//! Release id a `latest` table reads from. Precedence: the pinned user variable
//! (SET VARIABLE overture_release = '...'), then a process-wide cache, then
//! release.latest.resolve_sql run once on its own connection and cached.
static string ResolveRelease(ClientContext &context, const OpenDataSource &source) {
	if (!source.pinned_variable.empty()) {
		Value pinned;
		if (ClientConfig::GetConfig(context).GetUserVariable(source.pinned_variable, pinned) && !pinned.IsNull()) {
			return pinned.ToString();
		}
	}
	if (source.latest_resolve_sql.empty()) {
		throw InvalidInputException("open_data_duck: source '%s' has no release.latest.resolve_sql", source.id);
	}

	static std::mutex cache_lock;
	static std::unordered_map<string, string> cache;
	{
		std::lock_guard<std::mutex> guard(cache_lock);
		auto entry = cache.find(source.id);
		if (entry != cache.end()) {
			return entry->second;
		}
	}

	auto result = RunSourceControlledSql(context, source, "release resolution", source.latest_resolve_sql);
	string release;
	if (!result->HasError()) {
		for (auto &row : *result) {
			if (!row.IsNull(0)) {
				release = row.GetValue<string>(0);
			}
			break;
		}
	}
	if (release.empty()) {
		throw InvalidInputException("open_data_duck: could not resolve the latest release for '%s' (%s). Pin one "
		                            "with SET VARIABLE %s = '<release>'.",
		                            source.id, result->HasError() ? result->GetError() : "query returned no release",
		                            source.pinned_variable);
	}

	std::lock_guard<std::mutex> guard(cache_lock);
	cache.emplace(source.id, release);
	return release;
}

//===--------------------------------------------------------------------===//
// Table discovery
//===--------------------------------------------------------------------===//

struct OpenDataTable {
	string name;
	string reader;
	string path;
	string layer;
	//! Optional JSON object of safe named arguments passed to CSV-backed readers.
	string reader_options;
	//! Optional JSON object of safe DuckDB session settings ODD applies before binding the reader.
	string table_options;
};

struct DiscoveredTables {
	string release;
	vector<OpenDataTable> tables;
};

static bool UsableSourceAuthValue(const OpenDataSource &source, const string &value) {
	auto stripped = Stripped(value);
	return !stripped.empty() && stripped != source.auth_placeholder && stripped != "<secret>";
}

static string SourceAuthErrorMessage(const OpenDataSource &source) {
	string message = "open_data_duck: source '" + source.id + "'";
	if (!source.name.empty()) {
		message += " (" + source.name + ")";
	}
	message += " requires an API key before querying its ODD facade tables.";
	if (!source.auth_variable.empty()) {
		message += " Run SET " + source.auth_variable + " = '<secret>';";
	}
	if (!source.auth_env_var.empty()) {
		message += " Or set environment variable " + source.auth_env_var + ".";
	}
	if (!source.auth_url.empty()) {
		message += " Get a key at " + source.auth_url + ".";
	}
	if (!source.auth_query_parameter.empty()) {
		message += " ODD sends it as query parameter '" + source.auth_query_parameter + "'.";
	}
	return message;
}

static string TryResolveSourceAuthValue(ClientContext &context, const OpenDataSource &source) {
	if (source.auth_placeholder.empty()) {
		return string();
	}
	Value auth_value;
	if (!source.auth_variable.empty() && context.TryGetCurrentSetting(Identifier(source.auth_variable), auth_value) && !auth_value.IsNull()) {
		auto value = auth_value.ToString();
		if (UsableSourceAuthValue(source, value)) {
			return value;
		}
	}
	if (!source.auth_variable.empty() && ClientConfig::GetConfig(context).GetUserVariable(source.auth_variable, auth_value) &&
	    !auth_value.IsNull()) {
		auto value = auth_value.ToString();
		if (UsableSourceAuthValue(source, value)) {
			return value;
		}
	}
	if (!source.auth_env_var.empty()) {
		const auto env_value = std::getenv(source.auth_env_var.c_str());
		if (env_value && UsableSourceAuthValue(source, string(env_value))) {
			return string(env_value);
		}
	}
	return string();
}

static bool SourceAuthAvailable(ClientContext &context, const OpenDataSource &source) {
	return source.auth_placeholder.empty() || !TryResolveSourceAuthValue(context, source).empty();
}

static string SourceAuthStatus(ClientContext &context, const OpenDataSource &source) {
	if (!source.auth_required) {
		return "available";
	}
	if (SourceAuthAvailable(context, source)) {
		return "available";
	}
	return "missing_key";
}

static string ResolveSourceAuthValue(ClientContext &context, const OpenDataSource &source) {
	auto auth_value = TryResolveSourceAuthValue(context, source);
	if (!auth_value.empty() || source.auth_placeholder.empty()) {
		return auth_value;
	}
	if (source.auth_required) {
		throw InvalidInputException(SourceAuthErrorMessage(source));
	}
	return string();
}

static string ResolveAuthenticatedPath(ClientContext &context, const OpenDataSource &source, const string &path) {
	if (source.auth_placeholder.empty() || !StringUtil::Contains(path, source.auth_placeholder)) {
		return path;
	}
	auto auth_value = ResolveSourceAuthValue(context, source);
	if (auth_value.empty()) {
		return path;
	}
	return StringUtil::Replace(path, source.auth_placeholder, auth_value);
}

//! With enable_external_access off, spatial refuses every GDAL /vsi path, even one under
//! allowed_directories. zipfs opens the same archive member and does honor that list. Only
//! then: without a read cache zipfs is several times slower on large shapefiles.
static string PathWithoutGdalPrefix(ClientContext &context, const string &path) {
	static const string GDAL_REMOTE_ZIP = "/vsizip/vsicurl/https://";
	Value external_access;
	if (!StringUtil::StartsWith(path, GDAL_REMOTE_ZIP) ||
	    !context.TryGetCurrentSetting(Identifier("enable_external_access"), external_access) ||
	    external_access.IsNull() || BooleanValue::Get(external_access.DefaultCastAs(LogicalType::BOOLEAN))) {
		return path;
	}
	return "zip://https://" + path.substr(GDAL_REMOTE_ZIP.size());
}

static string ResolveAuthenticatedSql(ClientContext &context, const OpenDataSource &source, const string &sql) {
	if (source.auth_placeholder.empty() || !StringUtil::Contains(sql, source.auth_placeholder)) {
		return sql;
	}
	auto auth_value = ResolveSourceAuthValue(context, source);
	if (auth_value.empty()) {
		return sql;
	}
	// Auth placeholders in source-controlled SQL normally live inside quoted URL
	// literals. Escape single quotes before reparsing so the secret remains data,
	// not SQL syntax.
	return StringUtil::Replace(sql, source.auth_placeholder, StringUtil::Replace(auth_value, "'", "''"));
}

//! Rows of discovery.discover_sql for the source's current release. Runs once per
//! process and source@release on its own connection, then serves from cache. Pinning a
//! different release (SET VARIABLE ...) gets its own cache entry.
//!
//! Discovery rows are positional for compatibility:
//!   name, reader, path[, layer[, reader_options_json[, table_options_json]]]
//! `layer` is only applied to ST_Read. `reader_options_json` is a source-controlled
//! JSON object of whitelisted named arguments for CSV readers. `table_options_json`
//! is a source-controlled JSON object of whitelisted session settings ODD applies
//! before binding the reader, for example `s3_region` for public S3 facade tables.
static DiscoveredTables DiscoverTables(ClientContext &context, const OpenDataSource &source, const string &release_override = string()) {
	if (source.tables_discover_sql.empty()) {
		throw InvalidInputException("open_data_duck: source '%s' has no discovery.discover_sql", source.id);
	}
	DiscoveredTables result;
	auto sql = source.tables_discover_sql;
	if (StringUtil::Contains(sql, "{release}")) {
		result.release = release_override.empty() ? ResolveRelease(context, source) : release_override;
		sql = StringUtil::Replace(sql, "{release}", result.release);
	} else if (!release_override.empty()) {
		result.release = release_override;
	}
	const auto cache_key = source.id + "@" + result.release;

	struct CachedDiscovery {
		DiscoveredTables tables;
		std::chrono::steady_clock::time_point discovered_at;
	};
	static std::mutex cache_lock;
	static std::unordered_map<string, CachedDiscovery> cache;
	{
		std::lock_guard<std::mutex> guard(cache_lock);
		auto entry = cache.find(cache_key);
		if (entry != cache.end()) {
			// discovery.cache_ttl_seconds bounds how long discovered paths are reused.
			// Sources behind an expiring pre-signed URL set it below the signer's
			// lifetime so a long session re-signs instead of reading a dead URL.
			const bool expired =
			    source.discovery_cache_ttl_seconds > 0 &&
			    std::chrono::steady_clock::now() - entry->second.discovered_at >=
			        std::chrono::seconds(source.discovery_cache_ttl_seconds);
			if (!expired) {
				return entry->second.tables;
			}
			cache.erase(entry);
		}
	}

	string discovery_auth_value;
	if (!source.auth_placeholder.empty() && StringUtil::Contains(sql, source.auth_placeholder)) {
		discovery_auth_value = ResolveSourceAuthValue(context, source);
		if (!discovery_auth_value.empty()) {
			// Auth placeholders in source-controlled discovery SQL normally live inside
			// quoted URL literals. Escape single quotes before execution, but keep cached
			// discovered paths placeholder-based so odd.tables never exposes secrets and
			// later facade binding still uses the current session's credentials.
			sql = StringUtil::Replace(sql, source.auth_placeholder,
			                          StringUtil::Replace(discovery_auth_value, "'", "''"));
		}
	}
	auto query_result = RunSourceControlledSql(context, source, "table discovery", sql);
	if (query_result->HasError()) {
		throw InvalidInputException("open_data_duck: could not discover tables for '%s': %s", source.id,
		                            query_result->GetError());
	}
	if (query_result->ColumnCount() < 3) {
		throw InvalidInputException("open_data_duck: discovery.discover_sql for '%s' must return at least (name, reader, path)",
		                            source.id);
	}
	for (auto &row : *query_result) {
		if (row.IsNull(0) || row.IsNull(2)) {
			continue;
		}
		OpenDataTable table;
		table.name = row.GetValue<string>(0);
		table.reader = row.IsNull(1) ? string() : row.GetValue<string>(1);
		table.path = row.GetValue<string>(2);
		if (!discovery_auth_value.empty()) {
			table.path = StringUtil::Replace(table.path, discovery_auth_value, source.auth_placeholder);
		}
		if (query_result->ColumnCount() >= 4) {
			table.layer = row.IsNull(3) ? string() : row.GetValue<string>(3);
		}
		if (query_result->ColumnCount() >= 5) {
			table.reader_options = row.IsNull(4) ? string() : row.GetValue<string>(4);
		}
		if (query_result->ColumnCount() >= 6) {
			table.table_options = row.IsNull(5) ? string() : row.GetValue<string>(5);
		}
		if (table.name.empty() || table.path.empty()) {
			continue;
		}
		if (table.reader.empty()) {
			table.reader = "read_parquet";
		}
		// Table SQL is checked when it is bound; a plain path must be remote before it is cached or listed.
		if (StringUtil::Lower(table.reader) != "sql") {
			SourceSqlPolicy::CheckTable(source.id, table.name, table.reader, table.path);
		}
		result.tables.push_back(std::move(table));
	}

	std::lock_guard<std::mutex> guard(cache_lock);
	cache[cache_key] = CachedDiscovery {result, std::chrono::steady_clock::now()};
	return result;
}

static DiscoveredTables StaticCatalogTables(const OpenDataSource &source) {
	DiscoveredTables result;
	for (auto &static_table : source.static_tables) {
		OpenDataTable table;
		table.name = static_table.name;
		result.tables.push_back(std::move(table));
	}
	return result;
}

//===--------------------------------------------------------------------===//
// Scalar functions
//===--------------------------------------------------------------------===//

static void OpenDataDuckPingFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<string_t>(result);
	data[0] = StringVector::AddString(result, "open_data_duck: pong");
}

static void OpenDataDuckVersionFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<string_t>(result);
	data[0] = StringVector::AddString(result, OpenDataDuckVersionString());
}

//! open_data_duck_user_agent(): the exact User-Agent ODD sends to http.identify hosts
//! and API wrappers, so users and tests can see what the extension says about itself.
static void OpenDataDuckUserAgentFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<string_t>(result);
	data[0] = StringVector::AddString(result, OpenDataDuckUserAgent());
}

// Embedded registry contract (issue #31). The JSON is generated at development
// time from registry/sources.yml and compiled into the extension, so the runtime
// never needs Python, PyYAML, or repo-relative files.
static void OpenDataDuckRegistryJsonFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<string_t>(result);
	data[0] = StringVector::AddString(result, open_data_duck::REGISTRY_JSON);
}

static void OpenDataDuckRegistrySourceCountFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<int32_t>(result);
	data[0] = open_data_duck::REGISTRY_SOURCE_COUNT;
}

template <bool VALIDATION>
static void OpenDataSqlFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	UnaryExecutor::Execute<string_t, string_t>(args.data[0], result, args.size(), [&](string_t source_id) {
		const string id = source_id.GetString();
		return StringVector::AddString(result, RenderSourceSql(FindSourceOrThrow(id), VALIDATION));
	});
}

// ExpressionState exposes the client context under different names across DuckDB
// versions (GetContext() in v2.0.0, GetClientContext() on main), so capture it at bind time.
struct OpenDataReleaseBindData : public FunctionData {
	explicit OpenDataReleaseBindData(ClientContext &context) : context(context.shared_from_this()) {
	}

	weak_ptr<ClientContext> context;

	unique_ptr<FunctionData> Copy() const override {
		auto result = make_uniq<OpenDataReleaseBindData>(*context.lock());
		return std::move(result);
	}
	bool Equals(const FunctionData &other) const override {
		return true;
	}
};

static unique_ptr<FunctionData> OpenDataReleaseBind(BindScalarFunctionInput &input) {
	return make_uniq<OpenDataReleaseBindData>(input.GetClientContext());
}

static void OpenDataReleaseFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto &bind_data = state.expr.Cast<BoundFunctionExpression>().BindInfo()->Cast<OpenDataReleaseBindData>();
	auto context = bind_data.context.lock();
	if (!context) {
		throw InternalException("open_data_duck: open_data_release() lost its client context");
	}
	UnaryExecutor::Execute<string_t, string_t>(args.data[0], result, args.size(), [&](string_t source_id) {
		const string id = source_id.GetString();
		return StringVector::AddString(result, ResolveRelease(*context, FindSourceOrThrow(id)));
	});
}

//===--------------------------------------------------------------------===//
// Table functions: open_data_sources() and open_data_search(query)
//===--------------------------------------------------------------------===//

struct OpenDataSourcesBindData : public TableFunctionData {
	//! Indexes into the embedded registry that this scan should emit.
	vector<idx_t> selected;
};

struct OpenDataSourcesGlobalState : public GlobalTableFunctionState {
	idx_t offset = 0;

	idx_t MaxThreads() const override {
		return 1;
	}
};

static LogicalType PlaceType() {
	child_list_t<LogicalType> fields;
	for (auto field : {"level", "code", "name", "wikidata"}) {
		fields.emplace_back(field, LogicalType::VARCHAR);
	}
	return LogicalType::STRUCT(std::move(fields));
}

static void DefineSourceColumns(vector<LogicalType> &return_types, vector<Identifier> &names) {
	const char *varchar_columns[] = {"id",       "name",        "source_type", "status",
	                                 "authority", "license_url", "attribution"};
	for (auto column : varchar_columns) {
		names.emplace_back(column);
		return_types.emplace_back(LogicalType::VARCHAR);
	}
	names.emplace_back("duckdb_extensions");
	return_types.emplace_back(LogicalType::LIST(LogicalType::VARCHAR));
	names.emplace_back("namespace");
	return_types.emplace_back(LogicalType::VARCHAR);
	names.emplace_back("queryable");
	return_types.emplace_back(LogicalType::BOOLEAN);
	names.emplace_back("categories");
	return_types.emplace_back(LogicalType::LIST(LogicalType::VARCHAR));
	names.emplace_back("geography");
	return_types.emplace_back(LogicalType::LIST(PlaceType()));
}

static unique_ptr<FunctionData> OpenDataSourcesBind(ClientContext &context, TableFunctionBindInput &input,
                                                    vector<LogicalType> &return_types, vector<Identifier> &names) {
	DefineSourceColumns(return_types, names);
	auto result = make_uniq<OpenDataSourcesBindData>();
	auto &registry = GetEmbeddedRegistry();
	for (idx_t i = 0; i < registry.size(); i++) {
		result->selected.push_back(i);
	}
	return result;
}

static unique_ptr<FunctionData> OpenDataSearchBind(ClientContext &context, TableFunctionBindInput &input,
                                                   vector<LogicalType> &return_types, vector<Identifier> &names) {
	DefineSourceColumns(return_types, names);
	if (input.inputs.empty() || input.inputs[0].IsNull()) {
		throw BinderException("open_data_search(query) requires a non-NULL search string");
	}

	// Same matching rule as `odd search` (odd/search_terms.py): the query is split into
	// lowercase alphanumeric terms and every term must equal a whole token of the source's
	// search text, or that token minus a trailing "s". The CLI's --type/--status filters
	// map to plain SQL: WHERE source_type = ... AND status = ...
	auto terms = SearchTerms(StringValue::Get(input.inputs[0]));

	auto result = make_uniq<OpenDataSourcesBindData>();
	auto &registry = GetEmbeddedRegistry();
	for (idx_t i = 0; i < registry.size(); i++) {
		auto &source = registry[i];
		if (SearchTokensMatch(source.search_tokens, terms)) {
			result->selected.push_back(i);
		}
	}
	return result;
}

static unique_ptr<GlobalTableFunctionState> OpenDataSourcesInit(ClientContext &context,
                                                                TableFunctionInitInput &input) {
	return make_uniq<OpenDataSourcesGlobalState>();
}

static Value StringListValue(const vector<string> &items) {
	vector<Value> values;
	values.reserve(items.size());
	for (auto &item : items) {
		values.emplace_back(item);
	}
	return Value::LIST(LogicalType::VARCHAR, std::move(values));
}

static Value PlaceListValue(const vector<SourcePlace> &places) {
	auto text = [](const string &value) {
		return value.empty() ? Value(LogicalType::VARCHAR) : Value(value);
	};
	vector<Value> values;
	values.reserve(places.size());
	for (auto &place : places) {
		child_list_t<Value> fields;
		fields.emplace_back("level", text(place.level));
		fields.emplace_back("code", text(place.code));
		fields.emplace_back("name", text(place.name));
		fields.emplace_back("wikidata", text(place.wikidata));
		values.push_back(Value::STRUCT(std::move(fields)));
	}
	return Value::LIST(PlaceType(), std::move(values));
}

static void OpenDataSourcesScan(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<OpenDataSourcesBindData>();
	auto &state = data_p.global_state->Cast<OpenDataSourcesGlobalState>();
	auto &registry = GetEmbeddedRegistry();

	// Same append-style fill as DuckDB's own duckdb_extensions() table function.
	idx_t count = 0;
	while (state.offset < bind_data.selected.size() && count < STANDARD_VECTOR_SIZE) {
		auto &source = registry[bind_data.selected[state.offset++]];
		idx_t col = 0;
		output.data[col++].Append(Value(source.id));
		output.data[col++].Append(Value(source.name));
		output.data[col++].Append(Value(source.source_type));
		output.data[col++].Append(Value(source.status));
		output.data[col++].Append(Value(source.authority));
		output.data[col++].Append(Value(source.license_url));
		output.data[col++].Append(Value(source.attribution));
		output.data[col++].Append(StringListValue(ExtensionDisplayStrings(source.extensions)));
		output.data[col++].Append(Value(source.tables_namespace));
		output.data[col++].Append(Value::BOOLEAN(!source.tables_namespace.empty()));
		output.data[col++].Append(StringListValue(source.categories));
		output.data[col++].Append(PlaceListValue(source.geography));
		count++;
	}
}

//===--------------------------------------------------------------------===//
// open_data_auth()
//===--------------------------------------------------------------------===//

struct OpenDataAuthBindData : public TableFunctionData {
	vector<idx_t> selected;
};

struct OpenDataAuthGlobalState : public GlobalTableFunctionState {
	idx_t offset = 0;

	idx_t MaxThreads() const override {
		return 1;
	}
};

static unique_ptr<FunctionData> OpenDataAuthBind(ClientContext &context, TableFunctionBindInput &input,
                                                vector<LogicalType> &return_types, vector<Identifier> &names) {
	const char *varchar_columns[] = {"source_id", "auth_type", "setting_name", "env_var", "placeholder",
	                                 "query_parameter", "url"};
	for (auto column : varchar_columns) {
		names.emplace_back(column);
		return_types.emplace_back(LogicalType::VARCHAR);
	}
	names.emplace_back("required");
	return_types.emplace_back(LogicalType::BOOLEAN);
	auto result = make_uniq<OpenDataAuthBindData>();
	auto &registry = GetEmbeddedRegistry();
	for (idx_t i = 0; i < registry.size(); i++) {
		if (!registry[i].auth_type.empty()) {
			result->selected.push_back(i);
		}
	}
	return result;
}

static unique_ptr<GlobalTableFunctionState> OpenDataAuthInit(ClientContext &context, TableFunctionInitInput &input) {
	return make_uniq<OpenDataAuthGlobalState>();
}

static void OpenDataAuthScan(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<OpenDataAuthBindData>();
	auto &state = data_p.global_state->Cast<OpenDataAuthGlobalState>();
	auto &registry = GetEmbeddedRegistry();

	idx_t count = 0;
	while (state.offset < bind_data.selected.size() && count < STANDARD_VECTOR_SIZE) {
		auto &source = registry[bind_data.selected[state.offset++]];
		idx_t col = 0;
		output.data[col++].Append(Value(source.id));
		output.data[col++].Append(Value(source.auth_type));
		output.data[col++].Append(Value(source.auth_variable));
		output.data[col++].Append(Value(source.auth_env_var));
		output.data[col++].Append(Value(source.auth_placeholder));
		output.data[col++].Append(Value(source.auth_query_parameter));
		output.data[col++].Append(Value(source.auth_url));
		output.data[col++].Append(Value::BOOLEAN(source.auth_required));
		count++;
	}
}

//===--------------------------------------------------------------------===//
// open_data_tables() and the replacement scan
//===--------------------------------------------------------------------===//


struct OpenDataTablesBindData : public TableFunctionData {
};

struct OpenDataTablesGlobalState : public GlobalTableFunctionState {
	idx_t source_index = 0;
	idx_t table_index = 0;
	DiscoveredTables discovered;
	string current_source_id;
	string current_namespace;
	string current_release;
	bool current_auth_required = false;
	string current_auth_status;
	string current_discovery_status;
	string current_discovery_error;

	idx_t MaxThreads() const override {
		return 1;
	}
};

static constexpr const char *STRICT_DISCOVERY_SETTING = "odd_strict_discovery";

//! SET odd_strict_discovery = true restores fail-fast catalog discovery for CI and canaries.
static bool StrictDiscoveryEnabled(ClientContext &context) {
	Value strict;
	if (!context.TryGetCurrentSetting(Identifier(STRICT_DISCOVERY_SETTING), strict) || strict.IsNull()) {
		return false;
	}
	return BooleanValue::Get(strict.DefaultCastAs(LogicalType::BOOLEAN));
}

//! Errors that must never be downgraded to a per-source discovery_status row.
static bool IsUnrecoverableDiscoveryError(const ErrorData &error) {
	switch (error.Type()) {
	case ExceptionType::FATAL:
	case ExceptionType::INTERNAL:
	case ExceptionType::INTERRUPT:
	case ExceptionType::OUT_OF_MEMORY:
		return true;
	default:
		return false;
	}
}

//! Successful discovery is cached per process in DiscoverTables; failures were not, so
//! every odd.tables scan re-ran every unreachable source's network lookup. One slow
//! upstream (a 429 that backs off for a minute, an HTTP timeout) then multiplied by the
//! number of scans in a session. A failed source is remembered for a short while and
//! served from here as discovery_status = 'unreachable' without going back out.
static constexpr int64_t FAILED_DISCOVERY_CACHE_SECONDS = 300;

struct FailedDiscovery {
	string error;
	string release_pin;
	string auth_value;
	std::chrono::steady_clock::time_point failed_at;
};

static std::mutex &FailedDiscoveryLock() {
	static std::mutex lock;
	return lock;
}

static std::unordered_map<string, FailedDiscovery> &FailedDiscoveryCache() {
	static std::unordered_map<string, FailedDiscovery> cache;
	return cache;
}

//! The session inputs that could turn a failed discovery into a working one: pinning the
//! release (the documented remedy) or configuring a key. A change in either bypasses the
//! remembered failure.
static string PinnedReleaseForFailureKey(ClientContext &context, const OpenDataSource &source) {
	if (source.pinned_variable.empty()) {
		return string();
	}
	Value pinned;
	if (ClientConfig::GetConfig(context).GetUserVariable(source.pinned_variable, pinned) && !pinned.IsNull()) {
		return pinned.ToString();
	}
	return string();
}

static bool TryGetRememberedDiscoveryFailure(ClientContext &context, const OpenDataSource &source, string &error) {
	std::lock_guard<std::mutex> guard(FailedDiscoveryLock());
	auto &cache = FailedDiscoveryCache();
	auto entry = cache.find(source.id);
	if (entry == cache.end()) {
		return false;
	}
	auto age = std::chrono::steady_clock::now() - entry->second.failed_at;
	if (age >= std::chrono::seconds(FAILED_DISCOVERY_CACHE_SECONDS)) {
		cache.erase(entry);
		return false;
	}
	if (entry->second.release_pin != PinnedReleaseForFailureKey(context, source) ||
	    entry->second.auth_value != TryResolveSourceAuthValue(context, source)) {
		cache.erase(entry);
		return false;
	}
	error = entry->second.error;
	return true;
}

static void RememberDiscoveryFailure(ClientContext &context, const OpenDataSource &source, const string &error) {
	FailedDiscovery failure;
	failure.error = error;
	failure.release_pin = PinnedReleaseForFailureKey(context, source);
	failure.auth_value = TryResolveSourceAuthValue(context, source);
	failure.failed_at = std::chrono::steady_clock::now();
	std::lock_guard<std::mutex> guard(FailedDiscoveryLock());
	FailedDiscoveryCache()[source.id] = std::move(failure);
}

// Discovery happens during scan, not bind, so browsing odd.tables does not let one
// unrelated key-gated source hold the whole catalog hostage. Required API-key sources
// without usable credentials still list their registry-declared table refs with
// auth_required/auth_status metadata, while direct facade queries raise the setup error.
// Likewise a source whose release.latest.resolve_sql or discover_sql fails (upstream
// 403, offline, missing reader extension) lists its registry-declared tables with
// discovery_status = 'unreachable' and the error text, unless odd_strict_discovery is set.
static unique_ptr<FunctionData> OpenDataTablesBind(ClientContext &context, TableFunctionBindInput &input,
                                                   vector<LogicalType> &return_types, vector<Identifier> &names) {
	const char *varchar_columns[] = {"source_id", "table_reference", "reader", "path", "release", "source_release", "resolved_table_reference"};
	for (auto column : varchar_columns) {
		names.emplace_back(column);
		return_types.emplace_back(LogicalType::VARCHAR);
	}
	names.emplace_back("auth_required");
	return_types.emplace_back(LogicalType::BOOLEAN);
	names.emplace_back("auth_status");
	return_types.emplace_back(LogicalType::VARCHAR);
	names.emplace_back("discovery_status");
	return_types.emplace_back(LogicalType::VARCHAR);
	names.emplace_back("discovery_error");
	return_types.emplace_back(LogicalType::VARCHAR);
	return make_uniq<OpenDataTablesBindData>();
}

static unique_ptr<GlobalTableFunctionState> OpenDataTablesInit(ClientContext &context, TableFunctionInitInput &input) {
	return make_uniq<OpenDataTablesGlobalState>();
}

static void OpenDataTablesScan(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &state = data_p.global_state->Cast<OpenDataTablesGlobalState>();
	auto &registry = GetEmbeddedRegistry();

	idx_t count = 0;
	while (count < STANDARD_VECTOR_SIZE) {
		if (state.table_index < state.discovered.tables.size()) {
			auto &table = state.discovered.tables[state.table_index++];
			idx_t col = 0;
			output.data[col++].Append(Value(state.current_source_id));
			auto table_reference = state.current_namespace + "." + table.name;
			output.data[col++].Append(Value(table_reference));
			output.data[col++].Append(Value(table.reader));
			output.data[col++].Append(Value(table.path));
			output.data[col++].Append(Value(state.current_release));
			output.data[col++].Append(Value(state.current_release));
			output.data[col++].Append(Value(TableReferenceForRelease(state.current_namespace, state.current_release, table.name)));
			output.data[col++].Append(Value::BOOLEAN(state.current_auth_required));
			output.data[col++].Append(Value(state.current_auth_status));
			output.data[col++].Append(Value(state.current_discovery_status));
			output.data[col++].Append(state.current_discovery_error.empty() ? Value(LogicalType::VARCHAR)
			                                                                : Value(state.current_discovery_error));
			count++;
			break;
		}

		if (state.source_index >= registry.size()) {
			break;
		}

		auto &source = registry[state.source_index++];
		state.discovered = DiscoveredTables();
		state.table_index = 0;
		state.current_source_id.clear();
		state.current_namespace.clear();
		state.current_release.clear();
		state.current_auth_required = false;
		state.current_auth_status.clear();
		state.current_discovery_status.clear();
		state.current_discovery_error.clear();
		if (source.tables_namespace.empty()) {
			continue;
		}
		state.current_source_id = source.id;
		state.current_namespace = source.tables_namespace;
		state.current_auth_required = source.auth_required;
		state.current_auth_status = SourceAuthStatus(context, source);
		if (source.auth_required && source.auth_type == "api_key" && state.current_auth_status == "missing_key") {
			state.discovered = StaticCatalogTables(source);
			state.current_discovery_status = "auth_required";
			continue;
		}
		string remembered_error;
		if (!StrictDiscoveryEnabled(context) && TryGetRememberedDiscoveryFailure(context, source, remembered_error)) {
			state.discovered = StaticCatalogTables(source);
			state.current_discovery_status = "unreachable";
			state.current_discovery_error = remembered_error;
			continue;
		}
		try {
			state.discovered = DiscoverTables(context, source);
			state.current_discovery_status = "discovered";
		} catch (std::exception &ex) {
			// One source whose release lookup or discovery fails (upstream 403, offline,
			// no httpfs build for this DuckDB) must not abort the whole catalog scan.
			// List its registry-declared tables instead; querying one still raises the
			// real error at bind time. SET odd_strict_discovery = true keeps fail-fast.
			ErrorData error(ex);
			if (IsUnrecoverableDiscoveryError(error) || StrictDiscoveryEnabled(context)) {
				throw;
			}
			state.discovered = StaticCatalogTables(source);
			state.current_discovery_status = "unreachable";
			state.current_discovery_error = error.RawMessage();
			RememberDiscoveryFailure(context, source, state.current_discovery_error);
		}
		state.current_release = state.discovered.release;
	}
}

//===--------------------------------------------------------------------===//
// GET-only bounded API wrappers
//===--------------------------------------------------------------------===//

struct NasaPowerDailyPointRow {
	string parameter;
	string observation_date;
	double value;
	double latitude = 0;
	double longitude = 0;
};

struct NasaPowerDailyPointBindData : public TableFunctionData {
	vector<NasaPowerDailyPointRow> rows;
};

struct NasaPowerDailyPointGlobalState : public GlobalTableFunctionState {
	idx_t offset = 0;

	idx_t MaxThreads() const override {
		return 1;
	}
};

static void ValidateNasaPowerDailyPointUrl(const string &url) {
	const string prefix = "https://power.larc.nasa.gov/api/temporal/daily/point?";
	if (!StringUtil::StartsWith(StringUtil::Lower(url), prefix)) {
		throw InvalidInputException(
		    "open_data_duck: open_data_nasa_power_daily_point_get() only accepts bounded NASA POWER daily point HTTPS URLs");
	}
	if (!StringUtil::Contains(url, "format=JSON") && !StringUtil::Contains(url, "format=json")) {
		throw InvalidInputException(
		    "open_data_duck: NASA POWER daily point wrapper requires format=JSON so the response shape is stable");
	}
}

//! One HTTP request through DuckDB's core transport, shared by the bounded API
//! wrappers. `label` names the wrapper in errors ("NASA POWER", "PxWeb"). An
//! empty `post_body` sends GET; otherwise POST with `content_type`.
//!
//! DuckDB core ships a GET-only client; httpfs supplies the one that can POST.
//! For POST, try the autoloader first so `autoload_known_extensions` users never
//! see the raw "POST request not implemented", then fail with setup guidance.
static string HttpRequestBody(ClientContext &context, const string &label, const string &url,
                              const string &post_body = string(), const string &content_type = string()) {
	const bool is_post = !post_body.empty();
	if (is_post && !DatabaseInstance::GetDatabase(context).ExtensionIsLoaded("httpfs")) {
		ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
		if (!DatabaseInstance::GetDatabase(context).ExtensionIsLoaded("httpfs")) {
			throw InvalidInputException("open_data_duck: %s requests need the httpfs extension to send POST. Run "
			                            "INSTALL httpfs; LOAD httpfs; and retry.",
			                            label);
		}
	}
	auto &transport_manager = DBConfig::GetConfig(context).GetHTTPTransportManager();
	auto session = transport_manager.CreateSession(context, url);
	HTTPHeaders headers;
	headers.Insert("Accept", "application/json");
	headers.Insert("User-Agent", OpenDataDuckUserAgent());
	if (is_post && !content_type.empty()) {
		headers.Insert("Content-Type", content_type);
	}
	unique_ptr<HTTPResponse> response;
	string buffered_body;
	if (is_post) {
		PostRequestInfo request(url, headers, session.Parameters(), const_data_ptr_cast(post_body.data()),
		                        post_body.size());
		try {
			response = session.Request(request);
		} catch (NotImplementedException &) {
			throw InvalidInputException("open_data_duck: %s requests need the httpfs extension to send POST. Run "
			                            "INSTALL httpfs; LOAD httpfs; and retry.",
			                            label);
		}
		// httpfs clients stream into buffer_out and copy it to body; keep whichever arrived.
		buffered_body = std::move(request.buffer_out);
	} else {
		GetRequestInfo request(url, headers, session.Parameters(), nullptr, nullptr);
		response = session.Request(request);
	}
	if (!response || !response->Success()) {
		const auto error = response ? response->GetError() : string("no response");
		throw IOException("open_data_duck: %s request failed for %s URL '%s': %s", is_post ? "POST" : "GET", label, url,
		                  error);
	}
	return buffered_body.empty() ? response->body : buffered_body;
}

static double RequiredJsonNumber(const JSONValue &value, const string &label) {
	if (!value.IsValid() || !value.IsNumber()) {
		throw InvalidInputException("open_data_duck: NASA POWER response missing numeric %s", label);
	}
	return value.GetNumber();
}

static vector<NasaPowerDailyPointRow> ParseNasaPowerDailyPointResponse(const string &body) {
	auto document = JSONDocument::Parse(body.c_str(), body.size());
	auto root = document->GetRoot();
	auto coordinates = root.GetMember("geometry").GetMember("coordinates");
	if (!coordinates.IsArray()) {
		throw InvalidInputException("open_data_duck: NASA POWER response missing geometry.coordinates array");
	}
	double longitude = 0;
	double latitude = 0;
	idx_t coordinate_index = 0;
	coordinates.IterateArray([&](JSONValue item) {
		if (coordinate_index == 0) {
			longitude = RequiredJsonNumber(item, "longitude");
		} else if (coordinate_index == 1) {
			latitude = RequiredJsonNumber(item, "latitude");
		}
		coordinate_index++;
	});
	if (coordinate_index < 2) {
		throw InvalidInputException("open_data_duck: NASA POWER response coordinates must include longitude and latitude");
	}

	auto parameters = root.GetMember("properties").GetMember("parameter");
	if (!parameters.IsObject()) {
		throw InvalidInputException("open_data_duck: NASA POWER response missing properties.parameter object");
	}
	vector<NasaPowerDailyPointRow> rows;
	parameters.IterateObject([&](const string &parameter, JSONValue observations) {
		if (!observations.IsObject()) {
			throw InvalidInputException("open_data_duck: NASA POWER parameter '%s' observations must be a JSON object",
			                            parameter);
		}
		observations.IterateObject([&](const string &date, JSONValue value) {
			if (!value.IsNumber()) {
				return;
			}
			NasaPowerDailyPointRow row;
			row.parameter = parameter;
			row.observation_date = date;
			row.value = value.GetNumber();
			row.latitude = latitude;
			row.longitude = longitude;
			rows.push_back(std::move(row));
		});
	});
	std::sort(rows.begin(), rows.end(), [](const NasaPowerDailyPointRow &left, const NasaPowerDailyPointRow &right) {
		if (left.parameter == right.parameter) {
			return left.observation_date < right.observation_date;
		}
		return left.parameter < right.parameter;
	});
	return rows;
}

static unique_ptr<FunctionData> NasaPowerDailyPointBind(ClientContext &context, TableFunctionBindInput &input,
                                                        vector<LogicalType> &return_types, vector<Identifier> &names) {
	if (input.inputs.empty() || input.inputs[0].IsNull()) {
		throw BinderException("open_data_nasa_power_daily_point_get(url) requires a non-NULL URL");
	}
	auto url = StringValue::Get(input.inputs[0]);
	ValidateNasaPowerDailyPointUrl(url);

	const char *varchar_columns[] = {"parameter", "observation_date"};
	for (auto column : varchar_columns) {
		names.emplace_back(column);
		return_types.emplace_back(LogicalType::VARCHAR);
	}
	names.emplace_back("value");
	return_types.emplace_back(LogicalType::DOUBLE);
	names.emplace_back("latitude");
	return_types.emplace_back(LogicalType::DOUBLE);
	names.emplace_back("longitude");
	return_types.emplace_back(LogicalType::DOUBLE);

	auto result = make_uniq<NasaPowerDailyPointBindData>();
	result->rows = ParseNasaPowerDailyPointResponse(HttpRequestBody(context, "NASA POWER", url));
	return std::move(result);
}

static unique_ptr<GlobalTableFunctionState> NasaPowerDailyPointInit(ClientContext &context,
                                                                    TableFunctionInitInput &input) {
	return make_uniq<NasaPowerDailyPointGlobalState>();
}

static void NasaPowerDailyPointScan(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<NasaPowerDailyPointBindData>();
	auto &state = data_p.global_state->Cast<NasaPowerDailyPointGlobalState>();

	idx_t count = 0;
	while (state.offset < bind_data.rows.size() && count < STANDARD_VECTOR_SIZE) {
		auto &row = bind_data.rows[state.offset++];
		idx_t col = 0;
		output.data[col++].Append(Value(row.parameter));
		output.data[col++].Append(Value(row.observation_date));
		output.data[col++].Append(Value::DOUBLE(row.value));
		output.data[col++].Append(Value::DOUBLE(row.latitude));
		output.data[col++].Append(Value::DOUBLE(row.longitude));
		count++;
	}
}

//===--------------------------------------------------------------------===//
// PxWeb API v1 POST wrapper
//===--------------------------------------------------------------------===//
// PxWeb API v1 tables only return data for a POSTed JSON query; a GET returns
// table metadata. DuckDB readers cannot POST, so this bounded wrapper sends the
// query through DuckDB core's HTTP transport (httpfs implements it) and returns
// long rows: one VARCHAR column per dimension, one DOUBLE column per measure.

struct PxWebV1PostBindData : public TableFunctionData {
	idx_t dimension_count = 0;
	idx_t measure_count = 0;
	vector<vector<string>> keys;
	vector<vector<Value>> values;
};

struct PxWebV1PostGlobalState : public GlobalTableFunctionState {
	idx_t offset = 0;

	idx_t MaxThreads() const override {
		return 1;
	}
};

//! Accept any https PxWeb API v1 table URL. The table id is not required to
//! carry a `.px` suffix: PSA OpenSTAT uses `0022L4DXVD4.px`, Statistics
//! Estonia's `stat` database uses `RV021.PX`, and its `statsql` database
//! exposes bare ids (`statsql/VKK12`) and answers 400 to the `.px` form.
static void ValidatePxWebV1PostUrl(const string &url) {
	auto lower = StringUtil::Lower(Stripped(url));
	if (!StringUtil::StartsWith(lower, "https://")) {
		throw InvalidInputException("open_data_duck: open_data_pxweb_v1_post() only accepts https:// table URLs");
	}
	if (!StringUtil::Contains(lower, "/api/v1/")) {
		throw InvalidInputException(
		    "open_data_duck: open_data_pxweb_v1_post() table URL must contain /api/v1/ (PxWeb API v1)");
	}
}

//! Validate the PxWeb v1 query body and force `response.format = json` so the
//! response shape is stable. Any caller-provided `response` object is replaced.
static string PxWebV1PostQueryBody(const string &query_json) {
	JSONParseError error;
	auto document = JSONDocument::TryParse(query_json.c_str(), query_json.size(), error);
	if (!document) {
		throw InvalidInputException("open_data_duck: open_data_pxweb_v1_post() query_json is not valid JSON: %s",
		                            error.message);
	}
	auto root = document->GetRoot();
	if (!root.IsObject()) {
		throw InvalidInputException("open_data_duck: open_data_pxweb_v1_post() query_json must be a JSON object");
	}
	auto query = root.GetMember("query");
	if (!query.IsValid() || !query.IsArray()) {
		throw InvalidInputException(
		    "open_data_duck: open_data_pxweb_v1_post() query_json must contain a \"query\" array");
	}
	JSONWriter writer;
	auto out = writer.CreateObject();
	root.IterateObject([&](const string &key, JSONValue value) {
		if (key == "response") {
			return;
		}
		out.Add(key, writer.CreateCopy(value));
	});
	auto response = writer.CreateObject();
	response.AddString("format", "json");
	out.Add("response", response);
	writer.SetRoot(out);
	return writer.ToString();
}

static Value PxWebMeasureValue(const string &raw) {
	auto text = Stripped(raw);
	if (text.empty() || text == ".." || text == "." || text == "-" || text == "...") {
		return Value(LogicalType::DOUBLE);
	}
	char *end = nullptr;
	errno = 0;
	double parsed = std::strtod(text.c_str(), &end);
	if (errno != 0 || end == text.c_str() || *end != '\0' || !std::isfinite(parsed)) {
		return Value(LogicalType::DOUBLE);
	}
	return Value::DOUBLE(parsed);
}

static void ParsePxWebV1Response(string body, PxWebV1PostBindData &result, vector<LogicalType> &return_types,
                                 vector<Identifier> &names) {
	if (body.size() >= 3 && static_cast<unsigned char>(body[0]) == 0xEF &&
	    static_cast<unsigned char>(body[1]) == 0xBB && static_cast<unsigned char>(body[2]) == 0xBF) {
		body.erase(0, 3);
	}
	JSONParseError error;
	auto document = JSONDocument::TryParse(body.c_str(), body.size(), error);
	if (!document) {
		throw InvalidInputException("open_data_duck: PxWeb v1 response is not valid JSON: %s", error.message);
	}
	auto root = document->GetRoot();
	auto columns = root.GetMember("columns");
	auto data = root.GetMember("data");
	if (!root.IsObject() || !columns.IsValid() || !columns.IsArray() || !data.IsValid() || !data.IsArray()) {
		throw InvalidInputException("open_data_duck: PxWeb v1 response must contain \"columns\" and \"data\" arrays");
	}
	vector<string> dimension_names;
	vector<string> measure_names;
	columns.IterateArray([&](JSONValue column) {
		if (!column.IsObject()) {
			throw InvalidInputException("open_data_duck: PxWeb v1 response columns must be JSON objects");
		}
		auto name = JsonString(column, "code");
		if (name.empty()) {
			name = JsonString(column, "text");
		}
		auto type = StringUtil::Lower(JsonString(column, "type"));
		if (type == "c") {
			measure_names.push_back(name);
		} else if (type == "d" || type == "t") {
			dimension_names.push_back(name);
		} else {
			throw InvalidInputException("open_data_duck: PxWeb v1 response column '%s' has unsupported type '%s'", name,
			                            type);
		}
	});
	if (dimension_names.empty() && measure_names.empty()) {
		throw InvalidInputException("open_data_duck: PxWeb v1 response has no columns");
	}
	case_insensitive_map_t<idx_t> seen;
	auto add_column = [&](const string &raw_name, const LogicalType &type) {
		auto base = raw_name.empty() ? string("column") : raw_name;
		auto candidate = base;
		idx_t suffix = 1;
		while (seen.find(candidate) != seen.end()) {
			suffix++;
			candidate = base + "_" + std::to_string(suffix);
		}
		seen[candidate] = names.size();
		names.emplace_back(candidate);
		return_types.emplace_back(type);
	};
	for (auto &name : dimension_names) {
		add_column(name, LogicalType::VARCHAR);
	}
	for (auto &name : measure_names) {
		add_column(name, LogicalType::DOUBLE);
	}
	result.dimension_count = dimension_names.size();
	result.measure_count = measure_names.size();

	data.IterateArray([&](JSONValue row) {
		if (!row.IsObject()) {
			throw InvalidInputException("open_data_duck: PxWeb v1 response data rows must be JSON objects");
		}
		vector<string> key;
		auto key_value = row.GetMember("key");
		if (key_value.IsValid() && key_value.IsArray()) {
			key_value.IterateArray(
			    [&](JSONValue item) { key.push_back(item.IsString() ? item.GetString() : item.ToString()); });
		}
		if (key.size() != result.dimension_count) {
			throw InvalidInputException("open_data_duck: PxWeb v1 response row has %s keys but %s dimension columns",
			                            std::to_string(key.size()), std::to_string(result.dimension_count));
		}
		vector<Value> measures;
		auto values_value = row.GetMember("values");
		if (values_value.IsValid() && values_value.IsArray()) {
			values_value.IterateArray([&](JSONValue item) {
				if (item.IsNumber()) {
					measures.push_back(Value::DOUBLE(item.GetNumber()));
				} else if (item.IsString()) {
					measures.push_back(PxWebMeasureValue(item.GetString()));
				} else {
					measures.push_back(Value(LogicalType::DOUBLE));
				}
			});
		}
		if (measures.size() != result.measure_count) {
			throw InvalidInputException("open_data_duck: PxWeb v1 response row has %s values but %s measure columns",
			                            std::to_string(measures.size()), std::to_string(result.measure_count));
		}
		result.keys.push_back(std::move(key));
		result.values.push_back(std::move(measures));
	});
}

static unique_ptr<FunctionData> PxWebV1PostBind(ClientContext &context, TableFunctionBindInput &input,
                                                vector<LogicalType> &return_types, vector<Identifier> &names) {
	if (input.inputs.size() < 2 || input.inputs[0].IsNull() || input.inputs[1].IsNull()) {
		throw BinderException("open_data_duck: open_data_pxweb_v1_post(table_url, query_json) requires non-NULL "
		                      "arguments");
	}
	auto url = Stripped(StringValue::Get(input.inputs[0]));
	ValidatePxWebV1PostUrl(url);
	auto body = PxWebV1PostQueryBody(StringValue::Get(input.inputs[1]));

	auto result = make_uniq<PxWebV1PostBindData>();
	ParsePxWebV1Response(HttpRequestBody(context, "PxWeb", url, body, "application/json"), *result, return_types,
	                     names);
	return std::move(result);
}

static unique_ptr<GlobalTableFunctionState> PxWebV1PostInit(ClientContext &context, TableFunctionInitInput &input) {
	return make_uniq<PxWebV1PostGlobalState>();
}

static void PxWebV1PostScan(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<PxWebV1PostBindData>();
	auto &state = data_p.global_state->Cast<PxWebV1PostGlobalState>();

	idx_t count = 0;
	while (state.offset < bind_data.keys.size() && count < STANDARD_VECTOR_SIZE) {
		auto row = state.offset++;
		idx_t col = 0;
		for (auto &key : bind_data.keys[row]) {
			output.data[col++].Append(Value(key));
		}
		for (auto &value : bind_data.values[row]) {
			output.data[col++].Append(value);
		}
		count++;
	}
}

//! Scan-local column position a filter column reference points at, if it is one of ours.
static optional_idx PushdownFilterColumn(const LogicalGet &get, const Expression &expr) {
	if (expr.GetExpressionClass() != ExpressionClass::BOUND_COLUMN_REF) {
		return optional_idx();
	}
	auto &colref = expr.Cast<BoundColumnRefExpression>();
	auto &binding = colref.Binding();
	if (colref.Depth() != 0 || binding.table_index != get.table_index || !binding.column_index.IsValid()) {
		return optional_idx();
	}
	auto &column_ids = get.GetColumnIds();
	auto index = binding.column_index.GetIndex();
	if (index >= column_ids.size() || column_ids[index].IsVirtualColumn()) {
		return optional_idx();
	}
	return optional_idx(column_ids[index].GetPrimaryIndex());
}

static bool PushdownFoldConstant(ClientContext &context, const Expression &expr, Value &result) {
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_CONSTANT) {
		result = expr.Cast<BoundConstantExpression>().GetValue();
		return !result.IsNull();
	}
	if (!expr.IsFoldable() || expr.HasParameter()) {
		return false;
	}
	return ExpressionExecutor::TryEvaluateScalar(context, expr, result) && !result.IsNull();
}

//===--------------------------------------------------------------------===//
// Paged ArcGIS layer reader (issue #1393)
//===--------------------------------------------------------------------===//
// ArcGIS answers one query with at most maxRecordCount features, so a single
// read_json() call silently returns a slice of the layer. This scan reads the
// layer metadata at bind time and pages through the features at scan time, in
// object-id order. It is the reader behind the `odd.*` ArcGIS facades, not a
// documented user function. Attributes only: geometry is never requested.
//
// The read is complete or it fails: pages must continue the object-id order, and
// the total is checked against the server's returnCountOnly count.
//
// Simple WHERE filters go to the server (issue #1418). They stay in the plan, so
// DuckDB applies them again: the server may return too many rows, never too few.
// That is why `<>`, LIKE and text ranges are not sent: servers may ignore letter
// case or order text differently.

static constexpr idx_t ARCGIS_MAX_PAGE_SIZE = 10000;
static constexpr idx_t ARCGIS_MAX_READ_AHEAD = 8;
//! Hosted layers answer 404 to URLs with a query string of about 2,000 characters.
//! Limits for the URL-encoded filter, and for the filter and outFields together.
static constexpr idx_t ARCGIS_MAX_WHERE_LENGTH = 1000;
static constexpr idx_t ARCGIS_MAX_WHERE_AND_FIELDS_LENGTH = 1800;

struct ArcgisLayerBindData : public TableFunctionData {
	string layer_url;
	string object_id_field;
	idx_t page_size = 0;
	vector<string> fields;
	vector<LogicalType> types;
	//! Range of constants that may be compared with an integer field; 0 = never send filters on this field.
	vector<int64_t> integer_limits;
	//! Whether filters on this text field may be sent.
	vector<bool> text_filters;
	//! Conditions for the server, joined with AND.
	vector<string> filters;
};

struct ArcgisPage {
	unique_ptr<JSONDocument> document;
	//! The `attributes` object of each feature; borrowed from `document`.
	vector<JSONValue> rows;
	bool exceeded_transfer_limit = false;
};

struct ArcgisPendingPage {
	idx_t requested;
	std::future<ArcgisPage> page;
};

struct ArcgisLayerGlobalState : public GlobalTableFunctionState {
	~ArcgisLayerGlobalState() override {
		// Destroying the futures joins the requests in flight; do not let them retry.
		cancelled = true;
	}

	idx_t MaxThreads() const override {
		return 1;
	}

	vector<column_t> column_ids;
	//! URL-encoded filter, shared by the page requests and the count.
	string where;
	string query_url;

	ArcgisPage page;
	idx_t page_offset = 0;

	bool started = false;
	bool finished = false;
	idx_t page_size = 0;
	idx_t read_ahead = 2;
	//! Features received so far, which is also the offset of the next page to emit.
	idx_t received = 0;
	//! Offset of the next page to request.
	idx_t next_offset = 0;
	//! The server's own feature count, asked for once a read goes past the first page.
	optional_idx expected;
	bool has_last_object_id = false;
	int64_t last_object_id = 0;

	std::atomic<bool> cancelled {false};
	//! Declared last: destroyed (and joined) before anything the requests use.
	std::deque<ArcgisPendingPage> pending;
};

static string ArcgisLayerUrl(const string &raw_url) {
	auto url = Stripped(raw_url);
	while (!url.empty() && url.back() == '/') {
		url.pop_back();
	}
	// Plain http only for a loopback server, which is how the paging tests run.
	const bool allowed_scheme =
	    StringUtil::StartsWith(url, "https://") || StringUtil::StartsWith(url, "http://127.0.0.1:");
	const auto slash = url.rfind('/');
	const auto layer_id = slash == string::npos ? string() : url.substr(slash + 1);
	const auto service = slash == string::npos ? string() : url.substr(0, slash);
	const bool numeric_layer =
	    !layer_id.empty() && std::all_of(layer_id.begin(), layer_id.end(), [](char c) { return c >= '0' && c <= '9'; });
	if (!allowed_scheme || !numeric_layer ||
	    !(StringUtil::EndsWith(service, "/FeatureServer") || StringUtil::EndsWith(service, "/MapServer"))) {
		throw InvalidInputException("open_data_duck: ArcGIS layer URL must look like "
		                            "https://<host>/.../FeatureServer/<layer id> or .../MapServer/<layer id>, got '%s'",
		                            raw_url);
	}
	return url;
}

//! GET one ArcGIS JSON document. ArcGIS reports many failures as HTTP 200 with an
//! `error` object, so those are judged here: overload is retried within the same
//! budget as HTTP 429/503, anything else raises.
static unique_ptr<JSONDocument> ArcgisGetJson(ClientContext &context, const string &url,
                                              const std::atomic<bool> *cancelled = nullptr) {
	auto &transport_manager = DBConfig::GetConfig(context).GetHTTPTransportManager();
	auto session = transport_manager.CreateSession(context, url);
	HTTPHeaders headers;
	headers.Insert("Accept", "application/json");
	headers.Insert("User-Agent", OpenDataDuckUserAgent());

	unique_ptr<JSONDocument> document;
	string error;
	HTTPRetryBudget budget(session.Parameters(), HTTPRetryOutcomeOwner::COORDINATOR);
	budget.Run([&]() {
		document.reset();
		GetRequestInfo request(url, headers, session.Parameters(), nullptr, nullptr);
		request.try_request = true;
		request.retry_budget = budget;
		auto response = session.Request(request);
		if (!response->Success()) {
			// The transport already retried what is worth retrying.
			error = response->GetError();
			return HTTPRetryDecision::Failure();
		}
		const bool may_retry = !cancelled || !*cancelled;
		JSONParseError parse_error;
		document = JSONDocument::TryParse(response->body.c_str(), response->body.size(), parse_error,
		                                  JSONReadFlags::ALLOW_INF_AND_NAN);
		if (!document || !document->GetRoot().IsObject()) {
			document.reset();
			error = "response is not a JSON object";
			if (parse_error.HasError()) {
				error += ": " + parse_error.message;
			}
			return may_retry ? HTTPRetryDecision::Retry() : HTTPRetryDecision::Failure();
		}
		auto error_value = document->GetRoot().GetMember("error");
		if (!error_value.IsValid() || error_value.IsNull()) {
			return HTTPRetryDecision::Success();
		}
		error = "server returned an error: " + error_value.ToString();
		auto code_value = error_value.GetMember("code");
		const auto code = code_value.IsValid() && code_value.IsNumber() ? int64_t(code_value.GetNumber()) : 0;
		document.reset();
		if (may_retry && (code == 429 || code == 503)) {
			return HTTPRetryDecision::Throttled(
			    response->HasHeader("Retry-After") ? response->GetHeaderValue("Retry-After") : string());
		}
		if (may_retry && (code == 500 || code == 502 || code == 504)) {
			return HTTPRetryDecision::Retry();
		}
		return HTTPRetryDecision::Failure();
	});
	if (!document) {
		throw IOException("open_data_duck: ArcGIS request failed for URL '%s': %s", url, error);
	}
	return document;
}

//! DuckDB type for an ArcGIS attribute field; INVALID for fields this reader skips.
static LogicalType ArcgisFieldType(const string &esri_type) {
	if (esri_type == "esriFieldTypeOID" || esri_type == "esriFieldTypeInteger" ||
	    esri_type == "esriFieldTypeSmallInteger" || esri_type == "esriFieldTypeBigInteger") {
		return LogicalType::BIGINT;
	}
	if (esri_type == "esriFieldTypeDouble" || esri_type == "esriFieldTypeSingle") {
		return LogicalType::DOUBLE;
	}
	if (esri_type == "esriFieldTypeDate") {
		return LogicalType::TIMESTAMP;
	}
	if (esri_type == "esriFieldTypeGeometry" || esri_type == "esriFieldTypeRaster" ||
	    esri_type == "esriFieldTypeBlob") {
		return LogicalType::INVALID;
	}
	return LogicalType::VARCHAR;
}

static bool ArcgisIsPlainIdentifier(const string &name) {
	for (auto c : name) {
		if (!StringUtil::CharacterIsAlphaNumeric(c) && c != '_') {
			return false;
		}
	}
	return !name.empty() && !StringUtil::CharacterIsDigit(name[0]);
}

static unique_ptr<FunctionData> ArcgisLayerBind(ClientContext &context, TableFunctionBindInput &input,
                                                vector<LogicalType> &return_types, vector<Identifier> &names) {
	if (input.inputs.empty() || input.inputs[0].IsNull()) {
		throw BinderException("open_data_duck: open_data_arcgis_layer(layer_url) requires a non-NULL URL");
	}
	auto result = make_uniq<ArcgisLayerBindData>();
	result->layer_url = ArcgisLayerUrl(StringValue::Get(input.inputs[0]));

	auto document = ArcgisGetJson(context, result->layer_url + "?f=json");
	auto root = document->GetRoot();
	auto capabilities = root.GetMember("advancedQueryCapabilities");
	if (!capabilities.IsValid() || !JsonBoolean(capabilities, "supportsPagination") ||
	    !JsonBoolean(capabilities, "supportsOrderBy")) {
		throw InvalidInputException("open_data_duck: ArcGIS layer '%s' does not support ordered paging",
		                            result->layer_url);
	}
	const auto max_record_count = JsonNonNegativeInteger(root, "maxRecordCount", 0);
	if (max_record_count <= 0) {
		throw InvalidInputException("open_data_duck: ArcGIS layer '%s' declares no maxRecordCount", result->layer_url);
	}
	result->page_size = MinValue<idx_t>(idx_t(max_record_count), ARCGIS_MAX_PAGE_SIZE);

	// MapServer layers may omit objectIdField and only mark the field by type.
	result->object_id_field = JsonString(root, "objectIdField");
	const bool standard_sql = JsonBoolean(root, "useStandardizedQueries");
	auto fields = root.GetMember("fields");
	if (fields.IsValid() && fields.IsArray()) {
		fields.IterateArray([&](JSONValue field) {
			const auto name = JsonString(field, "name");
			const auto esri_type = JsonString(field, "type");
			const auto type = ArcgisFieldType(esri_type);
			if (name.empty() || type.id() == LogicalTypeId::INVALID) {
				return;
			}
			if (result->object_id_field.empty() && esri_type == "esriFieldTypeOID") {
				result->object_id_field = name;
			}
			result->fields.push_back(name);
			result->types.push_back(type);
			const bool can_filter = standard_sql && ArcgisIsPlainIdentifier(name);
			int64_t integer_limit = 0;
			if (can_filter && (esri_type == "esriFieldTypeOID" || esri_type == "esriFieldTypeInteger")) {
				integer_limit = NumericLimits<int32_t>::Maximum();
			} else if (can_filter && esri_type == "esriFieldTypeSmallInteger") {
				integer_limit = NumericLimits<int16_t>::Maximum();
			}
			result->integer_limits.push_back(integer_limit);
			result->text_filters.push_back(can_filter && esri_type == "esriFieldTypeString");
			names.emplace_back(name);
			return_types.push_back(type);
		});
	}
	if (result->object_id_field.empty() || result->fields.empty()) {
		throw InvalidInputException("open_data_duck: ArcGIS layer '%s' has no object-id field to page by",
		                            result->layer_url);
	}
	return std::move(result);
}

//! SQL literal for comparing `column` with `constant` on the server; false when it is not safe to send.
static bool ArcgisFilterLiteral(const ArcgisLayerBindData &bind_data, idx_t column, const Value &constant,
                                string &literal) {
	if (constant.IsNull() || constant.type().id() != bind_data.types[column].id()) {
		return false;
	}
	const auto limit = bind_data.integer_limits[column];
	if (limit > 0) {
		const auto value = constant.GetValue<int64_t>();
		if (value > limit || value < -limit) {
			return false;
		}
		literal = to_string(value);
		return true;
	}
	if (!bind_data.text_filters[column]) {
		return false;
	}
	// Servers may convert other characters to a legacy code page, and may store blank text as NULL.
	const auto &text = StringValue::Get(constant);
	bool blank = true;
	for (auto c : text) {
		if (c < ' ' || c > '~') {
			return false;
		}
		blank = blank && c == ' ';
	}
	if (blank) {
		return false;
	}
	literal = "'" + StringUtil::Replace(text, "'", "''") + "'";
	return true;
}

//! Send `column <comparison> constant` when the server cannot drop a row that DuckDB would keep.
static void ArcgisAddComparison(ArcgisLayerBindData &bind_data, idx_t column, ExpressionType comparison,
                                const Value &constant) {
	string literal;
	if (!ArcgisFilterLiteral(bind_data, column, constant, literal)) {
		return;
	}
	string op;
	switch (comparison) {
	case ExpressionType::COMPARE_EQUAL:
		op = " = ";
		break;
	case ExpressionType::COMPARE_LESSTHAN:
		op = " < ";
		break;
	case ExpressionType::COMPARE_LESSTHANOREQUALTO:
		op = " <= ";
		break;
	case ExpressionType::COMPARE_GREATERTHAN:
		op = " > ";
		break;
	case ExpressionType::COMPARE_GREATERTHANOREQUALTO:
		op = " >= ";
		break;
	default:
		return;
	}
	if (comparison != ExpressionType::COMPARE_EQUAL && bind_data.text_filters[column]) {
		return;
	}
	bind_data.filters.push_back(bind_data.fields[column] + op + literal);
}

//! Collect the parts of one filter that are safe to send. Anything else is left for DuckDB.
static void ArcgisCollectFilter(ClientContext &context, const LogicalGet &get, const Expression &expr,
                                ArcgisLayerBindData &bind_data) {
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_CONJUNCTION &&
	    expr.GetExpressionType() == ExpressionType::CONJUNCTION_AND) {
		for (auto &child : expr.Cast<BoundConjunctionExpression>().GetChildren()) {
			ArcgisCollectFilter(context, get, *child, bind_data);
		}
		return;
	}
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_OPERATOR) {
		auto &children = expr.Cast<BoundOperatorExpression>().GetChildren();
		if (children.empty()) {
			return;
		}
		auto column = PushdownFilterColumn(get, *children[0]);
		if (!column.IsValid()) {
			return;
		}
		const auto index = column.GetIndex();
		if (bind_data.integer_limits[index] == 0 && !bind_data.text_filters[index]) {
			return;
		}
		auto &field = bind_data.fields[index];
		if (expr.GetExpressionType() == ExpressionType::OPERATOR_IS_NULL) {
			bind_data.filters.push_back(field + " IS NULL");
		} else if (expr.GetExpressionType() == ExpressionType::OPERATOR_IS_NOT_NULL) {
			bind_data.filters.push_back(field + " IS NOT NULL");
		} else if (expr.GetExpressionType() == ExpressionType::COMPARE_IN) {
			vector<string> literals;
			for (idx_t i = 1; i < children.size(); i++) {
				Value constant;
				string literal;
				if (!PushdownFoldConstant(context, *children[i], constant) ||
				    !ArcgisFilterLiteral(bind_data, index, constant, literal)) {
					return;
				}
				literals.push_back(std::move(literal));
			}
			if (!literals.empty()) {
				bind_data.filters.push_back(field + " IN (" + StringUtil::Join(literals, ", ") + ")");
			}
		}
		return;
	}
	if (expr.GetExpressionClass() != ExpressionClass::BOUND_FUNCTION) {
		return;
	}
	auto &function = expr.Cast<BoundFunctionExpression>();
	Value constant;
	if (expr.GetExpressionType() == ExpressionType::COMPARE_BETWEEN) {
		if (!BoundBetweenExpression::HasValidBindData(function)) {
			return;
		}
		auto column = PushdownFilterColumn(get, BoundBetweenExpression::Input(function));
		if (!column.IsValid()) {
			return;
		}
		if (PushdownFoldConstant(context, BoundBetweenExpression::LowerBound(function), constant)) {
			ArcgisAddComparison(bind_data, column.GetIndex(), BoundBetweenExpression::LowerComparisonType(function),
			                    constant);
		}
		if (PushdownFoldConstant(context, BoundBetweenExpression::UpperBound(function), constant)) {
			ArcgisAddComparison(bind_data, column.GetIndex(), BoundBetweenExpression::UpperComparisonType(function),
			                    constant);
		}
		return;
	}
	if (!BoundComparisonExpression::IsComparison(expr)) {
		return;
	}
	auto &left = BoundComparisonExpression::Left(function);
	auto &right = BoundComparisonExpression::Right(function);
	auto column = PushdownFilterColumn(get, left);
	if (column.IsValid()) {
		if (PushdownFoldConstant(context, right, constant)) {
			ArcgisAddComparison(bind_data, column.GetIndex(), expr.GetExpressionType(), constant);
		}
		return;
	}
	column = PushdownFilterColumn(get, right);
	if (column.IsValid() && PushdownFoldConstant(context, left, constant)) {
		ArcgisAddComparison(bind_data, column.GetIndex(), FlipComparisonExpression(expr.GetExpressionType()), constant);
	}
}

static void ArcgisPushdownFilter(ClientContext &context, LogicalGet &get, FunctionData *bind_data_p,
                                 vector<unique_ptr<Expression>> &filters) {
	if (!bind_data_p) {
		return;
	}
	auto &bind_data = bind_data_p->Cast<ArcgisLayerBindData>();
	for (auto &filter : filters) {
		ArcgisCollectFilter(context, get, *filter, bind_data);
	}
}

//! URL-encoded `where` value. A condition that would make the URL too long is left to DuckDB.
static string ArcgisWhere(const ArcgisLayerBindData &bind_data) {
	string where;
	unordered_set<string> seen;
	for (auto &filter : bind_data.filters) {
		if (!seen.insert(filter).second) {
			continue;
		}
		auto condition = StringUtil::URLEncode((where.empty() ? "" : " AND ") + filter);
		if (where.size() + condition.size() <= ARCGIS_MAX_WHERE_LENGTH) {
			where += condition;
		}
	}
	return where.empty() ? "1%3D1" : where;
}

static unique_ptr<GlobalTableFunctionState> ArcgisLayerInit(ClientContext &context, TableFunctionInitInput &input) {
	auto &bind_data = input.bind_data->Cast<ArcgisLayerBindData>();
	auto state = make_uniq<ArcgisLayerGlobalState>();
	state->column_ids = input.column_ids;
	state->page_size = bind_data.page_size;

	// The object id is always requested: it proves pages neither overlap nor repeat.
	string out_fields = bind_data.object_id_field;
	unordered_set<string> requested {bind_data.object_id_field};
	for (auto column_id : state->column_ids) {
		if (!IsVirtualColumn(column_id) && requested.insert(bind_data.fields[column_id]).second) {
			out_fields += "," + bind_data.fields[column_id];
		}
	}
	state->where = ArcgisWhere(bind_data);
	out_fields = StringUtil::URLEncode(out_fields);
	if (state->where.size() + out_fields.size() > ARCGIS_MAX_WHERE_AND_FIELDS_LENGTH) {
		out_fields = "*";
	}
	state->query_url = bind_data.layer_url + "/query?f=json&where=" + state->where + "&outFields=" + out_fields +
	                   "&returnGeometry=false&orderByFields=" + StringUtil::URLEncode(bind_data.object_id_field);
	return std::move(state);
}

static ArcgisPage ArcgisFetchPage(ClientContext &context, const string &url, const std::atomic<bool> &cancelled) {
	ArcgisPage page;
	page.document = ArcgisGetJson(context, url, &cancelled);
	auto root = page.document->GetRoot();
	auto features = root.GetMember("features");
	if (!features.IsValid() || !features.IsArray()) {
		throw IOException("open_data_duck: ArcGIS response for URL '%s' has no features array", url);
	}
	features.IterateArray([&](JSONValue feature) {
		auto attributes = feature.GetMember("attributes");
		if (!attributes.IsValid() || !attributes.IsObject()) {
			throw IOException("open_data_duck: ArcGIS response for URL '%s' has a feature without attributes", url);
		}
		page.rows.push_back(attributes);
	});
	page.exceeded_transfer_limit = JsonBoolean(root, "exceededTransferLimit");
	return page;
}

static void ArcgisRequestPage(ClientContext &context, ArcgisLayerGlobalState &state) {
	auto url = state.query_url + "&resultOffset=" + to_string(state.next_offset) +
	           "&resultRecordCount=" + to_string(state.page_size);
	ArcgisPendingPage pending;
	pending.requested = state.page_size;
	pending.page = std::async(std::launch::async, [&context, &state, url]() {
		return ArcgisFetchPage(context, url, state.cancelled);
	});
	state.pending.push_back(std::move(pending));
	state.next_offset += state.page_size;
}

static idx_t ArcgisFeatureCount(ClientContext &context, const ArcgisLayerBindData &bind_data, const string &where) {
	auto document =
	    ArcgisGetJson(context, bind_data.layer_url + "/query?f=json&where=" + where + "&returnCountOnly=true");
	auto count = JsonNonNegativeInteger(document->GetRoot(), "count", -1);
	if (count < 0) {
		throw IOException("open_data_duck: ArcGIS layer '%s' did not return a feature count", bind_data.layer_url);
	}
	return idx_t(count);
}

static int64_t ArcgisInteger(const JSONValue &value) {
	return value.GetType() == JSONValueType::UNSIGNED_INTEGER ? NumericCast<int64_t>(value.GetUnsignedInteger())
	                                                          : value.GetSignedInteger();
}

//! Load the next page into `state.page`; false once the whole layer has been read.
static bool ArcgisNextPage(ClientContext &context, const ArcgisLayerBindData &bind_data,
                           ArcgisLayerGlobalState &state) {
	if (state.finished) {
		return false;
	}
	if (!state.started) {
		// Alone, without read-ahead or a count: a LIMIT met here costs one data request.
		ArcgisRequestPage(context, state);
		state.started = true;
	} else {
		if (!state.expected.IsValid()) {
			state.expected = ArcgisFeatureCount(context, bind_data, state.where);
		}
		const auto expected = state.expected.GetIndex();
		if (state.received >= expected && !state.page.exceeded_transfer_limit) {
			state.finished = true;
			return false;
		}
		if (state.page.rows.empty()) {
			throw IOException("open_data_duck: ArcGIS layer '%s' stopped after %llu of %llu features; refusing to return "
			                  "a partial result",
			                  bind_data.layer_url, state.received, expected);
		}
		while (state.pending.empty() || (state.pending.size() < state.read_ahead && state.next_offset < expected)) {
			ArcgisRequestPage(context, state);
		}
		state.read_ahead = MinValue<idx_t>(state.read_ahead * 2, ARCGIS_MAX_READ_AHEAD);
	}

	auto &front = state.pending.front();
	while (front.page.wait_for(std::chrono::milliseconds(50)) != std::future_status::ready) {
		if (context.IsInterrupted()) {
			throw InterruptException();
		}
	}
	const auto requested = front.requested;
	state.page = front.page.get();
	state.page_offset = 0;
	state.pending.pop_front();

	for (auto &row : state.page.rows) {
		auto object_id = row.GetMember(bind_data.object_id_field);
		if (!object_id.IsValid() || !object_id.IsInteger()) {
			throw IOException("open_data_duck: ArcGIS layer '%s' returned a feature without an integer %s",
			                  bind_data.layer_url, bind_data.object_id_field);
		}
		const auto id = ArcgisInteger(object_id);
		if (state.has_last_object_id && id <= state.last_object_id) {
			throw IOException("open_data_duck: ArcGIS layer '%s' returned %s %lld after %lld; pages overlap or are "
			                  "unordered. The layer may have changed during the read; retry the query",
			                  bind_data.layer_url, bind_data.object_id_field, id, state.last_object_id);
		}
		state.has_last_object_id = true;
		state.last_object_id = id;
	}

	const auto row_count = state.page.rows.size();
	state.received += row_count;
	if (row_count != requested) {
		// The server served another page size than asked for, so the offsets read
		// ahead are wrong. Continue from the real one.
		state.pending.clear();
		state.next_offset = state.received;
		if (row_count > 0 && row_count < requested && state.page.exceeded_transfer_limit) {
			state.page_size = row_count;
		}
	}
	return true;
}

static Value ArcgisValue(const ArcgisLayerBindData &bind_data, idx_t column, const JSONValue &row) {
	auto &field = bind_data.fields[column];
	auto &type = bind_data.types[column];
	auto value = row.GetMember(field);
	if (!value.IsValid()) {
		throw IOException("open_data_duck: ArcGIS layer '%s' returned a feature without field '%s'",
		                  bind_data.layer_url, field);
	}
	if (value.IsNull()) {
		return Value(type);
	}
	if (type.id() == LogicalTypeId::TIMESTAMP && value.IsInteger()) {
		return Value::TIMESTAMP(Timestamp::FromEpochMs(ArcgisInteger(value)));
	}
	Value raw;
	if (value.IsString()) {
		raw = Value(value.GetString());
	} else if (value.IsInteger()) {
		raw = Value::BIGINT(ArcgisInteger(value));
	} else if (value.IsNumber()) {
		raw = Value::DOUBLE(value.GetNumber());
	} else {
		raw = Value(value.ToString());
	}
	string error;
	auto result = raw.DefaultTryCastAs(type, &error);
	if (!result) {
		throw IOException("open_data_duck: ArcGIS layer '%s' field '%s' has value %s, expected %s", bind_data.layer_url,
		                  field, value.ToString(), type.ToString());
	}
	return std::move(*result);
}

static void ArcgisLayerScan(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<ArcgisLayerBindData>();
	auto &state = data_p.global_state->Cast<ArcgisLayerGlobalState>();

	while (state.page_offset >= state.page.rows.size()) {
		if (!ArcgisNextPage(context, bind_data, state)) {
			return;
		}
	}
	const auto count = MinValue<idx_t>(state.page.rows.size() - state.page_offset, STANDARD_VECTOR_SIZE);
	for (idx_t i = 0; i < count; i++) {
		auto &row = state.page.rows[state.page_offset++];
		for (idx_t col = 0; col < state.column_ids.size(); col++) {
			const auto column_id = state.column_ids[col];
			// count(*) projects a virtual column only; its value is never read.
			output.data[col].Append(IsVirtualColumn(column_id) ? Value(output.data[col].GetType())
			                                                   : ArcgisValue(bind_data, column_id, row));
		}
	}
}

//===--------------------------------------------------------------------===//
// Parameterized series facades: BLS Public Data API v2 and FRED
//===--------------------------------------------------------------------===//
// Smoke-sample facades pin one series and one year, so they cannot answer live
// economic news. These scans take their parameters from the WHERE clause
// instead: the optimizer hands the filters over `series_id` and the time
// column to the scan (pushdown_complex_filter), the scan turns them into one
// bounded API request at init time, and the filters stay in the plan so DuckDB
// still applies them to the rows that come back. Without a series_id filter
// the scan refuses to run: nothing here fetches "everything".

struct SeriesScanRequest {
	//! Distinct series ids from `series_id = '...'` / `series_id IN (...)`, in query order.
	vector<string> series_ids;
	bool has_series_filter = false;
	//! Inclusive bounds on the time column (INTEGER year for BLS, DATE for FRED). NULL = unbounded.
	Value lower;
	Value upper;
};

struct SeriesScanBindData : public TableFunctionData {
	string url;
	SeriesScanRequest request;

	unique_ptr<FunctionData> Copy() const override {
		return make_uniq<SeriesScanBindData>(*this);
	}
	bool Equals(const FunctionData &other) const override {
		return false;
	}
};

struct SeriesScanGlobalState : public GlobalTableFunctionState {
	vector<vector<Value>> rows;
	idx_t offset = 0;

	idx_t MaxThreads() const override {
		return 1;
	}
};

static void SeriesScanRows(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &state = data_p.global_state->Cast<SeriesScanGlobalState>();
	idx_t count = 0;
	while (state.offset < state.rows.size() && count < STANDARD_VECTOR_SIZE) {
		auto &row = state.rows[state.offset++];
		for (idx_t col = 0; col < row.size(); col++) {
			output.data[col].Append(row[col]);
		}
		count++;
	}
}

static void SeriesScanAddSeries(SeriesScanRequest &request, const Value &constant) {
	request.has_series_filter = true;
	auto series_id = Stripped(constant.ToString());
	if (series_id.empty()) {
		return;
	}
	for (auto &existing : request.series_ids) {
		if (existing == series_id) {
			return;
		}
	}
	request.series_ids.push_back(series_id);
}

//! Shift an exclusive bound to the inclusive one the APIs take: years by one, dates by one day.
static bool SeriesScanInclusiveBound(const Value &bound, const LogicalType &time_type, bool is_lower, Value &result) {
	auto cast = bound.DefaultTryCastAs(time_type);
	if (!cast || cast->IsNull()) {
		return false;
	}
	if (time_type.id() == LogicalTypeId::INTEGER) {
		auto year = cast->GetValue<int32_t>();
		result = Value::INTEGER(is_lower ? year + 1 : year - 1);
		return true;
	}
	auto date = cast->GetValue<date_t>();
	result = Value::DATE(date_t(date.days + (is_lower ? 1 : -1)));
	return true;
}

static void SeriesScanAddBound(SeriesScanRequest &request, const LogicalType &time_type, ExpressionType comparison,
                               const Value &constant) {
	Value bound;
	switch (comparison) {
	case ExpressionType::COMPARE_EQUAL: {
		auto cast = constant.DefaultTryCastAs(time_type);
		if (!cast || cast->IsNull()) {
			return;
		}
		SeriesScanAddBound(request, time_type, ExpressionType::COMPARE_GREATERTHANOREQUALTO, *cast);
		SeriesScanAddBound(request, time_type, ExpressionType::COMPARE_LESSTHANOREQUALTO, *cast);
		return;
	}
	case ExpressionType::COMPARE_GREATERTHANOREQUALTO:
	case ExpressionType::COMPARE_LESSTHANOREQUALTO: {
		auto cast = constant.DefaultTryCastAs(time_type);
		if (!cast || cast->IsNull()) {
			return;
		}
		bound = *cast;
		break;
	}
	case ExpressionType::COMPARE_GREATERTHAN:
	case ExpressionType::COMPARE_LESSTHAN:
		if (!SeriesScanInclusiveBound(constant, time_type, comparison == ExpressionType::COMPARE_GREATERTHAN, bound)) {
			return;
		}
		break;
	default:
		return;
	}
	const bool is_lower = comparison == ExpressionType::COMPARE_GREATERTHANOREQUALTO ||
	                      comparison == ExpressionType::COMPARE_GREATERTHAN;
	auto &target = is_lower ? request.lower : request.upper;
	if (target.IsNull() || (is_lower ? bound > target : bound < target)) {
		target = bound;
	}
}

//! Walk one pushed-down filter. Recognizes AND trees of `series_id = c`, `series_id IN (c, ...)`,
//! and constant comparisons / BETWEEN on the time column. Anything else is left for DuckDB.
static void SeriesScanCollectFilter(ClientContext &context, const LogicalGet &get, const Expression &expr,
                                    const LogicalType &time_type, SeriesScanRequest &request) {
	constexpr idx_t SERIES_COLUMN = 0;
	constexpr idx_t TIME_COLUMN = 1;
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_CONJUNCTION &&
	    expr.GetExpressionType() == ExpressionType::CONJUNCTION_AND) {
		for (auto &child : expr.Cast<BoundConjunctionExpression>().GetChildren()) {
			SeriesScanCollectFilter(context, get, *child, time_type, request);
		}
		return;
	}
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_OPERATOR &&
	    expr.GetExpressionType() == ExpressionType::COMPARE_IN) {
		auto &children = expr.Cast<BoundOperatorExpression>().GetChildren();
		if (children.empty()) {
			return;
		}
		auto column = PushdownFilterColumn(get, *children[0]);
		if (!column.IsValid() || column.GetIndex() != SERIES_COLUMN) {
			return;
		}
		vector<Value> constants;
		for (idx_t i = 1; i < children.size(); i++) {
			Value constant;
			if (!PushdownFoldConstant(context, *children[i], constant)) {
				return;
			}
			constants.push_back(std::move(constant));
		}
		for (auto &constant : constants) {
			SeriesScanAddSeries(request, constant);
		}
		return;
	}
	if (expr.GetExpressionClass() != ExpressionClass::BOUND_FUNCTION) {
		return;
	}
	auto &function = expr.Cast<BoundFunctionExpression>();
	if (expr.GetExpressionType() == ExpressionType::COMPARE_BETWEEN) {
		if (!BoundBetweenExpression::HasValidBindData(function)) {
			return;
		}
		auto column = PushdownFilterColumn(get, BoundBetweenExpression::Input(function));
		if (!column.IsValid() || column.GetIndex() != TIME_COLUMN) {
			return;
		}
		Value lower;
		Value upper;
		if (PushdownFoldConstant(context, BoundBetweenExpression::LowerBound(function), lower)) {
			SeriesScanAddBound(request, time_type, BoundBetweenExpression::LowerComparisonType(function), lower);
		}
		if (PushdownFoldConstant(context, BoundBetweenExpression::UpperBound(function), upper)) {
			SeriesScanAddBound(request, time_type, BoundBetweenExpression::UpperComparisonType(function), upper);
		}
		return;
	}
	if (!BoundComparisonExpression::IsComparison(expr)) {
		return;
	}
	auto comparison = expr.GetExpressionType();
	auto &left = BoundComparisonExpression::Left(function);
	auto &right = BoundComparisonExpression::Right(function);
	auto column = PushdownFilterColumn(get, left);
	Value constant;
	if (column.IsValid()) {
		if (!PushdownFoldConstant(context, right, constant)) {
			return;
		}
	} else {
		column = PushdownFilterColumn(get, right);
		if (!column.IsValid() || !PushdownFoldConstant(context, left, constant)) {
			return;
		}
		comparison = FlipComparisonExpression(comparison);
	}
	if (column.GetIndex() == SERIES_COLUMN) {
		if (comparison == ExpressionType::COMPARE_EQUAL) {
			SeriesScanAddSeries(request, constant);
		}
		return;
	}
	if (column.GetIndex() == TIME_COLUMN) {
		SeriesScanAddBound(request, time_type, comparison, constant);
	}
}

template <LogicalTypeId TIME_TYPE>
static void SeriesScanPushdownComplexFilter(ClientContext &context, LogicalGet &get, FunctionData *bind_data_p,
                                            vector<unique_ptr<Expression>> &filters) {
	if (!bind_data_p) {
		return;
	}
	auto &bind_data = bind_data_p->Cast<SeriesScanBindData>();
	const LogicalType time_type(TIME_TYPE);
	for (auto &filter : filters) {
		SeriesScanCollectFilter(context, get, *filter, time_type, bind_data.request);
	}
}

static bool IsSafeSeriesId(const string &series_id) {
	if (series_id.empty() || series_id.size() > 64) {
		return false;
	}
	for (auto c : series_id) {
		if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-' ||
		      c == '.')) {
			return false;
		}
	}
	return true;
}

static void RequireSeriesFilter(const SeriesScanBindData &bind_data, const string &facade, const string &example) {
	if (!bind_data.request.has_series_filter) {
		throw InvalidInputException("open_data_duck: %s is parameterized by the WHERE clause and needs a constant "
		                            "series_id filter, e.g. %s. Joins and OR conditions on series_id are not pushed "
		                            "down; use series_id IN (...) instead.",
		                            facade, example);
	}
	if (bind_data.request.series_ids.empty()) {
		throw InvalidInputException("open_data_duck: %s series_id filter resolved to no series ids", facade);
	}
	for (auto &series_id : bind_data.request.series_ids) {
		if (!IsSafeSeriesId(series_id)) {
			throw InvalidInputException("open_data_duck: %s rejected series id '%s'; expected letters, digits, '_', "
			                            "'-' or '.' only",
			                            facade, series_id);
		}
	}
}

//! Strip `name=value` from a URL query string; returns the removed value ("" when absent).
static string TakeQueryParameter(string &url, const string &name) {
	auto question = url.find('?');
	if (question == string::npos) {
		return string();
	}
	auto query = url.substr(question + 1);
	auto parts = StringUtil::Split(query, '&');
	string value;
	vector<string> kept;
	for (auto &part : parts) {
		if (part.empty()) {
			continue;
		}
		if (StringUtil::StartsWith(part, name + "=")) {
			value = part.substr(name.size() + 1);
			continue;
		}
		if (part == name) {
			continue;
		}
		kept.push_back(part);
	}
	url = url.substr(0, question);
	if (!kept.empty()) {
		url += "?" + StringUtil::Join(kept, "&");
	}
	return value;
}

//! An unresolved auth placeholder such as `{api_key}` means no key is configured.
static bool IsUnresolvedAuthValue(const string &value) {
	auto stripped = Stripped(value);
	return stripped.empty() || (StringUtil::StartsWith(stripped, "{") && StringUtil::EndsWith(stripped, "}")) ||
	       stripped == "<secret>";
}

static string HttpGetJsonBody(ClientContext &context, const string &url, const string &label) {
	auto &transport_manager = DBConfig::GetConfig(context).GetHTTPTransportManager();
	auto session = transport_manager.CreateSession(context, url);
	HTTPHeaders headers;
	headers.Insert("Accept", "application/json");
	headers.Insert("User-Agent", OpenDataDuckUserAgent());
	GetRequestInfo request(url, headers, session.Parameters(), nullptr, nullptr);
	auto response = session.Request(request);
	if (!response || !response->Success()) {
		string error = response ? response->GetError() : string("no response");
		if (response && !response->body.empty()) {
			JSONParseError parse_error;
			auto document = JSONDocument::TryParse(response->body.c_str(), response->body.size(), parse_error);
			if (document) {
				auto message = JsonString(document->GetRoot(), "error_message");
				if (!message.empty()) {
					error += ": " + message;
				}
			}
		}
		throw IOException("open_data_duck: %s request failed: %s", label, error);
	}
	return response->body;
}

//! POST a JSON document. DuckDB core ships a GET-only HTTP client; httpfs installs
//! the transport that implements POST, so try the autoloader before giving up.
static string SeriesHttpPostJson(ClientContext &context, const string &url, const string &body, const string &label) {
	auto &db = DatabaseInstance::GetDatabase(context);
	if (!db.ExtensionIsLoaded("httpfs")) {
		ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
	}
	const string needs_httpfs = "open_data_duck: " + label +
	                            " needs the httpfs extension to send POST requests. Run INSTALL httpfs; LOAD httpfs; "
	                            "and retry.";
	if (!db.ExtensionIsLoaded("httpfs")) {
		throw InvalidInputException(needs_httpfs);
	}
	auto &transport_manager = DBConfig::GetConfig(context).GetHTTPTransportManager();
	auto session = transport_manager.CreateSession(context, url);
	HTTPHeaders headers;
	headers.Insert("Content-Type", "application/json");
	headers.Insert("Accept", "application/json");
	headers.Insert("User-Agent", OpenDataDuckUserAgent());
	PostRequestInfo request(url, headers, session.Parameters(), const_data_ptr_cast(body.data()), body.size());
	unique_ptr<HTTPResponse> response;
	try {
		response = session.Request(request);
	} catch (NotImplementedException &) {
		throw InvalidInputException(needs_httpfs);
	}
	if (!response || !response->Success()) {
		const auto error = response ? response->GetError() : string("no response");
		throw IOException("open_data_duck: %s request failed: %s", label, error);
	}
	if (!request.buffer_out.empty()) {
		return request.buffer_out;
	}
	return response->body;
}

static int32_t CurrentYear() {
	return Date::ExtractYear(Timestamp::GetDate(Timestamp::GetCurrentTimestamp()));
}

//===--------------------------------------------------------------------===//
// BLS: open_data_bls_series(url) — POST https://api.bls.gov/publicAPI/v2/timeseries/data/
//===--------------------------------------------------------------------===//

static constexpr const char *BLS_SERIES_FACADE = "odd.bls.latest.series";
static constexpr const char *BLS_API_PREFIX = "https://api.bls.gov/publicAPI/v2/timeseries/data/";

static unique_ptr<FunctionData> BlsSeriesBind(ClientContext &context, TableFunctionBindInput &input,
                                              vector<LogicalType> &return_types, vector<Identifier> &names) {
	if (input.inputs.empty() || input.inputs[0].IsNull()) {
		throw BinderException("open_data_bls_series(url) requires a non-NULL URL");
	}
	auto result = make_uniq<SeriesScanBindData>();
	result->url = Stripped(StringValue::Get(input.inputs[0]));
	if (!StringUtil::StartsWith(StringUtil::Lower(result->url), StringUtil::Lower(BLS_API_PREFIX))) {
		throw InvalidInputException("open_data_duck: open_data_bls_series() only accepts the BLS Public Data API v2 "
		                            "timeseries URL %s",
		                            BLS_API_PREFIX);
	}
	names.emplace_back("series_id");
	return_types.emplace_back(LogicalType::VARCHAR);
	names.emplace_back("year");
	return_types.emplace_back(LogicalType::INTEGER);
	names.emplace_back("period");
	return_types.emplace_back(LogicalType::VARCHAR);
	names.emplace_back("period_name");
	return_types.emplace_back(LogicalType::VARCHAR);
	names.emplace_back("value");
	return_types.emplace_back(LogicalType::DOUBLE);
	names.emplace_back("footnotes");
	return_types.emplace_back(LogicalType::VARCHAR);
	names.emplace_back("latest");
	return_types.emplace_back(LogicalType::BOOLEAN);
	return std::move(result);
}

static Value SeriesNumericValue(const string &raw) {
	auto text = Stripped(raw);
	if (text.empty() || text == "." || text == "-") {
		return Value(LogicalType::DOUBLE);
	}
	char *end = nullptr;
	errno = 0;
	double parsed = std::strtod(text.c_str(), &end);
	if (errno != 0 || end == text.c_str() || *end != '\0' || !std::isfinite(parsed)) {
		return Value(LogicalType::DOUBLE);
	}
	return Value::DOUBLE(parsed);
}

static string BlsRequestBody(const SeriesScanRequest &request, const string &registration_key) {
	// Unregistered: 25 series x 10 years per query, 25 queries/day. Registered: 50 x 20, 500/day.
	const bool keyed = !registration_key.empty();
	const idx_t max_series = keyed ? 50 : 25;
	const int32_t max_years = keyed ? 20 : 10;
	if (request.series_ids.size() > max_series) {
		throw InvalidInputException("open_data_duck: %s accepts at most %d series ids per query (%s); split the "
		                            "series_id IN (...) list",
		                            BLS_SERIES_FACADE, max_series,
		                            keyed ? "registered BLS API key" : "no BLS API key; SET odd_bls_api_key raises it to 50");
	}
	int32_t end_year = request.upper.IsNull() ? CurrentYear() : request.upper.GetValue<int32_t>();
	int32_t start_year = request.lower.IsNull() ? end_year - (max_years - 1) : request.lower.GetValue<int32_t>();
	if (start_year > end_year) {
		throw InvalidInputException("open_data_duck: %s year filter is empty (start %d > end %d)", BLS_SERIES_FACADE,
		                            start_year, end_year);
	}
	if (end_year - start_year + 1 > max_years) {
		throw InvalidInputException("open_data_duck: %s spans %d years but the BLS API returns at most %d per query "
		                            "(%s); narrow the year filter",
		                            BLS_SERIES_FACADE, end_year - start_year + 1, max_years,
		                            keyed ? "registered BLS API key" : "no BLS API key; SET odd_bls_api_key raises it to 20");
	}
	JSONWriter writer;
	auto root = writer.CreateObject();
	auto series = writer.CreateArray();
	for (auto &series_id : request.series_ids) {
		series.AppendString(series_id);
	}
	root.Add("seriesid", series);
	root.AddString("startyear", std::to_string(start_year));
	root.AddString("endyear", std::to_string(end_year));
	if (keyed) {
		root.AddString("registrationkey", registration_key);
	}
	writer.SetRoot(root);
	return writer.ToString();
}

static vector<vector<Value>> ParseBlsSeriesResponse(const string &body, const string &registration_key) {
	JSONParseError error;
	auto document = JSONDocument::TryParse(body.c_str(), body.size(), error);
	if (!document) {
		throw InvalidInputException("open_data_duck: BLS API response is not valid JSON (%s). The BLS website answers "
		                            "'busy' HTML when it throttles; retry later.",
		                            error.message);
	}
	auto root = document->GetRoot();
	auto status = JsonString(root, "status");
	auto messages = JsonStringArray(root, "message");
	if (status != "REQUEST_SUCCEEDED") {
		// BLS echoes an invalid registration key back in its message text.
		auto joined = StringUtil::Join(messages, "; ");
		if (!registration_key.empty()) {
			joined = StringUtil::Replace(joined, registration_key, "<odd_bls_api_key>");
		}
		throw InvalidInputException("open_data_duck: BLS API returned status '%s': %s", status, joined);
	}
	for (auto &message : messages) {
		if (StringUtil::Contains(message, "Invalid Series")) {
			throw InvalidInputException("open_data_duck: BLS API: %s", message);
		}
	}
	auto series_list = root.GetMember("Results").GetMember("series");
	if (!series_list.IsValid() || !series_list.IsArray()) {
		throw InvalidInputException("open_data_duck: BLS API response has no Results.series array");
	}
	vector<vector<Value>> rows;
	series_list.IterateArray([&](JSONValue series) {
		if (!series.IsObject()) {
			return;
		}
		auto series_id = JsonString(series, "seriesID");
		auto data = series.GetMember("data");
		if (!data.IsValid() || !data.IsArray()) {
			return;
		}
		data.IterateArray([&](JSONValue observation) {
			if (!observation.IsObject()) {
				return;
			}
			vector<Value> row;
			row.push_back(Value(series_id));
			auto year = Value(JsonString(observation, "year")).DefaultTryCastAs(LogicalType::INTEGER);
			row.push_back(year ? *year : Value(LogicalType::INTEGER));
			row.push_back(Value(JsonString(observation, "period")));
			row.push_back(Value(JsonString(observation, "periodName")));
			row.push_back(SeriesNumericValue(JsonString(observation, "value")));
			vector<string> footnotes;
			auto footnote_list = observation.GetMember("footnotes");
			if (footnote_list.IsValid() && footnote_list.IsArray()) {
				footnote_list.IterateArray([&](JSONValue footnote) {
					if (!footnote.IsObject()) {
						return;
					}
					auto text = JsonString(footnote, "text");
					if (!text.empty()) {
						footnotes.push_back(text);
					}
				});
			}
			row.push_back(footnotes.empty() ? Value(LogicalType::VARCHAR) : Value(StringUtil::Join(footnotes, "; ")));
			row.push_back(Value::BOOLEAN(JsonString(observation, "latest") == "true"));
			rows.push_back(std::move(row));
		});
	});
	// Newest-first from the API; emit oldest-first per series.
	std::sort(rows.begin(), rows.end(), [](const vector<Value> &left, const vector<Value> &right) {
		if (left[0] != right[0]) {
			return left[0] < right[0];
		}
		if (left[1] != right[1]) {
			return left[1] < right[1];
		}
		return left[2] < right[2];
	});
	return rows;
}

static unique_ptr<GlobalTableFunctionState> BlsSeriesInit(ClientContext &context, TableFunctionInitInput &input) {
	auto &bind_data = input.bind_data->Cast<SeriesScanBindData>();
	RequireSeriesFilter(bind_data, BLS_SERIES_FACADE,
	                    "WHERE series_id IN ('CES0000000001', 'LNS14000000') AND year >= 2025");
	auto url = bind_data.url;
	auto registration_key = TakeQueryParameter(url, "registrationkey");
	if (IsUnresolvedAuthValue(registration_key)) {
		registration_key.clear();
	}
	auto body = BlsRequestBody(bind_data.request, registration_key);
	auto state = make_uniq<SeriesScanGlobalState>();
	state->rows =
	    ParseBlsSeriesResponse(SeriesHttpPostJson(context, url, body, "BLS Public Data API"), registration_key);
	return std::move(state);
}

//===--------------------------------------------------------------------===//
// FRED: open_data_fred_series(url) — GET https://api.stlouisfed.org/fred/series/observations
//===--------------------------------------------------------------------===//

static constexpr const char *FRED_SERIES_FACADE = "odd.fred.latest.series";
static constexpr const char *FRED_API_PREFIX = "https://api.stlouisfed.org/fred/series/observations";
static constexpr idx_t FRED_MAX_SERIES_PER_QUERY = 10;

static unique_ptr<FunctionData> FredSeriesBind(ClientContext &context, TableFunctionBindInput &input,
                                               vector<LogicalType> &return_types, vector<Identifier> &names) {
	if (input.inputs.empty() || input.inputs[0].IsNull()) {
		throw BinderException("open_data_fred_series(url) requires a non-NULL URL");
	}
	auto result = make_uniq<SeriesScanBindData>();
	result->url = Stripped(StringValue::Get(input.inputs[0]));
	if (!StringUtil::StartsWith(StringUtil::Lower(result->url), StringUtil::Lower(FRED_API_PREFIX))) {
		throw InvalidInputException("open_data_duck: open_data_fred_series() only accepts the FRED series observations "
		                            "URL %s",
		                            FRED_API_PREFIX);
	}
	names.emplace_back("series_id");
	return_types.emplace_back(LogicalType::VARCHAR);
	names.emplace_back("date");
	return_types.emplace_back(LogicalType::DATE);
	names.emplace_back("value");
	return_types.emplace_back(LogicalType::DOUBLE);
	names.emplace_back("realtime_start");
	return_types.emplace_back(LogicalType::DATE);
	names.emplace_back("realtime_end");
	return_types.emplace_back(LogicalType::DATE);
	return std::move(result);
}

static Value FredDateValue(const string &raw) {
	auto cast = Value(raw).DefaultTryCastAs(LogicalType::DATE);
	return cast ? *cast : Value(LogicalType::DATE);
}

static void ParseFredObservations(const string &body, const string &series_id, vector<vector<Value>> &rows) {
	JSONParseError error;
	auto document = JSONDocument::TryParse(body.c_str(), body.size(), error);
	if (!document) {
		throw InvalidInputException("open_data_duck: FRED API response for '%s' is not valid JSON: %s", series_id,
		                            error.message);
	}
	auto root = document->GetRoot();
	auto error_message = JsonString(root, "error_message");
	if (!error_message.empty()) {
		throw InvalidInputException("open_data_duck: FRED API error for series '%s': %s", series_id, error_message);
	}
	auto observations = root.GetMember("observations");
	if (!observations.IsValid() || !observations.IsArray()) {
		throw InvalidInputException("open_data_duck: FRED API response for '%s' has no observations array", series_id);
	}
	observations.IterateArray([&](JSONValue observation) {
		if (!observation.IsObject()) {
			return;
		}
		vector<Value> row;
		row.push_back(Value(series_id));
		row.push_back(FredDateValue(JsonString(observation, "date")));
		row.push_back(SeriesNumericValue(JsonString(observation, "value")));
		row.push_back(FredDateValue(JsonString(observation, "realtime_start")));
		row.push_back(FredDateValue(JsonString(observation, "realtime_end")));
		rows.push_back(std::move(row));
	});
}

static unique_ptr<GlobalTableFunctionState> FredSeriesInit(ClientContext &context, TableFunctionInitInput &input) {
	auto &bind_data = input.bind_data->Cast<SeriesScanBindData>();
	RequireSeriesFilter(bind_data, FRED_SERIES_FACADE, "WHERE series_id = 'UNRATE' AND date >= '2025-01-01'");
	if (bind_data.request.series_ids.size() > FRED_MAX_SERIES_PER_QUERY) {
		throw InvalidInputException("open_data_duck: %s fetches one FRED request per series and accepts at most %d "
		                            "series ids per query",
		                            FRED_SERIES_FACADE, FRED_MAX_SERIES_PER_QUERY);
	}
	auto url_template = bind_data.url;
	if (IsUnresolvedAuthValue(TakeQueryParameter(url_template, "api_key"))) {
		throw InvalidInputException("open_data_duck: %s requires a FRED API key. Run SET odd_fred_api_key = "
		                            "'<secret>'; or set environment variable FRED_API_KEY.",
		                            FRED_SERIES_FACADE);
	}
	// Keep the key in the URL; only the parameters this scan owns are replaced.
	url_template = bind_data.url;
	TakeQueryParameter(url_template, "series_id");
	TakeQueryParameter(url_template, "observation_start");
	TakeQueryParameter(url_template, "observation_end");
	auto state = make_uniq<SeriesScanGlobalState>();
	for (auto &series_id : bind_data.request.series_ids) {
		string url = url_template + (url_template.find('?') == string::npos ? "?" : "&") + "series_id=" + series_id;
		if (!bind_data.request.lower.IsNull()) {
			url += "&observation_start=" + Date::ToString(bind_data.request.lower.GetValue<date_t>());
		}
		if (!bind_data.request.upper.IsNull()) {
			url += "&observation_end=" + Date::ToString(bind_data.request.upper.GetValue<date_t>());
		}
		ParseFredObservations(HttpGetJsonBody(context, url, "FRED API series '" + series_id + "'"), series_id,
		                      state->rows);
	}
	return std::move(state);
}

//===--------------------------------------------------------------------===//
// Registry-driven WHERE pushdown for API-backed tables (issue #1427)
//===--------------------------------------------------------------------===//
// open_data_api_query(url_template, api_json) is the reader behind facades whose
// registry table declares an `api:` block. The optimizer hands simple filters
// (=, IN, ranges, IS [NOT] NULL, AND-only) to pushdown_complex_filter; init
// renders them with the table's dialect translator into the URL template, and
// the scan pages through the answer. filter_pushdown stays false, so DuckDB
// applies every filter again: the server may return too many rows, never too few.
//
// Two parts, as decided in #1370:
//   - the translator (C++, one per URL dialect) owns quoting and escaping;
//   - the variables (YAML) say where the rendered filter goes: {where}, {col},
//     {col:min}, {col:max}.
// Dialects: `socrata` (#1427), `odata` (#1429), `fiscaldata` (#1431), `sdmx` (#1430) and `pxweb` (#1432),
// each an ApiDialectTranslator implementation below.

enum class ApiFilterType : uint8_t { TEXT, INTEGER, DATE, TIMESTAMP, PERIOD };

struct ApiFilterSpec {
	//! Facade column the user filters on.
	string column;
	//! Upstream field name used in the rendered predicate (api.filters.<col>.param, default: column).
	string param;
	ApiFilterType type = ApiFilterType::TEXT;
	bool required = false;
	bool has_default = false;
	string default_value;
};

//! What the WHERE clause said about one declared filter column. Every member is a
//! condition DuckDB also applies, so dropping any of them only widens the request.
struct ApiPushedFilter {
	//! Each `= c` / `IN (...)` adds one set; the sets are joined with AND.
	vector<vector<Value>> value_sets;
	Value lower;
	bool lower_inclusive = true;
	Value upper;
	bool upper_inclusive = true;
	bool is_null = false;
	bool is_not_null = false;
};

static constexpr idx_t API_QUERY_MAX_PAGE_SIZE = 50000;
//! IN lists longer than this stay in DuckDB.
static constexpr idx_t API_QUERY_MAX_IN_LIST = 100;
//! Longest URL-encoded predicate ODD sends; longer conditions stay in DuckDB (ArcGIS 404s
//! a query string of about 2,000 characters, and most API gateways have a similar limit).
static constexpr idx_t API_QUERY_MAX_WHERE_LENGTH = 1500;
//! Rows the bind-time schema sniff reads when the registry declares no api.columns.
static constexpr idx_t API_QUERY_SNIFF_ROWS = 200;
//! Most requests one scan may send when a dialect splits a selection (pxweb cell cap).
static constexpr idx_t API_QUERY_MAX_REQUESTS = 500;
//! Longest request URL a split selection may render; longer ones are split further. SSB
//! answers 404 above about 2,100 characters (measured 2,084 ok / 2,105 not), so a full
//! Region list (375 codes) is sent in two requests.
static constexpr idx_t API_QUERY_MAX_URL_LENGTH = 1900;

struct ApiQueryBindData;

//! Renders pushed filters for one URL grammar. Quoting and escaping live only here.
class ApiDialectTranslator {
public:
	virtual ~ApiDialectTranslator() = default;
	virtual string Name() const = 0;
	//! Whether the whole predicate can go into one {where} variable.
	virtual bool SupportsWhere() const = 0;
	//! Quoted literal for a predicate; false = this value cannot be sent safely.
	virtual bool Literal(const ApiFilterSpec &spec, const Value &value, string &literal) const = 0;
	//! Unquoted value for a {col} / {col:min} / {col:max} variable; false = cannot be sent.
	virtual bool BareValue(const ApiFilterSpec &spec, const Value &value, string &bare) const = 0;
	//! Separator between the values of an IN list substituted into {col}.
	virtual string ListSeparator() const = 0;
	//! Conditions for one column, in the dialect's grammar. Never more restrictive than `filter`.
	virtual vector<string> Conditions(const ApiFilterSpec &spec, const ApiPushedFilter &filter) const = 0;
	//! Whether a rendered condition is a NULL test; those do not satisfy a required filter.
	virtual bool IsNullTest(const string &condition) const = 0;
	//! Joins conditions; all dialects so far are AND-only.
	virtual string Join(const vector<string> &conditions) const = 0;
	//! Predicate that matches every row, used when {where} sits inside a larger parameter value.
	virtual string Tautology() const = 0;
	//! Query-string parameters that select one page.
	virtual string PageParameters(idx_t limit, idx_t offset) const = 0;
	//! Appended to the template when it has no stable order, so pages neither overlap nor skip.
	virtual string DefaultOrder(const string &url) const = 0;
	//! Parameters the template must not set itself because the reader owns them.
	virtual vector<string> ReservedParameters() const = 0;
	//! Parameters the template must set itself, because the reader cannot supply them.
	virtual vector<string> RequiredParameters() const = 0;
	//! Rows per page when the registry sets no page_size; never above API_QUERY_MAX_PAGE_SIZE.
	virtual idx_t DefaultPageSize() const = 0;
	//! Whether HTTP 404 on a page after the first means "no more rows" rather than an error.
	//! Fiscal Data answers 404 Not Found for a page past the end; nothing marks the last full page.
	virtual bool NotFoundEndsPaging() const {
		return false;
	}
	//! Whether {col:min}/{col:max} variables exist in this grammar.
	virtual bool SupportsBounds() const {
		return true;
	}
	//! Whether the schema may be sniffed from a sample when api.columns is absent.
	virtual bool SupportsSchemaSniff() const {
		return true;
	}
	//! Dialect-specific template rules beyond reserved/required parameters; throws for a bad one.
	virtual void CheckTemplate(const string &url, const string &ref) const {
	}
	//! Text a non-text cell carries for "no value" (PxWeb `..`); the scan reads it as NULL.
	virtual bool IsNullToken(const string &text) const {
		return false;
	}
	//! Dialects that do not page by offset build every request URL up front from the pushed
	//! filters (pxweb: metadata code lists split under the cell cap). Returns false when the
	//! dialect pages with PageParameters instead; `urls` may be empty when no row can match.
	virtual bool SelectionRequests(ClientContext &context, const ApiQueryBindData &bind_data,
	                               vector<string> &urls) const {
		return false;
	}
	//! Whether the service pages with PageParameters(); an unpaged dialect answers in one response.
	virtual bool Paged() const {
		return true;
	}
	//! Whether HTTP 404 means "no observations match" rather than a failure (SDMX REST).
	virtual bool NotFoundIsEmpty() const {
		return false;
	}
	//! Accept header for data requests.
	virtual string AcceptHeader() const {
		return "text/csv";
	}
	//! Whether declared api.columns map onto the CSV by position (the header carries the
	//! provider's own labels, e.g. SDMX-CSV `LAST UPDATE`) instead of by name.
	virtual bool PositionalColumns() const {
		return false;
	}
	//! URL-encoded text for a {col} / {col:min} / {col:max} variable when the query sets no filter
	//! and the registry declares `default`. `typed_default` is the default cast to the filter type.
	virtual bool RenderDefault(const ApiFilterSpec &spec, const Value &typed_default, string &rendered) const {
		string bare;
		if (!BareValue(spec, typed_default, bare)) {
			return false;
		}
		rendered = StringUtil::URLEncode(bare);
		return true;
	}
};

//! Socrata SoQL ($where): `col = 'x'`, `col IN ('a','b')`, `col >= '2024-01-01T00:00:00.000'`,
//! `col IS NULL`. Text compares case-sensitively, so `=` and IN on text are safe; text ranges
//! are not sent because Socrata may order text differently from DuckDB.
class SocrataTranslator : public ApiDialectTranslator {
public:
	string Name() const override {
		return "socrata";
	}
	bool SupportsWhere() const override {
		return true;
	}

	bool BareValue(const ApiFilterSpec &spec, const Value &value, string &bare) const override {
		if (value.IsNull()) {
			return false;
		}
		switch (spec.type) {
		case ApiFilterType::TEXT:
		case ApiFilterType::PERIOD: {
			if (value.type().IsIntegral()) {
				// An upstream text field read as an integer column (Chicago community_area):
				// the decimal digits are the text, which assumes the API stores no leading zeros.
				bare = value.ToString();
				return true;
			}
			if (value.type().id() != LogicalTypeId::VARCHAR) {
				return false;
			}
			auto &text = StringValue::Get(value);
			// Blank text is not sent: CSV answers cannot tell an empty string from NULL.
			bool blank = true;
			for (auto c : text) {
				// Control characters never belong in a filter value; refuse instead of guessing.
				if (static_cast<unsigned char>(c) < 0x20 || c == 0x7f) {
					return false;
				}
				blank = blank && c == ' ';
			}
			if (blank) {
				return false;
			}
			bare = text;
			return true;
		}
		case ApiFilterType::INTEGER:
			if (!value.type().IsIntegral()) {
				return false;
			}
			bare = value.ToString();
			return true;
		case ApiFilterType::DATE: {
			if (value.type().id() != LogicalTypeId::DATE) {
				return false;
			}
			auto date = value.GetValue<date_t>();
			if (!date.IsFinite()) {
				return false;
			}
			int32_t year, month, day;
			Date::Convert(date, year, month, day);
			if (year < 1 || year > 9999) {
				return false;
			}
			bare = StringUtil::Format("%04d-%02d-%02d", year, month, day);
			return true;
		}
		case ApiFilterType::TIMESTAMP: {
			if (value.type().id() != LogicalTypeId::TIMESTAMP) {
				return false;
			}
			auto timestamp = value.GetValue<timestamp_t>();
			if (!timestamp.IsFinite()) {
				return false;
			}
			date_t date;
			dtime_t time;
			Timestamp::Convert(timestamp, date, time);
			int32_t year, month, day, hour, minute, second, micros;
			Date::Convert(date, year, month, day);
			Time::Convert(time, hour, minute, second, micros);
			// Socrata floating timestamps keep milliseconds. A bound with more precision
			// would be rounded, and rounding an upper bound down drops rows.
			if (year < 1 || year > 9999 || micros % 1000 != 0) {
				return false;
			}
			bare = StringUtil::Format("%04d-%02d-%02dT%02d:%02d:%02d.%03d", year, month, day, hour, minute, second,
			                          micros / 1000);
			return true;
		}
		default:
			return false;
		}
	}

	bool Literal(const ApiFilterSpec &spec, const Value &value, string &literal) const override {
		string bare;
		if (!BareValue(spec, value, bare)) {
			return false;
		}
		if (spec.type == ApiFilterType::INTEGER) {
			literal = bare;
		} else {
			literal = "'" + StringUtil::Replace(bare, "'", "''") + "'";
		}
		return true;
	}

	string ListSeparator() const override {
		return ",";
	}

	vector<string> Conditions(const ApiFilterSpec &spec, const ApiPushedFilter &filter) const override {
		vector<string> conditions;
		for (auto &values : filter.value_sets) {
			if (values.empty() || values.size() > API_QUERY_MAX_IN_LIST) {
				continue;
			}
			vector<string> literals;
			for (auto &value : values) {
				string literal;
				if (!Literal(spec, value, literal)) {
					literals.clear();
					break;
				}
				literals.push_back(std::move(literal));
			}
			if (literals.empty()) {
				continue;
			}
			if (literals.size() == 1) {
				conditions.push_back(spec.param + " = " + literals[0]);
			} else {
				conditions.push_back(spec.param + " IN (" + StringUtil::Join(literals, ", ") + ")");
			}
		}
		const bool ordered = spec.type != ApiFilterType::TEXT && spec.type != ApiFilterType::PERIOD;
		string literal;
		if (ordered && !filter.lower.IsNull() && Literal(spec, filter.lower, literal)) {
			conditions.push_back(spec.param + (filter.lower_inclusive ? " >= " : " > ") + literal);
		}
		if (ordered && !filter.upper.IsNull() && Literal(spec, filter.upper, literal)) {
			conditions.push_back(spec.param + (filter.upper_inclusive ? " <= " : " < ") + literal);
		}
		if (filter.is_null) {
			conditions.push_back(spec.param + " IS NULL");
		}
		if (filter.is_not_null) {
			conditions.push_back(spec.param + " IS NOT NULL");
		}
		return conditions;
	}

	string Join(const vector<string> &conditions) const override {
		return StringUtil::Join(conditions, " AND ");
	}

	bool IsNullTest(const string &condition) const override {
		return StringUtil::EndsWith(condition, " IS NULL") || StringUtil::EndsWith(condition, " IS NOT NULL");
	}

	string Tautology() const override {
		return "1=1";
	}

	string PageParameters(idx_t limit, idx_t offset) const override {
		return "$limit=" + to_string(limit) + "&$offset=" + to_string(offset);
	}

	string DefaultOrder(const string &url) const override {
		return StringUtil::Contains(url, "$order=") ? string() : string("$order=:id");
	}

	vector<string> ReservedParameters() const override {
		return {"$limit", "$offset"};
	}

	vector<string> RequiredParameters() const override {
		return {};
	}

	idx_t DefaultPageSize() const override {
		return API_QUERY_MAX_PAGE_SIZE;
	}
};

//! OData $filter (OpenFEMA, CBS StatLine, Statistics Netherlands, BCB): `col eq 'x'`,
//! `col in ('a','b')` (v4; v3 services get an `or` chain), `col ge 2012-01-01T00:00:00Z`,
//! `col eq null`, joined with lowercase `and`. Text is quoted with `'` doubled; integers are
//! bare; dates and timestamps are bare ISO literals in UTC (v4) or `datetime'...'` (v3).
//! Text ranges are not sent: collation differs between services and DuckDB.
class ODataTranslator : public ApiDialectTranslator {
public:
	explicit ODataTranslator(bool in_lists) : in_lists(in_lists) {
	}

	string Name() const override {
		return "odata";
	}
	bool SupportsWhere() const override {
		return true;
	}

	bool BareValue(const ApiFilterSpec &spec, const Value &value, string &bare) const override {
		if (value.IsNull()) {
			return false;
		}
		switch (spec.type) {
		case ApiFilterType::TEXT:
		case ApiFilterType::PERIOD: {
			if (value.type().IsIntegral()) {
				// An upstream text field read as an integer column: the decimal digits are the
				// text, which assumes the API stores no leading zeros.
				bare = value.ToString();
				return true;
			}
			if (value.type().id() != LogicalTypeId::VARCHAR) {
				return false;
			}
			auto &text = StringValue::Get(value);
			bool blank = true;
			for (auto c : text) {
				if (static_cast<unsigned char>(c) < 0x20 || c == 0x7f) {
					return false;
				}
				blank = blank && c == ' ';
			}
			if (blank) {
				// Blank text is not sent: CSV answers cannot tell an empty string from NULL.
				return false;
			}
			bare = text;
			return true;
		}
		case ApiFilterType::INTEGER:
			if (!value.type().IsIntegral()) {
				return false;
			}
			bare = value.ToString();
			return true;
		case ApiFilterType::DATE: {
			if (value.type().id() != LogicalTypeId::DATE) {
				return false;
			}
			auto date = value.GetValue<date_t>();
			if (!date.IsFinite()) {
				return false;
			}
			int32_t year, month, day;
			Date::Convert(date, year, month, day);
			if (year < 1 || year > 9999) {
				return false;
			}
			bare = StringUtil::Format("%04d-%02d-%02d", year, month, day);
			return true;
		}
		case ApiFilterType::TIMESTAMP: {
			if (value.type().id() != LogicalTypeId::TIMESTAMP) {
				return false;
			}
			auto timestamp = value.GetValue<timestamp_t>();
			if (!timestamp.IsFinite()) {
				return false;
			}
			date_t date;
			dtime_t time;
			Timestamp::Convert(timestamp, date, time);
			int32_t year, month, day, hour, minute, second, micros;
			Date::Convert(date, year, month, day);
			Time::Convert(time, hour, minute, second, micros);
			// Services keep milliseconds at most. A finer bound would be rounded, and
			// rounding an upper bound down drops rows.
			if (year < 1 || year > 9999 || micros % 1000 != 0) {
				return false;
			}
			bare = StringUtil::Format("%04d-%02d-%02dT%02d:%02d:%02d", year, month, day, hour, minute, second);
			if (micros != 0) {
				bare += StringUtil::Format(".%03d", micros / 1000);
			}
			return true;
		}
		default:
			return false;
		}
	}

	bool Literal(const ApiFilterSpec &spec, const Value &value, string &literal) const override {
		string bare;
		if (!BareValue(spec, value, bare)) {
			return false;
		}
		switch (spec.type) {
		case ApiFilterType::INTEGER:
			literal = bare;
			return true;
		case ApiFilterType::DATE:
			// v4: `2012-01-01`; v3 has no date literal, so the day starts at midnight.
			literal = in_lists ? bare : "datetime'" + bare + "T00:00:00'";
			return true;
		case ApiFilterType::TIMESTAMP:
			// Facade timestamps are UTC wall-clock values; v4 literals need the Z.
			literal = in_lists ? bare + "Z" : "datetime'" + bare + "'";
			return true;
		default:
			literal = "'" + StringUtil::Replace(bare, "'", "''") + "'";
			return true;
		}
	}

	string ListSeparator() const override {
		return ",";
	}

	vector<string> Conditions(const ApiFilterSpec &spec, const ApiPushedFilter &filter) const override {
		vector<string> conditions;
		for (auto &values : filter.value_sets) {
			if (values.empty() || values.size() > API_QUERY_MAX_IN_LIST) {
				continue;
			}
			vector<string> literals;
			for (auto &value : values) {
				string literal;
				if (!Literal(spec, value, literal)) {
					literals.clear();
					break;
				}
				literals.push_back(std::move(literal));
			}
			if (literals.empty()) {
				continue;
			}
			if (literals.size() == 1) {
				conditions.push_back(spec.param + " eq " + literals[0]);
			} else if (in_lists) {
				conditions.push_back(spec.param + " in (" + StringUtil::Join(literals, ",") + ")");
			} else {
				vector<string> alternatives;
				for (auto &literal : literals) {
					alternatives.push_back(spec.param + " eq " + literal);
				}
				conditions.push_back("(" + StringUtil::Join(alternatives, " or ") + ")");
			}
		}
		const bool ordered = spec.type != ApiFilterType::TEXT && spec.type != ApiFilterType::PERIOD;
		string literal;
		if (ordered && !filter.lower.IsNull() && Literal(spec, filter.lower, literal)) {
			conditions.push_back(spec.param + (filter.lower_inclusive ? " ge " : " gt ") + literal);
		}
		if (ordered && !filter.upper.IsNull() && Literal(spec, filter.upper, literal)) {
			conditions.push_back(spec.param + (filter.upper_inclusive ? " le " : " lt ") + literal);
		}
		if (filter.is_null) {
			conditions.push_back(spec.param + " eq null");
		}
		if (filter.is_not_null) {
			conditions.push_back(spec.param + " ne null");
		}
		return conditions;
	}

	string Join(const vector<string> &conditions) const override {
		return StringUtil::Join(conditions, " and ");
	}

	bool IsNullTest(const string &condition) const override {
		return StringUtil::EndsWith(condition, " eq null") || StringUtil::EndsWith(condition, " ne null");
	}

	string Tautology() const override {
		return "true";
	}

	string PageParameters(idx_t limit, idx_t offset) const override {
		return "$top=" + to_string(limit) + "&$skip=" + to_string(offset);
	}

	string DefaultOrder(const string &url) const override {
		// No service-wide row id exists, so the template must carry its own $orderby.
		return string();
	}

	vector<string> ReservedParameters() const override {
		return {"$top", "$skip"};
	}

	vector<string> RequiredParameters() const override {
		return {"$orderby"};
	}

	idx_t DefaultPageSize() const override {
		// OpenFEMA documents a $top cap of 10,000 and CBS StatLine pages at 10,000. A page larger
		// than a service's cap would come back short and be taken for the last one, so the
		// default stays at the documented cap even where a service happens to return more.
		return 10000;
	}

private:
	//! v4 renders IN lists as `col in (...)`; v3 services reject that and get an `or` chain.
	bool in_lists;
};

//! Treasury Fiscal Data (`filter=`): `col:eq:x`, `col:in:(a,b)`, `col:gte:2024-01-01`, joined
//! with `,`. Operators are eq, lt, lte, gt, gte and in; there is no quoting, no `ne` and no
//! NULL test (CSV answers spell NULL as the text `null` anyway), so IS [NOT] NULL stays in
//! DuckDB. Text is sent only when it is letters, digits, space, `-_.'`: `,` splits filters,
//! `:` splits the operator, and the service decodes `&`, `(` and `)` once too often, so those
//! values would match nothing. Integers are bare; dates are YYYY-MM-DD. Text ranges are not
//! sent: collation differs between the service and DuckDB.
class FiscalDataTranslator : public ApiDialectTranslator {
public:
	string Name() const override {
		return "fiscaldata";
	}
	bool SupportsWhere() const override {
		return true;
	}

	bool BareValue(const ApiFilterSpec &spec, const Value &value, string &bare) const override {
		if (value.IsNull()) {
			return false;
		}
		switch (spec.type) {
		case ApiFilterType::TEXT: {
			if (value.type().IsIntegral()) {
				// An upstream text field read as an integer column: the decimal digits are the
				// text, which assumes the API stores no leading zeros.
				bare = value.ToString();
				return true;
			}
			if (value.type().id() != LogicalTypeId::VARCHAR) {
				return false;
			}
			auto &text = StringValue::Get(value);
			bool blank = true;
			for (auto c : text) {
				if (!IsSafeTextCharacter(c)) {
					return false;
				}
				blank = blank && c == ' ';
			}
			if (blank) {
				// Blank text is not sent: CSV answers cannot tell an empty string from NULL.
				return false;
			}
			bare = text;
			return true;
		}
		case ApiFilterType::INTEGER:
			if (!value.type().IsIntegral()) {
				return false;
			}
			bare = value.ToString();
			return true;
		case ApiFilterType::DATE: {
			if (value.type().id() != LogicalTypeId::DATE) {
				return false;
			}
			auto date = value.GetValue<date_t>();
			if (!date.IsFinite()) {
				return false;
			}
			int32_t year, month, day;
			Date::Convert(date, year, month, day);
			if (year < 1 || year > 9999) {
				return false;
			}
			bare = StringUtil::Format("%04d-%02d-%02d", year, month, day);
			return true;
		}
		default:
			// Fiscal Data types are STRING, NUMBER, INTEGER and DATE; nothing to send a
			// timestamp or period as.
			return false;
		}
	}

	bool Literal(const ApiFilterSpec &spec, const Value &value, string &literal) const override {
		// No quoting in this grammar: the literal is the bare value.
		return BareValue(spec, value, literal);
	}

	string ListSeparator() const override {
		return ",";
	}

	vector<string> Conditions(const ApiFilterSpec &spec, const ApiPushedFilter &filter) const override {
		vector<string> conditions;
		for (auto &values : filter.value_sets) {
			if (values.empty() || values.size() > API_QUERY_MAX_IN_LIST) {
				continue;
			}
			vector<string> literals;
			for (auto &value : values) {
				string literal;
				if (!Literal(spec, value, literal)) {
					literals.clear();
					break;
				}
				literals.push_back(std::move(literal));
			}
			if (literals.empty()) {
				continue;
			}
			if (literals.size() == 1) {
				conditions.push_back(spec.param + ":eq:" + literals[0]);
			} else {
				conditions.push_back(spec.param + ":in:(" + StringUtil::Join(literals, ",") + ")");
			}
		}
		const bool ordered = spec.type == ApiFilterType::INTEGER || spec.type == ApiFilterType::DATE;
		string literal;
		if (ordered && !filter.lower.IsNull() && Literal(spec, filter.lower, literal)) {
			conditions.push_back(spec.param + (filter.lower_inclusive ? ":gte:" : ":gt:") + literal);
		}
		if (ordered && !filter.upper.IsNull() && Literal(spec, filter.upper, literal)) {
			conditions.push_back(spec.param + (filter.upper_inclusive ? ":lte:" : ":lt:") + literal);
		}
		return conditions;
	}

	string Join(const vector<string> &conditions) const override {
		return StringUtil::Join(conditions, ",");
	}

	bool IsNullTest(const string &condition) const override {
		// Never rendered; see the class comment.
		return false;
	}

	string Tautology() const override {
		// Every Fiscal Data dataset carries record_date. An empty filter item (`a,`) returns
		// an empty body, so a {where} inside a larger filter value needs a real condition.
		return "record_date:gte:0001-01-01";
	}

	string PageParameters(idx_t limit, idx_t offset) const override {
		// Page numbers start at 1; the reader always asks for whole pages, so offset is a
		// multiple of limit.
		return "page%5Bsize%5D=" + to_string(limit) + "&page%5Bnumber%5D=" + to_string(offset / limit + 1);
	}

	string DefaultOrder(const string &url) const override {
		// Datasets differ in their key columns, so the template must carry its own sort=.
		return string();
	}

	vector<string> ReservedParameters() const override {
		return {"page%5Bsize%5D", "page%5Bnumber%5D", "page[size]", "page[number]"};
	}

	vector<string> RequiredParameters() const override {
		return {"sort"};
	}

	idx_t DefaultPageSize() const override {
		// The documented page[size] cap; 10,001 is HTTP 404.
		return 10000;
	}

	bool NotFoundEndsPaging() const override {
		// A page past the last row is HTTP 404 Not Found, so a result that fills its last
		// page exactly ends with one.
		return true;
	}

private:
	static bool IsSafeTextCharacter(char c) {
		return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == ' ' || c == '-' ||
		       c == '_' || c == '.' || c == '\'';
	}
};

//! PxWeb API v2 CSV selection (SSB, SCB, StatFin, CSB, Hagstofa, Statistics Estonia ...):
//! `valueCodes[Region]={Region}&valueCodes[Tid]={Tid}` where each variable is a comma list of
//! value codes (no quoting: codes are plain identifiers; `*` selects everything). Every query
//! dimension has one variable. The answer is one CSV, not pages, and the server refuses a
//! selection above its cell cap (SSB 800k, SCB 150k), so the reader resolves the pushed filters
//! against the table metadata into exact code lists and splits the largest dimension until
//! every request fits `page_size` cells. A code the metadata does not know is dropped (the API
//! answers 400 `Non-existent value` instead of an empty result), and a filter that leaves no
//! code sends no request at all. Text ranges are compared on the metadata's ordered code list,
//! so `Tid BETWEEN '2024K1' AND '2024K4'` works for period codes whose text order is the time
//! order (which SSB/SCB codes follow). Cells with `..`, `.`, `:` or `-` read as NULL.
class PxWebTranslator : public ApiDialectTranslator {
public:
	string Name() const override {
		return "pxweb";
	}
	bool SupportsWhere() const override {
		return false;
	}
	bool SupportsBounds() const override {
		return false;
	}
	bool SupportsSchemaSniff() const override {
		// A sample would need a selection; the registry declares api.columns instead.
		return false;
	}

	bool BareValue(const ApiFilterSpec &spec, const Value &value, string &bare) const override {
		if (value.IsNull()) {
			return false;
		}
		string text;
		if (value.type().id() == LogicalTypeId::VARCHAR) {
			text = StringValue::Get(value);
		} else if (value.type().IsIntegral() && (spec.type == ApiFilterType::TEXT ||
		                                         spec.type == ApiFilterType::PERIOD || spec.type == ApiFilterType::INTEGER)) {
			text = value.ToString();
		} else {
			return false;
		}
		if (text.empty()) {
			return false;
		}
		for (auto c : text) {
			// A value code is a token: letters, digits and a few punctuation marks. Anything
			// that could be read as selection syntax (`*`, `,`, `(`, `)`, `[`, `]`) or as a
			// URL delimiter is refused instead of escaped; PxWeb has no quoting.
			const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' ||
			                c == '-' || c == '.' || c == ':' || c == '+' || c == '/' || c == ' ' ||
			                static_cast<unsigned char>(c) >= 0x80;
			if (!ok) {
				return false;
			}
		}
		bare = text;
		return true;
	}

	bool Literal(const ApiFilterSpec &spec, const Value &value, string &literal) const override {
		return BareValue(spec, value, literal);
	}

	string ListSeparator() const override {
		return ",";
	}

	//! Conditions only decide whether a required filter is bounded; the request body is built
	//! by SelectionRequests from the metadata. Rendered as `code=a,b` for the length budget.
	vector<string> Conditions(const ApiFilterSpec &spec, const ApiPushedFilter &filter) const override {
		vector<string> conditions;
		for (auto &values : filter.value_sets) {
			if (values.empty() || values.size() > API_QUERY_MAX_IN_LIST) {
				continue;
			}
			vector<string> codes;
			for (auto &value : values) {
				string code;
				if (!BareValue(spec, value, code)) {
					codes.clear();
					break;
				}
				codes.push_back(std::move(code));
			}
			if (!codes.empty()) {
				conditions.push_back(spec.param + "=" + StringUtil::Join(codes, ","));
			}
		}
		string bound;
		if (!filter.lower.IsNull() && BareValue(spec, filter.lower, bound)) {
			conditions.push_back(spec.param + (filter.lower_inclusive ? ">=" : ">") + bound);
		}
		if (!filter.upper.IsNull() && BareValue(spec, filter.upper, bound)) {
			conditions.push_back(spec.param + (filter.upper_inclusive ? "<=" : "<") + bound);
		}
		// IS [NOT] NULL: dimension codes are never NULL, nothing to send.
		return conditions;
	}

	string Join(const vector<string> &conditions) const override {
		return StringUtil::Join(conditions, "&");
	}

	bool IsNullTest(const string &condition) const override {
		return false;
	}

	string Tautology() const override {
		return "*";
	}

	string PageParameters(idx_t limit, idx_t offset) const override {
		// Not paged; SelectionRequests builds every URL. Never appended.
		return string();
	}

	string DefaultOrder(const string &url) const override {
		return string();
	}

	vector<string> ReservedParameters() const override {
		return {};
	}

	vector<string> RequiredParameters() const override {
		return {"outputFormat", "outputFormatParams"};
	}

	//! Cells per request. 50,000 stays well under every known host's maxDataCells (SSB 800,000,
	//! SCB 150,000, StatFin 120,000), so a selection is split only when it is really wide.
	idx_t DefaultPageSize() const override {
		return API_QUERY_MAX_PAGE_SIZE;
	}

	void CheckTemplate(const string &url, const string &ref) const override {
		if (!StringUtil::Contains(url, "/data?") && !StringUtil::Contains(url, "/data&")) {
			throw InvalidInputException("open_data_duck: %s pxweb template must be a /tables/<id>/data URL", ref);
		}
		if (!StringUtil::Contains(StringUtil::Lower(url), "outputformat=csv")) {
			throw InvalidInputException("open_data_duck: %s pxweb template must set outputFormat=csv", ref);
		}
		if (!StringUtil::Contains(url, "UseCodes")) {
			throw InvalidInputException("open_data_duck: %s pxweb template must set outputFormatParams=UseCodes so "
			                            "that the facade shows the codes the filters select",
			                            ref);
		}
	}

	bool IsNullToken(const string &text) const override {
		return text == ".." || text == "." || text == ":" || text == "-" || text == "...";
	}

	bool SelectionRequests(ClientContext &context, const ApiQueryBindData &bind_data,
	                       vector<string> &urls) const override;
};

struct PxWebDimension {
	string code;
	//! Value codes in the metadata's order.
	vector<string> codes;
};

//! The query dimensions of a PxWeb table from `<data url path>/metadata?lang=..&outputFormat=json-stat2`
//! (JSON-stat 2: `dimension.<code>.category.index` is code -> position). Cached per table URL
//! and process: metadata changes when a table gets a new period, which the next session sees.
static vector<PxWebDimension> PxWebTableDimensions(ClientContext &context, const string &metadata_url) {
	static std::mutex cache_lock;
	static unordered_map<string, vector<PxWebDimension>> cache;
	{
		std::lock_guard<std::mutex> guard(cache_lock);
		auto cached = cache.find(metadata_url);
		if (cached != cache.end()) {
			return cached->second;
		}
	}
	// No Accept header: SCB answers 404 to Accept: text/csv on the metadata route.
	auto body = HttpRequestBody(context, "PxWeb metadata", metadata_url);
	if (body.size() >= 3 && static_cast<unsigned char>(body[0]) == 0xEF &&
	    static_cast<unsigned char>(body[1]) == 0xBB && static_cast<unsigned char>(body[2]) == 0xBF) {
		body.erase(0, 3);
	}
	JSONParseError error;
	auto document = JSONDocument::TryParse(body.c_str(), body.size(), error);
	if (!document || !document->GetRoot().IsObject()) {
		throw IOException("open_data_duck: PxWeb metadata at '%s' is not a JSON object", metadata_url);
	}
	auto root = document->GetRoot();
	vector<string> order = JsonStringArray(root, "id");
	auto dimensions = root.GetMember("dimension");
	if (order.empty() || !dimensions.IsValid() || !dimensions.IsObject()) {
		throw IOException("open_data_duck: PxWeb metadata at '%s' has no JSON-stat dimension list", metadata_url);
	}
	vector<PxWebDimension> result;
	for (auto &code : order) {
		auto dimension = dimensions.GetMember(code);
		if (!dimension.IsValid() || !dimension.IsObject()) {
			throw IOException("open_data_duck: PxWeb metadata at '%s' lists dimension '%s' without a definition",
			                  metadata_url, code);
		}
		auto category = dimension.GetMember("category");
		auto index = category.IsValid() && category.IsObject() ? category.GetMember("index") : JSONValue();
		PxWebDimension entry;
		entry.code = code;
		if (index.IsValid() && index.IsObject()) {
			vector<std::pair<int64_t, string>> positions;
			index.IterateObject([&](const string &value_code, JSONValue position) {
				int64_t at = positions.size();
				if (position.IsValid() && position.GetType() == JSONValueType::SIGNED_INTEGER) {
					at = position.GetSignedInteger();
				} else if (position.IsValid() && position.GetType() == JSONValueType::UNSIGNED_INTEGER) {
					at = int64_t(position.GetUnsignedInteger());
				}
				positions.emplace_back(at, value_code);
			});
			std::sort(positions.begin(), positions.end());
			for (auto &position : positions) {
				entry.codes.push_back(position.second);
			}
		} else if (index.IsValid() && index.IsArray()) {
			index.IterateArray([&](JSONValue item) {
				if (item.IsString()) {
					entry.codes.push_back(item.GetString());
				}
			});
		}
		if (entry.codes.empty()) {
			throw IOException("open_data_duck: PxWeb metadata at '%s' lists no values for dimension '%s'",
			                  metadata_url, code);
		}
		result.push_back(std::move(entry));
	}
	std::lock_guard<std::mutex> guard(cache_lock);
	cache[metadata_url] = result;
	return result;
}

//! `<scheme://host/.../tables/<id>/metadata?lang=..&outputFormat=json-stat2` for a data URL template.
static string PxWebMetadataUrl(const string &url_template) {
	auto question = url_template.find('?');
	auto path = question == string::npos ? url_template : url_template.substr(0, question);
	if (!StringUtil::EndsWith(path, "/data")) {
		throw InvalidInputException("open_data_duck: pxweb template path must end in /data: %s", path);
	}
	string lang;
	if (question != string::npos) {
		for (auto &part : StringUtil::Split(url_template.substr(question + 1), '&')) {
			if (StringUtil::StartsWith(part, "lang=")) {
				lang = part;
			}
		}
	}
	auto metadata = path.substr(0, path.size() - 5) + "/metadata?";
	if (!lang.empty()) {
		metadata += lang + "&";
	}
	return metadata + "outputFormat=json-stat2";
}

//! Whether a `>`, `>=`, `<`, `<=` bound on a text code is sent: only for codes that sort as text
//! the way the metadata orders them (period codes), never for region codes where '0' < '03'.
static bool PxWebCodesSortAsText(const vector<string> &codes) {
	for (idx_t i = 1; i < codes.size(); i++) {
		if (!(codes[i - 1] < codes[i])) {
			return false;
		}
	}
	return true;
}

//! SDMX 2.1 REST (Eurostat, ECB, OECD, ABS, IMF, UNICEF, ICES, DST, UNHCR): the filter is the
//! positional series key `/data/<flow>/<dim1>.<dim2>.<dim3>?startPeriod=&endPeriod=`, so there is
//! no {where}; the template puts one `{dim}` per key slot and `{time_period:min}`/`{time_period:max}`
//! on the period range. `IN` renders as `A+B`; an absent optional dimension renders its `default`
//! verbatim (usually `` or `*`, the two wildcard spellings providers disagree on) and an absent
//! range bound drops its query parameter. Codes are sent only when they are plain SDMX ids
//! (letters, digits, `_`, `-`, `@`): anything else would change the key grammar and stays in DuckDB.
//! The answer is one SDMX-CSV document (no paging); its header carries provider labels such as
//! `LAST UPDATE`, so declared api.columns map by position. HTTP 404 means no observations.
class SdmxTranslator : public ApiDialectTranslator {
public:
	string Name() const override {
		return "sdmx";
	}
	bool SupportsWhere() const override {
		return false;
	}

	static bool IsSdmxIdCharacter(char c) {
		return StringUtil::CharacterIsAlphaNumeric(c) || c == '_' || c == '-' || c == '@';
	}

	bool BareValue(const ApiFilterSpec &spec, const Value &value, string &bare) const override {
		if (value.IsNull()) {
			return false;
		}
		switch (spec.type) {
		case ApiFilterType::TEXT:
		case ApiFilterType::PERIOD: {
			if (value.type().IsIntegral()) {
				// A code list of plain integers (ABS, DST) read as an integer column.
				bare = value.ToString();
				return true;
			}
			if (value.type().id() != LogicalTypeId::VARCHAR) {
				return false;
			}
			auto &text = StringValue::Get(value);
			if (text.empty()) {
				// An empty code would read as the wildcard slot and widen the key silently.
				return false;
			}
			for (auto c : text) {
				if (!IsSdmxIdCharacter(c)) {
					return false;
				}
			}
			bare = text;
			return true;
		}
		case ApiFilterType::INTEGER:
			if (!value.type().IsIntegral()) {
				return false;
			}
			bare = value.ToString();
			return true;
		case ApiFilterType::DATE: {
			if (value.type().id() != LogicalTypeId::DATE) {
				return false;
			}
			auto date = value.GetValue<date_t>();
			if (!date.IsFinite()) {
				return false;
			}
			int32_t year, month, day;
			Date::Convert(date, year, month, day);
			if (year < 1 || year > 9999) {
				return false;
			}
			bare = StringUtil::Format("%04d-%02d-%02d", year, month, day);
			return true;
		}
		default:
			// SDMX time periods are dates or period ids, never timestamps.
			return false;
		}
	}

	bool Literal(const ApiFilterSpec &spec, const Value &value, string &literal) const override {
		// The key has no quoting; a literal is the bare code.
		return BareValue(spec, value, literal);
	}

	string ListSeparator() const override {
		return "+";
	}

	vector<string> Conditions(const ApiFilterSpec &spec, const ApiPushedFilter &filter) const override {
		// Nothing is rendered as a predicate; the key slots and period range carry the filter.
		return {};
	}

	string Join(const vector<string> &conditions) const override {
		return string();
	}

	bool IsNullTest(const string &condition) const override {
		return false;
	}

	string Tautology() const override {
		return string();
	}

	string PageParameters(idx_t limit, idx_t offset) const override {
		return string();
	}

	string DefaultOrder(const string &url) const override {
		return string();
	}

	vector<string> ReservedParameters() const override {
		return {};
	}

	vector<string> RequiredParameters() const override {
		return {};
	}

	idx_t DefaultPageSize() const override {
		return API_QUERY_MAX_PAGE_SIZE;
	}

	bool Paged() const override {
		return false;
	}

	bool NotFoundIsEmpty() const override {
		return true;
	}

	string AcceptHeader() const override {
		// Eurostat answers 406 to a bare text/csv; ECB and OECD accept either.
		return "application/vnd.sdmx.data+csv;version=1.0.0, text/csv;q=0.9, */*;q=0.1";
	}

	bool SupportsSchemaSniff() const override {
		// The header carries provider labels (`LAST UPDATE`), not facade names; api.columns is declared.
		return false;
	}

	bool PositionalColumns() const override {
		return true;
	}

	bool RenderDefault(const ApiFilterSpec &spec, const Value &typed_default, string &rendered) const override {
		// The default is key text: `` or `*` for every value, one code, or a `+` list. It comes
		// from the registry, not the user, so it is sent as written apart from URL encoding.
		if (typed_default.type().id() != LogicalTypeId::VARCHAR) {
			return ApiDialectTranslator::RenderDefault(spec, typed_default, rendered);
		}
		auto &text = StringValue::Get(typed_default);
		if (text.empty() || text == "*") {
			rendered = text;
			return true;
		}
		vector<string> codes;
		for (auto &code : StringUtil::Split(text, '+')) {
			codes.push_back(StringUtil::URLEncode(code));
		}
		rendered = StringUtil::Join(codes, "+");
		return true;
	}
};

//! The translator for a dialect name. Dialects in the registry enum without a translator
//! yet are refused at bind time with the follow-up issue that adds them.
static const ApiDialectTranslator &GetApiDialectTranslator(const string &dialect, const string &version) {
	static const SocrataTranslator socrata;
	static const ODataTranslator odata_v4(true);
	static const ODataTranslator odata_v3(false);
	static const FiscalDataTranslator fiscaldata;
	static const PxWebTranslator pxweb;
	static const SdmxTranslator sdmx;
	if (dialect == "socrata") {
		return socrata;
	}
	if (dialect == "fiscaldata") {
		return fiscaldata;
	}
	if (dialect == "pxweb") {
		return pxweb;
	}
	if (dialect == "sdmx") {
		return sdmx;
	}
	if (dialect == "odata") {
		if (version.empty() || version == "v4") {
			return odata_v4;
		}
		if (version == "v3") {
			return odata_v3;
		}
		throw InvalidInputException("open_data_duck: open_data_api_query() odata version '%s' is not v3 or v4",
		                            version);
	}
	throw InvalidInputException("open_data_duck: open_data_api_query() unknown dialect '%s'", dialect);
}

static ApiFilterType ParseApiFilterType(const string &column, const string &type) {
	if (type == "text") {
		return ApiFilterType::TEXT;
	}
	if (type == "integer") {
		return ApiFilterType::INTEGER;
	}
	if (type == "date") {
		return ApiFilterType::DATE;
	}
	if (type == "timestamp") {
		return ApiFilterType::TIMESTAMP;
	}
	if (type == "period") {
		return ApiFilterType::PERIOD;
	}
	throw InvalidInputException("open_data_duck: api filter '%s' has unknown type '%s'", column, type);
}

//! The facade column types a filter type may be pushed for. Anything else is a registry error.
static bool ApiFilterTypeMatchesColumn(ApiFilterType type, const LogicalType &column_type) {
	switch (type) {
	case ApiFilterType::TEXT:
	case ApiFilterType::PERIOD:
		// Integer columns may carry an upstream text field; only = and IN are sent for text.
		return column_type.id() == LogicalTypeId::VARCHAR || column_type.IsIntegral();
	case ApiFilterType::INTEGER:
		return column_type.IsIntegral();
	case ApiFilterType::DATE:
		return column_type.id() == LogicalTypeId::DATE;
	case ApiFilterType::TIMESTAMP:
		return column_type.id() == LogicalTypeId::TIMESTAMP;
	default:
		return false;
	}
}

struct ApiPlaceholder {
	//! Text between the braces, e.g. `where`, `year`, `date:min`.
	string name;
	string column;
	//! "", "min" or "max".
	string bound;
};

//! `{...}` variables in a URL template, in order.
static vector<ApiPlaceholder> ApiTemplatePlaceholders(const string &url) {
	vector<ApiPlaceholder> result;
	idx_t position = 0;
	while (true) {
		auto open = url.find('{', position);
		if (open == string::npos) {
			break;
		}
		auto close = url.find('}', open);
		if (close == string::npos) {
			throw InvalidInputException("open_data_duck: open_data_api_query() template has an unclosed '{'");
		}
		ApiPlaceholder placeholder;
		placeholder.name = url.substr(open + 1, close - open - 1);
		auto colon = placeholder.name.find(':');
		placeholder.column = colon == string::npos ? placeholder.name : placeholder.name.substr(0, colon);
		placeholder.bound = colon == string::npos ? string() : placeholder.name.substr(colon + 1);
		result.push_back(std::move(placeholder));
		position = close + 1;
	}
	return result;
}

//! Whether the template has a `{name}` variable.
static bool ApiTemplateUsesVariable(const string &url, const string &name) {
	return StringUtil::Contains(url, "{" + name + "}");
}

struct ApiQueryBindData : public TableFunctionData {
	//! URL template with {where}/{col} variables; auth placeholders are already resolved.
	string url_template;
	string dialect;
	//! Dialect option, e.g. odata `v3`/`v4`; empty means the dialect's default.
	string version;
	//! Facade reference for error messages, e.g. odd.chicago.latest.crimes.
	string ref;
	//! WHERE example for the required-filter error, from the table's pushed_filter.narrow.
	string example;
	//! Auth placeholder left in the template when the source key is optional and unset.
	string auth_placeholder;
	//! Rows per request; the registry's page_size or the dialect's default.
	idx_t page_size = 0;
	vector<string> names;
	vector<LogicalType> types;
	vector<ApiFilterSpec> filters;
	//! Facade column index -> index into `filters`, or invalid.
	vector<optional_idx> column_filter;
	//! Per declared filter: what the WHERE clause said about it.
	vector<ApiPushedFilter> pushed;

	unique_ptr<FunctionData> Copy() const override {
		return make_uniq<ApiQueryBindData>(*this);
	}
	bool Equals(const FunctionData &other) const override {
		return false;
	}
};

//===--------------------------------------------------------------------===//
// CSV pages
//===--------------------------------------------------------------------===//

struct ApiCsvCell {
	string text;
	//! Unquoted empty field: the API's NULL.
	bool is_null = false;
};

struct ApiCsvPage {
	vector<string> header;
	vector<vector<ApiCsvCell>> rows;
};

//! RFC 4180 CSV as Socrata writes it: comma separated, `"` quoted with `""` escapes,
//! CRLF or LF line ends, embedded newlines inside quotes. An unquoted empty field is NULL.
static ApiCsvPage ParseApiCsv(const string &body, const string &url) {
	ApiCsvPage page;
	vector<ApiCsvCell> row;
	ApiCsvCell cell;
	bool in_quotes = false;
	bool was_quoted = false;
	bool row_started = false;
	idx_t i = 0;
	if (body.size() >= 3 && static_cast<unsigned char>(body[0]) == 0xEF &&
	    static_cast<unsigned char>(body[1]) == 0xBB && static_cast<unsigned char>(body[2]) == 0xBF) {
		i = 3;
	}
	auto finish_cell = [&]() {
		cell.is_null = !was_quoted && cell.text.empty();
		row.push_back(std::move(cell));
		cell = ApiCsvCell();
		was_quoted = false;
	};
	auto finish_row = [&]() {
		finish_cell();
		if (page.header.empty() && page.rows.empty() && !row.empty() && page.header.size() == 0) {
			for (auto &header_cell : row) {
				page.header.push_back(header_cell.text);
			}
		} else {
			if (row.size() != page.header.size()) {
				throw IOException("open_data_duck: API response for URL '%s' has a row with %llu fields; the header "
				                  "has %llu",
				                  url, (unsigned long long)row.size(), (unsigned long long)page.header.size());
			}
			page.rows.push_back(std::move(row));
		}
		row.clear();
		row_started = false;
	};
	for (; i < body.size(); i++) {
		char c = body[i];
		if (in_quotes) {
			if (c == '"') {
				if (i + 1 < body.size() && body[i + 1] == '"') {
					cell.text.push_back('"');
					i++;
				} else {
					in_quotes = false;
				}
			} else {
				cell.text.push_back(c);
			}
			continue;
		}
		if (c == '"') {
			in_quotes = true;
			was_quoted = true;
			row_started = true;
		} else if (c == ',') {
			finish_cell();
			row_started = true;
		} else if (c == '\r') {
			continue;
		} else if (c == '\n') {
			if (row_started || !cell.text.empty() || !row.empty()) {
				finish_row();
			}
		} else {
			cell.text.push_back(c);
			row_started = true;
		}
	}
	if (in_quotes) {
		throw IOException("open_data_duck: API response for URL '%s' ends inside a quoted field", url);
	}
	if (row_started || !cell.text.empty() || !row.empty()) {
		finish_row();
	}
	return page;
}

//! GET one CSV page through DuckDB's core transport with ODD's User-Agent; no httpfs needed.
//! Throttling (429/503) and gateway errors are retried within the transport's retry budget.
//! With `not_found`, an HTTP 404 sets it and returns an empty body instead of throwing: Fiscal
//! Data answers 404 for a page past the end of the result.
//! For dialects where 404 means "no observations" (SDMX) the body is empty, not an error.
static string ApiGetBody(ClientContext &context, const ApiDialectTranslator &translator, const string &url,
                         bool *not_found = nullptr) {
	auto &transport_manager = DBConfig::GetConfig(context).GetHTTPTransportManager();
	auto session = transport_manager.CreateSession(context, url);
	HTTPHeaders headers;
	headers.Insert("Accept", translator.AcceptHeader());
	headers.Insert("User-Agent", OpenDataDuckUserAgent());
	string body;
	string error;
	bool ok = false;
	HTTPRetryBudget budget(session.Parameters(), HTTPRetryOutcomeOwner::COORDINATOR);
	budget.Run([&]() {
		GetRequestInfo request(url, headers, session.Parameters(), nullptr, nullptr);
		request.try_request = true;
		request.retry_budget = budget;
		auto response = session.Request(request);
		if (!response) {
			error = "no response";
			return HTTPRetryDecision::Failure();
		}
		if (!response->Success()) {
			if (not_found && response->status == HTTPStatusCode::NotFound_404) {
				*not_found = true;
				ok = true;
				return HTTPRetryDecision::Success();
			}
			if (response->status == HTTPStatusCode::NotFound_404 && translator.NotFoundIsEmpty()) {
				body.clear();
				ok = true;
				return HTTPRetryDecision::Success();
			}
			// The transport already retried what is worth retrying.
			error = response->GetError();
			if (!response->body.empty()) {
				JSONParseError parse_error;
				auto document = JSONDocument::TryParse(response->body.c_str(), response->body.size(), parse_error);
				string message;
				if (document && document->GetRoot().IsObject()) {
					// Socrata: {"message": ...}; OpenFEMA: {"error": [{"message": ...}]};
					// OData v4: {"error": {"message": ...}}; ECB: {"detail": ...}.
					message = JsonString(document->GetRoot(), "message");
					auto error_value = document->GetRoot().GetMember("error");
					if (message.empty() && error_value.IsValid() && error_value.IsObject()) {
						message = JsonString(error_value, "message");
					}
					if (message.empty() && error_value.IsValid() && error_value.IsArray()) {
						error_value.IterateArray([&](JSONValue item) {
							if (message.empty() && item.IsObject()) {
								message = JsonString(item, "message");
							}
						});
					}
					if (message.empty()) {
						message = JsonString(document->GetRoot(), "detail");
					}
				} else {
					// Eurostat: an XML SOAP fault with <faultstring>; OECD: one line of plain text.
					auto open = response->body.find("<faultstring>");
					auto close = response->body.find("</faultstring>");
					if (open != string::npos && close != string::npos && close > open) {
						open += strlen("<faultstring>");
						message = response->body.substr(open, close - open);
						message = StringUtil::Replace(message, "&apos;", "'");
						message = StringUtil::Replace(message, "&quot;", "\"");
						message = StringUtil::Replace(message, "&lt;", "<");
						message = StringUtil::Replace(message, "&gt;", ">");
						message = StringUtil::Replace(message, "&amp;", "&");
					} else if (response->body.size() <= 200 && response->body.find('<') == string::npos) {
						message = Stripped(response->body);
					}
				}
				if (!message.empty()) {
					error += ": " + message;
				}
			}
			return HTTPRetryDecision::Failure();
		}
		body = std::move(response->body);
		ok = true;
		return HTTPRetryDecision::Success();
	});
	if (!ok) {
		throw IOException("open_data_duck: API request failed for URL '%s': %s", url, error);
	}
	return body;
}

static bool ApiUrlAllowed(const string &url) {
	// Plain http only for a loopback server, which is how the fake-server tests run.
	return StringUtil::StartsWith(url, "https://") || StringUtil::StartsWith(url, "http://127.0.0.1:");
}

static string ApiAppendParameters(const string &url, const string &parameters) {
	if (parameters.empty()) {
		return url;
	}
	return url + (StringUtil::Contains(url, "?") ? "&" : "?") + parameters;
}

//! Whether the template's query string has a parameter whose whole value is `{name}`, so an
//! unrendered variable can drop the parameter instead of leaving a half-built URL.
static bool ApiWholeParameterPlaceholder(const string &url, const string &name) {
	auto question = url.find('?');
	if (question == string::npos) {
		return false;
	}
	for (auto &part : StringUtil::Split(url.substr(question + 1), '&')) {
		auto equals = part.find('=');
		if (equals != string::npos && part.substr(equals + 1) == "{" + name + "}") {
			return true;
		}
	}
	return false;
}

//! The template with every filter variable rendered. `where` is URL-encoded already.
//! An empty {where} drops the whole `name={where}` parameter; inside a larger value it
//! becomes the dialect's tautology. An optional {col} / {col:min} / {col:max} the query did
//! not set (and that has no default) drops its parameter the same way.
static string ApiRenderTemplate(const ApiQueryBindData &bind_data, const ApiDialectTranslator &translator,
                                const string &where, const unordered_map<string, string> &variables) {
	string url = bind_data.url_template;
	auto question = url.find('?');
	if (question != string::npos) {
		vector<string> kept;
		for (auto &part : StringUtil::Split(url.substr(question + 1), '&')) {
			auto equals = part.find('=');
			auto value = equals == string::npos ? string() : part.substr(equals + 1);
			if (value == "{where}" && where.empty()) {
				continue;
			}
			if (value.size() > 2 && value.front() == '{' && value.back() == '}') {
				auto name = value.substr(1, value.size() - 2);
				bool is_auth = !bind_data.auth_placeholder.empty() && value == bind_data.auth_placeholder;
				if (name != "where" && !is_auth && !variables.count(name)) {
					continue;
				}
			}
			kept.push_back(part);
		}
		url = url.substr(0, question) + (kept.empty() ? string() : "?" + StringUtil::Join(kept, "&"));
	}
	string result;
	idx_t position = 0;
	while (true) {
		auto open = url.find('{', position);
		if (open == string::npos) {
			result += url.substr(position);
			break;
		}
		auto close = url.find('}', open);
		result += url.substr(position, open - position);
		auto name = url.substr(open + 1, close - open - 1);
		if (name == "where") {
			result += where.empty() ? StringUtil::URLEncode(translator.Tautology()) : where;
		} else if (!bind_data.auth_placeholder.empty() && "{" + name + "}" == bind_data.auth_placeholder) {
			result += bind_data.auth_placeholder;
		} else {
			auto entry = variables.find(name);
			if (entry == variables.end()) {
				throw InternalException("open_data_duck: open_data_api_query() variable '%s' was not rendered", name);
			}
			result += entry->second;
		}
		position = close + 1;
	}
	return result;
}

//===--------------------------------------------------------------------===//
// Bind
//===--------------------------------------------------------------------===//

//! Whether `text` is a plain integer without leading zeros or plus sign (codes such as 0110 stay text).
static bool ApiSniffInteger(const string &text) {
	idx_t start = !text.empty() && text[0] == '-' ? 1 : 0;
	if (start >= text.size() || text.size() - start > 18 || (text[start] == '0' && text.size() - start > 1)) {
		return false;
	}
	for (idx_t i = start; i < text.size(); i++) {
		if (!StringUtil::CharacterIsDigit(text[i])) {
			return false;
		}
	}
	return true;
}

static bool ApiSniffDouble(const string &text) {
	if (text.empty() || !(StringUtil::CharacterIsDigit(text[0]) || text[0] == '-')) {
		return false;
	}
	auto dot = text.find('.');
	auto whole = dot == string::npos ? text : text.substr(0, dot);
	if (!ApiSniffInteger(whole) && whole != "-0") {
		return false;
	}
	return Value(text).DefaultTryCastAs(LogicalType::DOUBLE).has_value();
}

static bool ApiSniffTimestamp(const string &text) {
	// ISO dates only: YYYY-MM-DD with an optional time part.
	return text.size() >= 10 && text[4] == '-' && text[7] == '-' &&
	       Value(text).DefaultTryCastAs(LogicalType::TIMESTAMP).has_value();
}

//! Type of one column from a sample, for tables without api.columns: BOOLEAN (true/false),
//! BIGINT, DOUBLE, TIMESTAMP, else VARCHAR. Conservative on purpose: codes with leading zeros
//! and anything ambiguous stay VARCHAR. Declare api.columns for a stable contract.
static LogicalType ApiSniffColumnType(const ApiCsvPage &page, idx_t column) {
	bool any = false;
	bool boolean = true, integer = true, number = true, timestamp = true;
	for (auto &row : page.rows) {
		auto &cell = row[column];
		if (cell.is_null) {
			continue;
		}
		any = true;
		auto lower = StringUtil::Lower(cell.text);
		boolean = boolean && (lower == "true" || lower == "false");
		integer = integer && ApiSniffInteger(cell.text);
		number = number && ApiSniffDouble(cell.text);
		timestamp = timestamp && ApiSniffTimestamp(cell.text);
	}
	if (!any) {
		return LogicalType::VARCHAR;
	}
	if (boolean) {
		return LogicalType::BOOLEAN;
	}
	if (integer) {
		return LogicalType::BIGINT;
	}
	if (number) {
		return LogicalType::DOUBLE;
	}
	if (timestamp) {
		return LogicalType::TIMESTAMP;
	}
	return LogicalType::VARCHAR;
}

static void ApiQueryParseOptions(ClientContext &context, const string &options_json, ApiQueryBindData &result) {
	auto document = JSONDocument::Parse(options_json.c_str(), options_json.size());
	auto root = document->GetRoot();
	if (!root.IsObject()) {
		throw InvalidInputException("open_data_duck: open_data_api_query() api_json must be a JSON object");
	}
	auto api = root.GetMember("api");
	if (!api.IsValid()) {
		api = root;
	}
	if (!api.IsObject()) {
		throw InvalidInputException("open_data_duck: open_data_api_query() api must be a JSON object");
	}
	result.ref = JsonString(root, "ref");
	result.example = JsonString(root, "example");
	result.auth_placeholder = JsonString(root, "auth_placeholder");
	auto page_size = JsonNonNegativeInteger(root, "page_size", 0);
	if (page_size < 0 || idx_t(page_size) > API_QUERY_MAX_PAGE_SIZE) {
		throw InvalidInputException("open_data_duck: open_data_api_query() page_size must be between 1 and %llu",
		                            (unsigned long long)API_QUERY_MAX_PAGE_SIZE);
	}
	// 0: the dialect's default, applied once the translator is known.
	result.page_size = idx_t(page_size);
	result.dialect = JsonString(api, "dialect");
	result.version = JsonString(api, "version");
	if (result.ref.empty()) {
		result.ref = "open_data_api_query()";
	}

	auto filters = api.GetMember("filters");
	if (filters.IsValid() && !filters.IsObject()) {
		throw InvalidInputException("open_data_duck: open_data_api_query() api.filters must be a JSON object");
	}
	if (filters.IsValid()) {
		filters.IterateObject([&](const string &column, JSONValue spec_value) {
			if (!spec_value.IsObject()) {
				throw InvalidInputException("open_data_duck: api filter '%s' must be a JSON object", column);
			}
			ApiFilterSpec spec;
			spec.column = column;
			spec.param = JsonString(spec_value, "param");
			if (spec.param.empty()) {
				spec.param = column;
			}
			if (!IsUnquotedIdentifier(spec.param)) {
				throw InvalidInputException("open_data_duck: api filter '%s' param '%s' must be a plain identifier",
				                            column, spec.param);
			}
			spec.type = ParseApiFilterType(column, JsonString(spec_value, "type"));
			spec.required = JsonBoolean(spec_value, "required");
			auto default_value = spec_value.GetMember("default");
			if (default_value.IsValid() && !default_value.IsNull()) {
				if (!default_value.IsString()) {
					throw InvalidInputException("open_data_duck: api filter '%s' default must be a string", column);
				}
				spec.has_default = true;
				spec.default_value = default_value.GetString();
			}
			result.filters.push_back(std::move(spec));
		});
	}

	// api.columns: ordered [name, type] pairs (the embedded registry sorts object keys, so the
	// generator turns the YAML map into pairs); a JSON object is accepted for direct calls.
	auto add_column = [&](const string &name, const JSONValue &type) {
		if (name.empty() || !type.IsString()) {
			throw InvalidInputException("open_data_duck: api column '%s' type must be a string", name);
		}
		result.names.push_back(name);
		result.types.push_back(TransformStringToLogicalType(type.GetString(), context));
	};
	auto columns = api.GetMember("columns");
	if (columns.IsValid() && columns.IsArray()) {
		columns.IterateArray([&](JSONValue pair) {
			vector<JSONValue> items;
			if (pair.IsArray()) {
				pair.IterateArray([&](JSONValue item) { items.push_back(item); });
			}
			if (items.size() != 2 || !items[0].IsString()) {
				throw InvalidInputException("open_data_duck: open_data_api_query() api.columns entries must be "
				                            "[name, type] pairs");
			}
			add_column(items[0].GetString(), items[1]);
		});
	} else if (columns.IsValid() && columns.IsObject()) {
		columns.IterateObject([&](const string &name, JSONValue type) { add_column(name, type); });
	} else if (columns.IsValid()) {
		throw InvalidInputException("open_data_duck: open_data_api_query() api.columns must be a JSON object");
	}
}

static unique_ptr<FunctionData> ApiQueryBind(ClientContext &context, TableFunctionBindInput &input,
                                             vector<LogicalType> &return_types, vector<Identifier> &names) {
	if (input.inputs.size() < 2 || input.inputs[0].IsNull() || input.inputs[1].IsNull()) {
		throw BinderException("open_data_duck: open_data_api_query(url_template, api_json) requires non-NULL "
		                      "arguments");
	}
	auto result = make_uniq<ApiQueryBindData>();
	result->url_template = Stripped(StringValue::Get(input.inputs[0]));
	if (!ApiUrlAllowed(result->url_template)) {
		throw InvalidInputException("open_data_duck: open_data_api_query() only accepts https:// URL templates");
	}
	ApiQueryParseOptions(context, StringValue::Get(input.inputs[1]), *result);
	auto &translator = GetApiDialectTranslator(result->dialect, result->version);
	if (result->page_size == 0) {
		result->page_size = translator.DefaultPageSize();
	}

	// Every variable must be renderable: {where} for dialects that take a whole predicate,
	// {col}/{col:min}/{col:max} for declared filters. Anything else is a registry error,
	// never a half-built URL.
	for (auto &placeholder : ApiTemplatePlaceholders(result->url_template)) {
		if (placeholder.name == "where") {
			if (!translator.SupportsWhere()) {
				throw InvalidInputException("open_data_duck: %s dialect '%s' has no {where} variable", result->ref,
				                            result->dialect);
			}
			continue;
		}
		if (!result->auth_placeholder.empty() && "{" + placeholder.name + "}" == result->auth_placeholder) {
			continue;
		}
		bool declared = false;
		for (auto &spec : result->filters) {
			declared = declared || spec.column == placeholder.column;
		}
		if (!declared || !(placeholder.bound.empty() || placeholder.bound == "min" || placeholder.bound == "max")) {
			throw InvalidInputException("open_data_duck: %s URL template variable '{%s}' names no declared api filter",
			                            result->ref, placeholder.name);
		}
		if (!placeholder.bound.empty() && !translator.SupportsBounds()) {
			throw InvalidInputException("open_data_duck: %s dialect '%s' has no {%s} variable; use {%s}", result->ref,
			                            result->dialect, placeholder.name, placeholder.column);
		}
	}
	translator.CheckTemplate(result->url_template, result->ref);
	for (auto &parameter : translator.ReservedParameters()) {
		if (StringUtil::Contains(result->url_template, parameter + "=")) {
			throw InvalidInputException("open_data_duck: %s URL template must not set %s; the reader pages itself",
			                            result->ref, parameter);
		}
	}
	for (auto &parameter : translator.RequiredParameters()) {
		if (!StringUtil::Contains(result->url_template, parameter + "=")) {
			throw InvalidInputException("open_data_duck: %s URL template must set %s so that pages neither overlap "
			                            "nor skip rows",
			                            result->ref, parameter);
		}
	}

	if (result->names.empty()) {
		if (!translator.SupportsSchemaSniff()) {
			throw InvalidInputException("open_data_duck: %s dialect '%s' tables must declare api.columns", result->ref,
			                            result->dialect);
		}
		// No api.columns: learn the schema from a small unfiltered sample.
		auto url = ApiRenderTemplate(*result, translator, string(), [&]() {
			unordered_map<string, string> variables;
			for (auto &spec : result->filters) {
				auto value = StringUtil::URLEncode(spec.default_value);
				variables[spec.column] = value;
				variables[spec.column + ":min"] = value;
				variables[spec.column + ":max"] = value;
			}
			return variables;
		}());
		url = ApiAppendParameters(url, translator.PageParameters(API_QUERY_SNIFF_ROWS, 0));
		auto page = ParseApiCsv(ApiGetBody(context, translator, url), url);
		if (page.header.empty()) {
			throw InvalidInputException("open_data_duck: %s schema sample returned no header", result->ref);
		}
		for (idx_t column = 0; column < page.header.size(); column++) {
			result->names.push_back(page.header[column]);
			result->types.push_back(ApiSniffColumnType(page, column));
		}
	}

	result->column_filter.resize(result->names.size());
	for (idx_t index = 0; index < result->filters.size(); index++) {
		auto &spec = result->filters[index];
		bool found = false;
		for (idx_t column = 0; column < result->names.size(); column++) {
			if (result->names[column] != spec.column) {
				continue;
			}
			if (!ApiFilterTypeMatchesColumn(spec.type, result->types[column])) {
				throw InvalidInputException("open_data_duck: %s api filter '%s' does not fit column type %s",
				                            result->ref, spec.column, result->types[column].ToString());
			}
			result->column_filter[column] = index;
			found = true;
		}
		if (!found) {
			throw InvalidInputException("open_data_duck: %s api filter '%s' is not a column of the table", result->ref,
			                            spec.column);
		}
	}
	result->pushed.resize(result->filters.size());
	for (idx_t column = 0; column < result->names.size(); column++) {
		names.emplace_back(result->names[column]);
		return_types.push_back(result->types[column]);
	}
	return std::move(result);
}

//===--------------------------------------------------------------------===//
// Filter collection
//===--------------------------------------------------------------------===//

static void ApiAddBound(ApiPushedFilter &filter, bool is_lower, bool inclusive, const Value &constant) {
	auto &target = is_lower ? filter.lower : filter.upper;
	auto &target_inclusive = is_lower ? filter.lower_inclusive : filter.upper_inclusive;
	if (target.IsNull()) {
		target = constant;
		target_inclusive = inclusive;
		return;
	}
	const bool tighter = is_lower ? constant > target : constant < target;
	if (tighter || (constant == target && !inclusive)) {
		target = constant;
		target_inclusive = inclusive;
	}
}

static void ApiAddComparison(ApiQueryBindData &bind_data, idx_t column, ExpressionType comparison,
                             const Value &constant) {
	if (!bind_data.column_filter[column].IsValid() || constant.IsNull() ||
	    constant.type() != bind_data.types[column]) {
		return;
	}
	auto &filter = bind_data.pushed[bind_data.column_filter[column].GetIndex()];
	switch (comparison) {
	case ExpressionType::COMPARE_EQUAL:
		filter.value_sets.push_back({constant});
		break;
	case ExpressionType::COMPARE_GREATERTHANOREQUALTO:
		ApiAddBound(filter, true, true, constant);
		break;
	case ExpressionType::COMPARE_GREATERTHAN:
		ApiAddBound(filter, true, false, constant);
		break;
	case ExpressionType::COMPARE_LESSTHANOREQUALTO:
		ApiAddBound(filter, false, true, constant);
		break;
	case ExpressionType::COMPARE_LESSTHAN:
		ApiAddBound(filter, false, false, constant);
		break;
	default:
		// <>, IS DISTINCT FROM, ... stay in DuckDB.
		break;
	}
}

//! Collect the parts of one filter that may be sent. OR, LIKE, <>, functions and casts on the
//! column are not recognized and stay in DuckDB.
static void ApiCollectFilter(ClientContext &context, const LogicalGet &get, const Expression &expr,
                             ApiQueryBindData &bind_data) {
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_CONJUNCTION &&
	    expr.GetExpressionType() == ExpressionType::CONJUNCTION_AND) {
		for (auto &child : expr.Cast<BoundConjunctionExpression>().GetChildren()) {
			ApiCollectFilter(context, get, *child, bind_data);
		}
		return;
	}
	if (expr.GetExpressionClass() == ExpressionClass::BOUND_OPERATOR) {
		auto &children = expr.Cast<BoundOperatorExpression>().GetChildren();
		if (children.empty()) {
			return;
		}
		auto column = PushdownFilterColumn(get, *children[0]);
		if (!column.IsValid() || !bind_data.column_filter[column.GetIndex()].IsValid()) {
			return;
		}
		auto &filter = bind_data.pushed[bind_data.column_filter[column.GetIndex()].GetIndex()];
		if (expr.GetExpressionType() == ExpressionType::OPERATOR_IS_NULL) {
			filter.is_null = true;
		} else if (expr.GetExpressionType() == ExpressionType::OPERATOR_IS_NOT_NULL) {
			filter.is_not_null = true;
		} else if (expr.GetExpressionType() == ExpressionType::COMPARE_IN) {
			vector<Value> values;
			for (idx_t i = 1; i < children.size(); i++) {
				Value constant;
				if (!PushdownFoldConstant(context, *children[i], constant) ||
				    constant.type() != bind_data.types[column.GetIndex()]) {
					return;
				}
				values.push_back(std::move(constant));
			}
			if (!values.empty()) {
				filter.value_sets.push_back(std::move(values));
			}
		}
		return;
	}
	if (expr.GetExpressionClass() != ExpressionClass::BOUND_FUNCTION) {
		return;
	}
	auto &function = expr.Cast<BoundFunctionExpression>();
	Value constant;
	if (expr.GetExpressionType() == ExpressionType::COMPARE_BETWEEN) {
		if (!BoundBetweenExpression::HasValidBindData(function)) {
			return;
		}
		auto column = PushdownFilterColumn(get, BoundBetweenExpression::Input(function));
		if (!column.IsValid()) {
			return;
		}
		if (PushdownFoldConstant(context, BoundBetweenExpression::LowerBound(function), constant)) {
			ApiAddComparison(bind_data, column.GetIndex(), BoundBetweenExpression::LowerComparisonType(function),
			                 constant);
		}
		if (PushdownFoldConstant(context, BoundBetweenExpression::UpperBound(function), constant)) {
			ApiAddComparison(bind_data, column.GetIndex(), BoundBetweenExpression::UpperComparisonType(function),
			                 constant);
		}
		return;
	}
	if (!BoundComparisonExpression::IsComparison(expr)) {
		return;
	}
	auto &left = BoundComparisonExpression::Left(function);
	auto &right = BoundComparisonExpression::Right(function);
	auto column = PushdownFilterColumn(get, left);
	if (column.IsValid()) {
		if (PushdownFoldConstant(context, right, constant)) {
			ApiAddComparison(bind_data, column.GetIndex(), expr.GetExpressionType(), constant);
		}
		return;
	}
	column = PushdownFilterColumn(get, right);
	if (column.IsValid() && PushdownFoldConstant(context, left, constant)) {
		ApiAddComparison(bind_data, column.GetIndex(), FlipComparisonExpression(expr.GetExpressionType()), constant);
	}
}

static void ApiQueryPushdownFilter(ClientContext &context, LogicalGet &get, FunctionData *bind_data_p,
                                   vector<unique_ptr<Expression>> &filters) {
	if (!bind_data_p) {
		return;
	}
	auto &bind_data = bind_data_p->Cast<ApiQueryBindData>();
	for (auto &filter : filters) {
		ApiCollectFilter(context, get, *filter, bind_data);
	}
}

//===--------------------------------------------------------------------===//
// Init + scan
//===--------------------------------------------------------------------===//

struct ApiQueryGlobalState : public GlobalTableFunctionState {
	idx_t MaxThreads() const override {
		return 1;
	}

	vector<column_t> column_ids;
	//! Rendered URL without paging parameters (offset-paged dialects).
	string base_url;
	idx_t page_size = 0;
	idx_t next_offset = 0;
	//! Dialects that build every request up front (pxweb): the URLs, in order.
	bool selection = false;
	vector<string> requests;
	idx_t next_request = 0;
	bool finished = false;
	ApiCsvPage page;
	idx_t page_row = 0;
	//! Facade column -> CSV field index.
	vector<idx_t> field_index;
};

static string ApiRequiredFilterError(const ApiQueryBindData &bind_data, const ApiFilterSpec &spec) {
	auto example = Stripped(bind_data.example);
	if (example.empty()) {
		example = spec.column + " = ...";
	}
	return StringUtil::Format("open_data_duck: %s needs a %s filter, e.g. WHERE %s. Only =, IN, BETWEEN, <, <=, >, "
	                          ">= on constants, joined with AND, are sent to the API.",
	                          bind_data.ref, spec.column, example);
}

static LogicalType ApiFilterLogicalType(ApiFilterType type) {
	switch (type) {
	case ApiFilterType::INTEGER:
		return LogicalType::BIGINT;
	case ApiFilterType::DATE:
		return LogicalType::DATE;
	case ApiFilterType::TIMESTAMP:
		return LogicalType::TIMESTAMP;
	default:
		return LogicalType::VARCHAR;
	}
}

//! api.filters.<col>.default as a typed value; a default that does not parse is a registry error.
static Value ApiDefaultValue(const ApiQueryBindData &bind_data, const ApiFilterSpec &spec) {
	auto value = Value(spec.default_value).DefaultTryCastAs(ApiFilterLogicalType(spec.type));
	if (!value || value->IsNull()) {
		throw InvalidInputException("open_data_duck: %s api filter '%s' default '%s' is not a valid %s", bind_data.ref,
		                            spec.column, spec.default_value, ApiFilterLogicalType(spec.type).ToString());
	}
	return std::move(*value);
}

//! Throws for a required filter the pushed conditions do not bound (NULL tests do not count).
//! For dialects whose conditions are not sent as text (pxweb builds code lists instead).
static void ApiCheckRequiredFilters(const ApiQueryBindData &bind_data, const ApiDialectTranslator &translator) {
	for (idx_t index = 0; index < bind_data.filters.size(); index++) {
		auto &spec = bind_data.filters[index];
		if (!spec.required) {
			continue;
		}
		bool bounded = false;
		for (auto &condition : translator.Conditions(spec, bind_data.pushed[index])) {
			bounded = bounded || !translator.IsNullTest(condition);
		}
		if (!bounded) {
			throw InvalidInputException(ApiRequiredFilterError(bind_data, spec));
		}
	}
}

//! The request URL for the pushed filters. Throws for a required filter the query does not set.
static string ApiBuildUrl(const ApiQueryBindData &bind_data) {
	auto &translator = GetApiDialectTranslator(bind_data.dialect, bind_data.version);
	vector<string> sent;
	idx_t where_length = 0;
	unordered_set<string> seen;
	vector<bool> bounded(bind_data.filters.size(), false);
	unordered_map<string, string> variables;
	for (idx_t index = 0; index < bind_data.filters.size(); index++) {
		auto &spec = bind_data.filters[index];
		auto &filter = bind_data.pushed[index];
		vector<string> conditions = translator.Conditions(spec, filter);
		if (conditions.empty() && spec.has_default) {
			ApiPushedFilter default_filter;
			default_filter.value_sets.push_back({ApiDefaultValue(bind_data, spec)});
			conditions = translator.Conditions(spec, default_filter);
		}
		for (auto &condition : conditions) {
			if (!seen.insert(condition).second) {
				continue;
			}
			// Measured as the dialect joins and URL-encodes it; the joiner is counted with the condition.
			auto encoded = StringUtil::URLEncode(translator.Join({string(), condition}));
			if (where_length + encoded.size() > API_QUERY_MAX_WHERE_LENGTH) {
				continue;
			}
			where_length += encoded.size();
			sent.push_back(condition);
			if (!translator.IsNullTest(condition)) {
				bounded[index] = true;
			}
		}

		// {col}: one value or the dialect's list form; {col:min}/{col:max}: bounds.
		string bare;
		if (!filter.value_sets.empty()) {
			vector<string> values;
			for (auto &value : filter.value_sets[0]) {
				if (!translator.BareValue(spec, value, bare)) {
					values.clear();
					break;
				}
				values.push_back(StringUtil::URLEncode(bare));
			}
			if (!values.empty() && values.size() <= API_QUERY_MAX_IN_LIST) {
				auto list = StringUtil::Join(values, translator.ListSeparator());
				if (list.size() <= API_QUERY_MAX_WHERE_LENGTH) {
					variables[spec.column] = list;
				}
			}
		}
		// `col = c` / `col IN (...)` on a column whose template only has range variables
		// (an SDMX period): the bounds are the least and greatest value.
		if (variables.count(spec.column) && filter.lower.IsNull() && filter.upper.IsNull()) {
			Value least, greatest;
			for (auto &value : filter.value_sets[0]) {
				if (least.IsNull() || value < least) {
					least = value;
				}
				if (greatest.IsNull() || value > greatest) {
					greatest = value;
				}
			}
			if (translator.BareValue(spec, least, bare)) {
				variables[spec.column + ":min"] = StringUtil::URLEncode(bare);
			}
			if (translator.BareValue(spec, greatest, bare)) {
				variables[spec.column + ":max"] = StringUtil::URLEncode(bare);
			}
		}
		if (!filter.lower.IsNull() && translator.BareValue(spec, filter.lower, bare)) {
			variables[spec.column + ":min"] = StringUtil::URLEncode(bare);
		}
		if (!filter.upper.IsNull() && translator.BareValue(spec, filter.upper, bare)) {
			variables[spec.column + ":max"] = StringUtil::URLEncode(bare);
		}
		// A rendered variable applies the user's filter as much as a predicate does.
		for (auto &suffix : {string(), string(":min"), string(":max")}) {
			if (variables.count(spec.column + suffix) &&
			    ApiTemplateUsesVariable(bind_data.url_template, spec.column + suffix)) {
				bounded[index] = true;
			}
		}
		string rendered_default;
		if (spec.has_default && translator.RenderDefault(spec, ApiDefaultValue(bind_data, spec), rendered_default)) {
			for (auto &suffix : {string(), string(":min"), string(":max")}) {
				if (!variables.count(spec.column + suffix)) {
					variables[spec.column + suffix] = rendered_default;
				}
			}
		}
	}
	for (idx_t index = 0; index < bind_data.filters.size(); index++) {
		auto &spec = bind_data.filters[index];
		if (spec.required && !bounded[index]) {
			throw InvalidInputException(ApiRequiredFilterError(bind_data, spec));
		}
	}
	for (auto &placeholder : ApiTemplatePlaceholders(bind_data.url_template)) {
		if (placeholder.name == "where" || variables.count(placeholder.name) ||
		    (!bind_data.auth_placeholder.empty() && "{" + placeholder.name + "}" == bind_data.auth_placeholder)) {
			continue;
		}
		if (ApiWholeParameterPlaceholder(bind_data.url_template, placeholder.name)) {
			// An optional filter the query did not set: the parameter is dropped when rendering.
			continue;
		}
		// A variable inside a path segment or a larger value (an SDMX key slot) cannot be left
		// out, so a filter without a default is required there.
		for (auto &spec : bind_data.filters) {
			if (spec.column == placeholder.column) {
				throw InvalidInputException(ApiRequiredFilterError(bind_data, spec));
			}
		}
	}
	auto where = sent.empty() ? string() : StringUtil::URLEncode(translator.Join(sent));
	auto url = ApiRenderTemplate(bind_data, translator, where, variables);
	return ApiAppendParameters(url, translator.DefaultOrder(url));
}

//===--------------------------------------------------------------------===//
// PxWeb selection: metadata code lists, split under the cell cap
//===--------------------------------------------------------------------===//

//! Value codes a dimension's `valueCodes[...]` carries in the template itself, e.g.
//! `valueCodes%5BContentsCode%5D=KvPris%2COmsetninger` -> 2, `%2A` -> every code. 0 = not set.
static idx_t PxWebTemplateSelectionSize(const string &url_template, const PxWebDimension &dimension) {
	auto question = url_template.find('?');
	if (question == string::npos) {
		return 0;
	}
	for (auto &part : StringUtil::Split(url_template.substr(question + 1), '&')) {
		auto equals = part.find('=');
		if (equals == string::npos) {
			continue;
		}
		auto name = StringUtil::URLDecode(part.substr(0, equals));
		if (name != "valueCodes[" + dimension.code + "]") {
			continue;
		}
		auto selection = StringUtil::URLDecode(part.substr(equals + 1));
		if (StringUtil::StartsWith(selection, "{")) {
			return 0;
		}
		idx_t count = 0;
		for (auto &item : StringUtil::Split(selection, ',')) {
			auto lower = StringUtil::Lower(item);
			if (item == "*" || StringUtil::StartsWith(lower, "from(") || StringUtil::StartsWith(lower, "to(") ||
			    StringUtil::Contains(item, "*") || StringUtil::Contains(item, "?")) {
				// Wildcards and open ranges: assume everything.
				return dimension.codes.size();
			}
			if (StringUtil::StartsWith(lower, "top(") || StringUtil::StartsWith(lower, "range(")) {
				auto open = item.find('(');
				auto close = item.find(')');
				auto inner = close == string::npos ? item.substr(open + 1) : item.substr(open + 1, close - open - 1);
				auto arguments = StringUtil::Split(inner, ',');
				if (StringUtil::StartsWith(lower, "top(") && !arguments.empty()) {
					count += idx_t(std::max<int64_t>(1, std::atoll(arguments[0].c_str())));
				} else {
					return dimension.codes.size();
				}
				continue;
			}
			count++;
		}
		return MinValue<idx_t>(MaxValue<idx_t>(count, 1), dimension.codes.size());
	}
	return 0;
}

bool PxWebTranslator::SelectionRequests(ClientContext &context, const ApiQueryBindData &bind_data,
                                        vector<string> &urls) const {
	// Fails without touching the network; an unset optional dimension selects everything below.
	ApiCheckRequiredFilters(bind_data, *this);
	auto dimensions = PxWebTableDimensions(context, PxWebMetadataUrl(bind_data.url_template));

	// Per declared filter: the exact codes the request selects, in metadata order.
	struct Selection {
		idx_t filter_index = DConstants::INVALID_INDEX;
		vector<string> codes;
		//! Codes in the whole dimension; a request selecting all of them renders `*`.
		idx_t dimension_size = 0;
	};
	vector<Selection> selections;
	idx_t fixed_cells = 1;
	for (auto &dimension : dimensions) {
		idx_t filter_index = DConstants::INVALID_INDEX;
		for (idx_t index = 0; index < bind_data.filters.size(); index++) {
			if (bind_data.filters[index].param == dimension.code) {
				filter_index = index;
			}
		}
		if (filter_index == DConstants::INVALID_INDEX) {
			// Fixed in the template (ContentsCode, say) or eliminated by the server.
			auto size = PxWebTemplateSelectionSize(bind_data.url_template, dimension);
			fixed_cells *= MaxValue<idx_t>(size, 1);
			continue;
		}
		auto &spec = bind_data.filters[filter_index];
		auto filter = bind_data.pushed[filter_index];
		if (filter.value_sets.empty() && filter.lower.IsNull() && filter.upper.IsNull() && spec.has_default) {
			filter.value_sets.push_back({ApiDefaultValue(bind_data, spec)});
		}
		Selection selection;
		selection.filter_index = filter_index;
		selection.dimension_size = dimension.codes.size();
		// Start from every code, then intersect with each pushed condition. A pushed value the
		// metadata does not know simply selects nothing (the API would answer 400 for it).
		unordered_set<string> allowed(dimension.codes.begin(), dimension.codes.end());
		for (auto &values : filter.value_sets) {
			if (values.empty() || values.size() > API_QUERY_MAX_IN_LIST) {
				continue;
			}
			unordered_set<string> wanted;
			bool renderable = true;
			for (auto &value : values) {
				string code;
				if (!BareValue(spec, value, code)) {
					renderable = false;
					break;
				}
				wanted.insert(code);
			}
			if (!renderable) {
				continue;
			}
			for (auto it = allowed.begin(); it != allowed.end();) {
				it = wanted.count(*it) ? std::next(it) : allowed.erase(it);
			}
		}
		const bool ordered = PxWebCodesSortAsText(dimension.codes);
		string bound;
		if (ordered && !filter.lower.IsNull() && BareValue(spec, filter.lower, bound)) {
			for (auto it = allowed.begin(); it != allowed.end();) {
				const bool keep = filter.lower_inclusive ? *it >= bound : *it > bound;
				it = keep ? std::next(it) : allowed.erase(it);
			}
		}
		if (ordered && !filter.upper.IsNull() && BareValue(spec, filter.upper, bound)) {
			for (auto it = allowed.begin(); it != allowed.end();) {
				const bool keep = filter.upper_inclusive ? *it <= bound : *it < bound;
				it = keep ? std::next(it) : allowed.erase(it);
			}
		}
		for (auto &code : dimension.codes) {
			if (allowed.count(code)) {
				selection.codes.push_back(code);
			}
		}
		if (selection.codes.empty()) {
			// Nothing can match: no request.
			urls.clear();
			return true;
		}
		selections.push_back(std::move(selection));
	}
	for (idx_t index = 0; index < bind_data.filters.size(); index++) {
		bool matched = false;
		for (auto &selection : selections) {
			matched = matched || selection.filter_index == index;
		}
		if (!matched) {
			vector<string> known;
			for (auto &dimension : dimensions) {
				known.push_back(dimension.code);
			}
			throw InvalidInputException("open_data_duck: %s api filter '%s' (param '%s') is not a dimension of the "
			                            "PxWeb table; the metadata lists: %s",
			                            bind_data.ref, bind_data.filters[index].column, bind_data.filters[index].param,
			                            StringUtil::Join(known, ", "));
		}
	}

	// Split the largest selection until every request fits the cell cap and the URL budget.
	const idx_t cap = MaxValue<idx_t>(bind_data.page_size, fixed_cells);
	struct Request {
		vector<vector<string>> codes; // per selection
	};
	Request whole;
	for (auto &selection : selections) {
		whole.codes.push_back(selection.codes);
	}
	std::deque<Request> pending;
	pending.push_back(std::move(whole));
	vector<Request> ready;
	auto render = [&](const Request &request) {
		unordered_map<string, string> variables;
		for (idx_t i = 0; i < selections.size(); i++) {
			auto &spec = bind_data.filters[selections[i].filter_index];
			// The whole dimension is `*`: shorter than listing every code, which matters for
			// the host's URL length limit.
			if (request.codes[i].size() == selections[i].dimension_size && request.codes[i].size() > 1) {
				variables[spec.column] = "%2A";
				continue;
			}
			vector<string> encoded;
			for (auto &code : request.codes[i]) {
				encoded.push_back(StringUtil::URLEncode(code));
			}
			variables[spec.column] = StringUtil::Join(encoded, ListSeparator());
		}
		return ApiRenderTemplate(bind_data, *this, string(), variables);
	};
	while (!pending.empty()) {
		auto request = std::move(pending.front());
		pending.pop_front();
		idx_t cells = fixed_cells;
		idx_t largest = DConstants::INVALID_INDEX;
		for (idx_t i = 0; i < request.codes.size(); i++) {
			cells *= request.codes[i].size();
			if (largest == DConstants::INVALID_INDEX || request.codes[i].size() > request.codes[largest].size()) {
				largest = i;
			}
		}
		const bool splittable = largest != DConstants::INVALID_INDEX && request.codes[largest].size() > 1;
		if ((cells > cap || render(request).size() > API_QUERY_MAX_URL_LENGTH) && splittable) {
			auto &codes = request.codes[largest];
			Request first = request, second = request;
			first.codes[largest].assign(codes.begin(), codes.begin() + codes.size() / 2);
			second.codes[largest].assign(codes.begin() + codes.size() / 2, codes.end());
			pending.push_back(std::move(first));
			pending.push_back(std::move(second));
			if (pending.size() + ready.size() > API_QUERY_MAX_REQUESTS) {
				throw InvalidInputException(
				    "open_data_duck: %s selection needs more than %llu requests under the API's cell limit; add a "
				    "narrower filter (e.g. WHERE %s)",
				    bind_data.ref, (unsigned long long)API_QUERY_MAX_REQUESTS, Stripped(bind_data.example));
			}
			continue;
		}
		ready.push_back(std::move(request));
	}
	for (auto &request : ready) {
		urls.push_back(render(request));
	}
	return true;
}

static unique_ptr<GlobalTableFunctionState> ApiQueryInit(ClientContext &context, TableFunctionInitInput &input) {
	auto &bind_data = input.bind_data->Cast<ApiQueryBindData>();
	auto state = make_uniq<ApiQueryGlobalState>();
	state->column_ids = input.column_ids;
	state->page_size = bind_data.page_size;
	auto &translator = GetApiDialectTranslator(bind_data.dialect, bind_data.version);
	// Built here, before any data request: a missing required filter fails without touching the network.
	if (translator.SelectionRequests(context, bind_data, state->requests)) {
		state->selection = true;
		state->finished = state->requests.empty();
	} else {
		state->base_url = ApiBuildUrl(bind_data);
	}
	return std::move(state);
}

static bool ApiQueryNextPage(ClientContext &context, const ApiQueryBindData &bind_data, ApiQueryGlobalState &state) {
	if (state.finished) {
		return false;
	}
	auto &translator = GetApiDialectTranslator(bind_data.dialect, bind_data.version);
	string url;
	if (state.selection) {
		url = state.requests[state.next_request++];
		state.finished = state.next_request >= state.requests.size();
	} else {
		url = ApiAppendParameters(state.base_url, translator.PageParameters(state.page_size, state.next_offset));
	}
	// Only a page after the first may end with 404: the first page's 404 is a real error
	// (unknown dataset or field) and must be reported.
	bool not_found = false;
	const bool tolerate_not_found = !state.selection && translator.NotFoundEndsPaging() && state.next_offset > 0;
	auto body = ApiGetBody(context, translator, url, tolerate_not_found ? &not_found : nullptr);
	if (not_found) {
		state.page = ApiCsvPage();
		state.page_row = 0;
		state.finished = true;
		return false;
	}
	state.page = ParseApiCsv(body, url);
	state.page_row = 0;
	if (!translator.Paged()) {
		// One document is the whole answer.
		state.finished = true;
	}
	if (state.page.header.empty()) {
		// An empty body is an empty result for this request.
		if (!state.selection) {
			state.finished = true;
		}
		return false;
	}
	if (state.field_index.empty()) {
		if (translator.PositionalColumns()) {
			// Header labels are the provider's (SDMX-CSV `LAST UPDATE`, `OBS_VALUE`): the declared
			// api.columns name the fields in order, and the field count must agree.
			if (state.page.header.size() != bind_data.names.size()) {
				// Quote the header: a 200 whose body is a provider notice rather than CSV (seen from
				// Eurostat under load) shows up here as a one-column response.
				auto header = StringUtil::Join(state.page.header, ",");
				if (header.size() > 200) {
					header = header.substr(0, 200) + "...";
				}
				throw IOException("open_data_duck: %s API response has %llu columns; api.columns declares %llu "
				                  "(response header: '%s')",
				                  bind_data.ref, (unsigned long long)state.page.header.size(),
				                  (unsigned long long)bind_data.names.size(), header);
			}
			for (idx_t field = 0; field < state.page.header.size(); field++) {
				state.field_index.push_back(field);
			}
		}
		for (idx_t column = state.field_index.size(); column < bind_data.names.size(); column++) {
			auto &name = bind_data.names[column];
			idx_t found = DConstants::INVALID_INDEX;
			for (idx_t field = 0; field < state.page.header.size(); field++) {
				if (state.page.header[field] == name) {
					found = field;
					break;
				}
			}
			if (found == DConstants::INVALID_INDEX) {
				throw IOException("open_data_duck: %s API response has no column '%s'", bind_data.ref, name);
			}
			state.field_index.push_back(found);
		}
	}
	const auto rows = state.page.rows.size();
	state.next_offset += rows;
	// A short page is the last one.
	if (!state.selection && rows < state.page_size) {
		state.finished = true;
	}
	return rows > 0;
}

static void ApiQueryScan(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<ApiQueryBindData>();
	auto &state = data_p.global_state->Cast<ApiQueryGlobalState>();
	auto &translator = GetApiDialectTranslator(bind_data.dialect, bind_data.version);
	while (state.page_row >= state.page.rows.size()) {
		if (!ApiQueryNextPage(context, bind_data, state) && state.finished) {
			return;
		}
	}
	const auto count = MinValue<idx_t>(state.page.rows.size() - state.page_row, STANDARD_VECTOR_SIZE);
	for (idx_t i = 0; i < count; i++) {
		auto &row = state.page.rows[state.page_row++];
		for (idx_t col = 0; col < state.column_ids.size(); col++) {
			const auto column_id = state.column_ids[col];
			auto &vector = output.data[col];
			if (IsVirtualColumn(column_id)) {
				vector.Append(Value(vector.GetType()));
				continue;
			}
			auto &cell = row[state.field_index[column_id]];
			auto &type = bind_data.types[column_id];
			if (cell.is_null || (type.id() != LogicalTypeId::VARCHAR && translator.IsNullToken(cell.text))) {
				vector.Append(Value(type));
				continue;
			}
			auto value = Value(cell.text).DefaultTryCastAs(type);
			if (!value) {
				throw IOException("open_data_duck: %s column '%s' has value '%s', expected %s", bind_data.ref,
				                  bind_data.names[column_id], cell.text, type.ToString());
			}
			vector.Append(std::move(*value));
		}
	}
}

static unique_ptr<TableFunctionRef> TableFunctionReplacement(const string &function_name, const string &alias) {
	auto table_function = make_uniq<TableFunctionRef>();
	vector<unique_ptr<ParsedExpression>> children;
	table_function->function = make_uniq<FunctionExpression>(Identifier(function_name), std::move(children));
	table_function->alias = Identifier(alias);
	return table_function;
}

//===--------------------------------------------------------------------===//
// Source-owned force_download on the facade read path (issue #1434)
//===--------------------------------------------------------------------===//
//
// Hosts that answer DuckDB's HTTP HEAD probe or its range requests with an error
// (api.imf.org, opendata.cbs.nl, download.bls.gov, ...) can only be read with
// httpfs's `force_download`. That is a session setting, so until now every facade
// over such a host told the user to `SET force_download = true` first, which a
// locked (`lock_configuration`) or subquery-wrapping session cannot do.
//
// httpfs does not read `force_download` from the session directly: it asks the
// context's FileOpener, per file, through
// `FileOpener::TryGetCurrentSetting(opener, "force_download", value, info)`. ODD
// wraps the caller's opener and answers `true` for exactly the hosts of a source
// that declares `discovery.force_download: true`; every other key, and every other
// host, goes through to the original opener untouched. The caller's own setting is
// never read or written, so `current_setting('force_download')` stays whatever it
// was and `lock_configuration` has nothing to object to.
//
// The wrapper is installed on the first facade bind of such a source and stays for
// the life of the connection, scoped to that source's hosts: PREPARE/EXECUTE and
// relation (Python `con.sql(...)`) binds happen outside the query that later runs
// the scan, so a per-query install would miss them. Those hosts need whole-file
// GETs regardless of who reads them, so the wider lifetime costs nothing.

static constexpr const char *FORCE_DOWNLOAD_SETTING = "force_download";
static constexpr const char *FORCE_DOWNLOAD_STATE_KEY = "open_data_duck_force_download";

//! Lowercase host of the first http(s):// URL inside `text` starting at `from`, or empty. Sees through
//! zip:// and GDAL /vsizip//vsicurl/ prefixes because it looks for the scheme anywhere in the text.
static string NextRemoteHost(const string &text, size_t &from) {
	while (from < text.size()) {
		auto separator = text.find("://", from);
		if (separator == string::npos) {
			from = text.size();
			return string();
		}
		auto scheme_start = separator;
		while (scheme_start > 0 && StringUtil::CharacterIsAlpha(text[scheme_start - 1])) {
			scheme_start--;
		}
		auto scheme = StringUtil::Lower(text.substr(scheme_start, separator - scheme_start));
		from = separator + 3;
		if (scheme != "http" && scheme != "https") {
			continue;
		}
		auto end = from;
		while (end < text.size()) {
			auto c = text[end];
			if (!(StringUtil::CharacterIsAlphaNumeric(c) || c == '.' || c == '-' || c == ':')) {
				break;
			}
			end++;
		}
		auto host = StringUtil::Lower(text.substr(from, end - from));
		from = end;
		if (!host.empty()) {
			return host;
		}
	}
	return string();
}

//! Every http(s) host named in `text`: a reader path, or the SQL of a `reader: sql` table.
static void CollectRemoteHosts(const string &text, unordered_set<string> &hosts) {
	size_t from = 0;
	while (from < text.size()) {
		auto host = NextRemoteHost(text, from);
		if (!host.empty()) {
			hosts.insert(host);
		}
	}
}

//! Host of the file httpfs is about to open, or empty for local and non-http paths.
static string RemoteHostOfPath(const string &path) {
	size_t from = 0;
	return NextRemoteHost(path, from);
}

class ForceDownloadFileOpener;

//! DuckDB v2.0.0 has `FileOpenerInfo::file_path`; v2.0.1 replaced it with `FileOpenerInfo::file.path`.
//! The extension is built against both, so pick whichever member the headers have.
template <class INFO>
static auto FileOpenerInfoPath(INFO &info, int) -> decltype((info.file.path)) {
	return info.file.path;
}
template <class INFO>
static auto FileOpenerInfoPath(INFO &info, long) -> decltype((info.file_path)) {
	return info.file_path;
}

//! Per-connection record of the hosts that read with force_download, and the opener wrapper that
//! applies it. Lives in ClientContext::registered_state so it is freed with the connection.
class ForceDownloadReadState : public ClientContextState {
public:
	static shared_ptr<ForceDownloadReadState> Get(ClientContext &context) {
		return context.registered_state->GetOrCreate<ForceDownloadReadState>(FORCE_DOWNLOAD_STATE_KEY);
	}

	bool AppliesTo(const string &path) {
		auto host = RemoteHostOfPath(path);
		if (host.empty()) {
			return false;
		}
		std::lock_guard<std::mutex> guard(lock);
		return hosts.count(host) > 0;
	}

	//! `self` is the shared handle this state lives under; the opener wrapper keeps it alive.
	void AddHosts(ClientContext &context, const shared_ptr<ForceDownloadReadState> &self, const string &text);

private:
	std::mutex lock;
	unordered_set<string> hosts;
	//! The wrapper this state installed, or nullptr; compared by address before unwrapping is ever assumed.
	optional_ptr<FileOpener> installed;
};

//! The caller's FileOpener with one answer changed: `force_download` is true for ODD's hosts.
class ForceDownloadFileOpener : public FileOpener {
public:
	ForceDownloadFileOpener(unique_ptr<FileOpener> inner_p, shared_ptr<ForceDownloadReadState> state_p)
	    : inner(std::move(inner_p)), state(std::move(state_p)) {
	}

	SettingLookupResult TryGetCurrentSetting(const Identifier &key, Value &result, FileOpenerInfo &info) override {
		if (key == FORCE_DOWNLOAD_SETTING && state->AppliesTo(FileOpenerInfoPath(info, 0))) {
			result = Value::BOOLEAN(true);
			return SettingLookupResult(SettingScope::LOCAL);
		}
		return inner->TryGetCurrentSetting(key, result, info);
	}
	SettingLookupResult TryGetCurrentSetting(const Identifier &key, Value &result) override {
		// No file to scope by: this is the caller's own answer.
		return inner->TryGetCurrentSetting(key, result);
	}
	optional_ptr<ClientContext> TryGetClientContext() override {
		return inner->TryGetClientContext();
	}
	optional_ptr<DatabaseInstance> TryGetDatabase() override {
		return inner->TryGetDatabase();
	}
	HTTPUtil &GetHTTPUtil() override {
		return inner->GetHTTPUtil();
	}
	Logger &GetLogger() const override {
		return inner->GetLogger();
	}

private:
	unique_ptr<FileOpener> inner;
	//! Shared with ClientContext::registered_state, so the state outlives both owners' teardown order.
	shared_ptr<ForceDownloadReadState> state;
};

void ForceDownloadReadState::AddHosts(ClientContext &context, const shared_ptr<ForceDownloadReadState> &self,
                                      const string &text) {
	D_ASSERT(self.get() == this);
	std::lock_guard<std::mutex> guard(lock);
	CollectRemoteHosts(text, hosts);
	if (hosts.empty()) {
		return;
	}
	auto &client_data = ClientData::Get(context);
	if (installed && client_data.file_opener.get() == installed.get()) {
		return;
	}
	// Wrap, never replace: the original opener object stays alive inside the wrapper, so anything
	// that kept a pointer to it keeps a valid one.
	auto wrapper = make_uniq<ForceDownloadFileOpener>(std::move(client_data.file_opener), self);
	installed = wrapper.get();
	client_data.file_opener = std::move(wrapper);
}

//! Reader paths and `reader: sql` text name the hosts; the source's discovery.force_download opts in.
static void ApplySourceForceDownload(ClientContext &context, const OpenDataSource &source, const OpenDataTable &table) {
	if (!source.discovery_force_download) {
		return;
	}
	auto state = ForceDownloadReadState::Get(context);
	state->AddHosts(context, state, table.path);
}

#ifdef ODD_TEST_HOOKS
//! Test builds only: odd_test_force_download_for(path) answers the question httpfs asks the
//! connection's FileOpener before opening `path`, so test/sql can prove the per-host answer
//! without a network (`require-env ODD_TEST_HOOKS`).
static void TestForceDownloadForFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto &bind_data = state.expr.Cast<BoundFunctionExpression>().BindInfo()->Cast<OpenDataReleaseBindData>();
	auto context = bind_data.context.lock();
	if (!context) {
		throw InternalException("open_data_duck: odd_test_force_download_for() lost its client context");
	}
	auto opener = ClientData::Get(*context).file_opener.get();
	UnaryExecutor::Execute<string_t, bool>(args.data[0], result, args.size(), [&](string_t path) {
		FileOpenerInfo info;
		FileOpenerInfoPath(info, 0) = path.GetString();
		Value value;
		auto lookup = FileOpener::TryGetCurrentSetting(opener, Identifier(FORCE_DOWNLOAD_SETTING), value, info);
		return lookup && !value.IsNull() && value.GetValue<bool>();
	});
}
#endif

static unique_ptr<TableRef> SqlQueryReplacement(ClientContext &context, const OpenDataSource &source,
                                               const OpenDataTable &table) {
	ValidateSourceControlledSql(context, source.id, "table", table.path);
	EnsureSourceExtensions(context, source);
	ApplySourceForceDownload(context, source, table);
	auto statement = make_uniq<SelectStatement>();
	// Check again with the user's key filled in: this is the query that gets bound.
	statement->node =
	    SourceSqlPolicy::ParseQuery(context, source.id, "table", ResolveAuthenticatedSql(context, source, table.path));
	return make_uniq<SubqueryRef>(std::move(statement), Identifier(table.name));
}

static bool IsReaderWithSafeOptions(const string &reader) {
	auto lower_reader = StringUtil::Lower(reader);
	return lower_reader == "read_csv" || lower_reader == "read_csv_auto" || lower_reader == "read_json" ||
	       lower_reader == "read_json_auto";
}

static bool IsSafeReaderOption(const string &option) {
	static const vector<string> allowed = {"all_varchar",    "auto_detect", "columns",       "compression",
	                                    "dateformat",     "delim",       "encoding",      "escape",
	                                    "header",         "ignore_errors", "max_line_size", "names",
	                                    "new_line",       "null_padding", "nullstr",      "quote",
	                                    "sample_size",    "sep",         "skip",          "timestampformat"};
	for (auto &allowed_option : allowed) {
		if (option == allowed_option) {
			return true;
		}
	}
	return false;
}

static unique_ptr<ParsedExpression> ReaderOptionObjectExpression(const string &source_id, const string &table_name,
                                                                 const string &option, const JSONValue &value) {
	if (option != "columns") {
		throw InvalidInputException(
		    "open_data_duck: source '%s' table '%s' reader option '%s' must be a scalar, string array, or columns object",
		    source_id, table_name, option);
	}
	child_list_t<Value> fields;
	value.IterateObject([&](const string &key, JSONValue item) {
		if (key.empty() || !item.IsString()) {
			throw InvalidInputException(
			    "open_data_duck: source '%s' table '%s' reader option 'columns' must map column names to type strings",
			    source_id, table_name);
		}
		fields.emplace_back(Identifier(key), Value(item.GetString()));
	});
	if (fields.empty()) {
		throw InvalidInputException("open_data_duck: source '%s' table '%s' reader option 'columns' must not be empty",
		                            source_id, table_name);
	}
	return ConstantExpression::FromValue(Value::STRUCT(fields));
}

static unique_ptr<ParsedExpression> ReaderOptionArrayExpression(const string &source_id, const string &table_name,
                                                                const string &option, const JSONValue &value) {
	vector<Value> values;
	value.IterateArray([&](JSONValue item) {
		if (!item.IsString()) {
			throw InvalidInputException(
			    "open_data_duck: source '%s' table '%s' reader option '%s' arrays may only contain strings", source_id,
			    table_name, option);
		}
		values.emplace_back(item.GetString());
	});
	if (values.empty()) {
		return ConstantExpression::FromValue(Value::LIST(LogicalType::VARCHAR, std::move(values)));
	}
	return ConstantExpression::FromValue(Value::LIST(std::move(values)));
}

static unique_ptr<ParsedExpression> ReaderOptionExpression(const string &source_id, const string &table_name,
                                                           const string &option, const JSONValue &value) {
	if (value.IsString()) {
		return ConstantExpression::String(value.GetString());
	}
	if (value.GetType() == JSONValueType::BOOLEAN) {
		return ConstantExpression::Boolean(value.GetBoolean());
	}
	if (value.GetType() == JSONValueType::SIGNED_INTEGER) {
		return ConstantExpression::Integer(value.GetSignedInteger());
	}
	if (value.GetType() == JSONValueType::UNSIGNED_INTEGER) {
		auto unsigned_value = value.GetUnsignedInteger();
		if (unsigned_value > static_cast<uint64_t>(std::numeric_limits<int64_t>::max())) {
			throw InvalidInputException("open_data_duck: source '%s' table '%s' reader option '%s' is too large",
			                            source_id, table_name, option);
		}
		return ConstantExpression::Integer(static_cast<int64_t>(unsigned_value));
	}
	if (value.GetType() == JSONValueType::DOUBLE || value.GetType() == JSONValueType::RAW) {
		return ConstantExpression::Number(value.ToString());
	}
	if (value.IsArray()) {
		return ReaderOptionArrayExpression(source_id, table_name, option, value);
	}
	if (value.IsObject()) {
		return ReaderOptionObjectExpression(source_id, table_name, option, value);
	}
	throw InvalidInputException("open_data_duck: source '%s' table '%s' reader option '%s' has unsupported JSON value",
	                            source_id, table_name, option);
}

//! Discovery rows for the PxWeb v1 POST wrapper carry the POST body in
//! reader_options_json as {"query": <string or object>}. Only `query` is allowed;
//! it becomes the wrapper's second positional argument.
static string PxWebV1PostQueryFromReaderOptions(const string &source_id, const OpenDataTable &table) {
	auto options = Stripped(table.reader_options);
	if (options.empty()) {
		throw InvalidInputException(
		    "open_data_duck: source '%s' table '%s' uses open_data_pxweb_v1_post but declares no reader option 'query'",
		    source_id, table.name);
	}
	auto document = JSONDocument::Parse(options.c_str(), options.size());
	auto root = document->GetRoot();
	if (!root.IsObject()) {
		throw InvalidInputException("open_data_duck: source '%s' table '%s' reader options must be a JSON object",
		                            source_id, table.name);
	}
	string query;
	bool found = false;
	root.IterateObject([&](const string &key, JSONValue value) {
		auto option = StringUtil::Lower(Stripped(key));
		if (option != "query") {
			throw InvalidInputException("open_data_duck: source '%s' table '%s' has unsafe reader option '%s'",
			                            source_id, table.name, key);
		}
		if (value.IsString()) {
			query = value.GetString();
		} else if (value.IsObject()) {
			query = value.ToString();
		} else {
			throw InvalidInputException(
			    "open_data_duck: source '%s' table '%s' reader option 'query' must be a JSON object or string",
			    source_id, table.name);
		}
		found = true;
	});
	if (!found) {
		throw InvalidInputException(
		    "open_data_duck: source '%s' table '%s' uses open_data_pxweb_v1_post but declares no reader option 'query'",
		    source_id, table.name);
	}
	return query;
}

static void AppendReaderOptions(const string &source_id, const OpenDataTable &table, vector<FunctionArgument> &children) {
	auto options = Stripped(table.reader_options);
	if (options.empty()) {
		return;
	}
	if (!IsReaderWithSafeOptions(table.reader)) {
		throw InvalidInputException(
		    "open_data_duck: source '%s' table '%s' declares reader options for unsupported reader '%s'", source_id,
		    table.name, table.reader);
	}
	auto document = JSONDocument::Parse(options.c_str(), options.size());
	auto root = document->GetRoot();
	if (!root.IsObject()) {
		throw InvalidInputException("open_data_duck: source '%s' table '%s' reader options must be a JSON object", source_id,
		                            table.name);
	}
	root.IterateObject([&](const string &key, JSONValue value) {
		auto option = StringUtil::Lower(Stripped(key));
		if (option.empty() || !IsSafeReaderOption(option)) {
			throw InvalidInputException("open_data_duck: source '%s' table '%s' has unsafe reader option '%s'",
			                            source_id, table.name, key);
		}
		// Use the legacy `name = expression` shape instead of FunctionArgument's
		// explicit name constructor here. DuckDB v2.0.0's distribution build
		// headers compile both forms, but its table-function binder only preserves
		// the comparison-expression shape for replacement scans; otherwise CSV
		// options bind as positional arguments in CI.
		auto named_option = make_uniq<ComparisonExpression>(ExpressionType::COMPARE_EQUAL,
		                                                     make_uniq<ColumnRefExpression>(Identifier(option)),
		                                                     ReaderOptionExpression(source_id, table.name, option, value));
		children.emplace_back(std::move(named_option));
	});
}

static bool IsSafeS3Region(const string &region) {
	if (region.empty()) {
		return false;
	}
	for (auto c : region) {
		if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-')) {
			return false;
		}
	}
	return true;
}

static string TableSecretName(const string &source_id, const string &table_name) {
	string secret_name = "open_data_duck_";
	for (auto c : source_id + "_" + table_name) {
		if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) {
			secret_name.push_back(char(std::tolower(static_cast<unsigned char>(c))));
		} else {
			secret_name.push_back('_');
		}
	}
	return secret_name;
}

static string S3ScopeForPath(const string &path) {
	if (!StringUtil::StartsWith(path, "s3://")) {
		return string();
	}
	auto slash = path.find('/', 5);
	if (slash == string::npos) {
		return path;
	}
	return path.substr(0, slash);
}

static void ApplyTableOptions(ClientContext &context, const string &source_id, const OpenDataTable &table) {
	auto options = Stripped(table.table_options);
	if (options.empty()) {
		return;
	}
	auto document = JSONDocument::Parse(options.c_str(), options.size());
	auto root = document->GetRoot();
	if (!root.IsObject()) {
		throw InvalidInputException("open_data_duck: source '%s' table '%s' table options must be a JSON object", source_id,
		                            table.name);
	}
	root.IterateObject([&](const string &key, JSONValue value) {
		auto option = StringUtil::Lower(Stripped(key));
		if (option != "s3_region") {
			throw InvalidInputException("open_data_duck: source '%s' table '%s' has unsafe table option '%s'", source_id,
			                            table.name, key);
		}
		if (!value.IsString()) {
			throw InvalidInputException("open_data_duck: source '%s' table '%s' table option '%s' must be a string",
			                            source_id, table.name, key);
		}
		auto region = Stripped(value.GetString());
		if (!IsSafeS3Region(region)) {
			throw InvalidInputException("open_data_duck: source '%s' table '%s' declares invalid s3_region '%s'", source_id,
			                            table.name, region);
		}
		auto scope = S3ScopeForPath(table.path);
		if (scope.empty()) {
			throw InvalidInputException("open_data_duck: source '%s' table '%s' declares s3_region for non-S3 path", source_id,
			                            table.name);
		}
		// This runs inside the replacement scan, while the binder still holds the
		// calling context's lock. Querying through that same context would wait on
		// its own lock forever, so run the secret statement on a fresh connection.
		// TEMP secrets live in the database instance, not the connection, so the
		// calling session still sees the region when it binds the reader.
		Connection connection(DatabaseInstance::GetDatabase(context));
		auto result = connection.Query("CREATE OR REPLACE TEMP SECRET " + TableSecretName(source_id, table.name) +
		                               " (TYPE S3, PROVIDER config, REGION '" + region + "', SCOPE '" + scope + "')");
		if (result->HasError()) {
			throw InvalidInputException("open_data_duck: could not create S3 region secret for source '%s' table '%s': %s",
			                            source_id, table.name, result->GetError());
		}
	});
}

//! JSON string literal for `value`.
static string ApiJsonQuote(const string &value) {
	string result = "\"";
	for (auto c : value) {
		switch (c) {
		case '"':
			result += "\\\"";
			break;
		case '\\':
			result += "\\\\";
			break;
		case '\n':
			result += "\\n";
			break;
		case '\r':
			result += "\\r";
			break;
		case '\t':
			result += "\\t";
			break;
		default:
			if (static_cast<unsigned char>(c) < 0x20) {
				result += StringUtil::Format("\\u%04x", int(c));
			} else {
				result.push_back(c);
			}
		}
	}
	return result + "\"";
}

//! open_data_api_query(template, api_json) for a discovery row of a table that declares `api:`.
//! The template is the registry's api.path (auth placeholders resolved). The JSON carries the
//! api block plus the facade ref and the pushed_filter.narrow example for the error text.
static unique_ptr<TableRef> ApiQueryReplacement(ClientContext &context, const OpenDataSource &source,
                                               const OpenDataTable &table) {
	const OpenDataStaticTable *declared = nullptr;
	for (auto &static_table : source.static_tables) {
		if (StringUtil::Lower(static_table.name) == StringUtil::Lower(table.name)) {
			declared = &static_table;
		}
	}
	if (!declared || declared->api_json.empty()) {
		throw InvalidInputException(
		    "open_data_duck: source '%s' table '%s' uses open_data_api_query but declares no api block", source.id,
		    table.name);
	}
	auto api_document = JSONDocument::Parse(declared->api_json.c_str(), declared->api_json.size());
	auto api_path = Stripped(JsonString(api_document->GetRoot(), "path"));
	if (api_path.empty()) {
		api_path = table.path;
	}
	SourceSqlPolicy::CheckTable(source.id, table.name, table.reader, api_path);
	string api_json = "{\"api\":" + declared->api_json + ",\"ref\":" + ApiJsonQuote(declared->ref) +
	                  ",\"example\":" + ApiJsonQuote(declared->api_example) +
	                  ",\"auth_placeholder\":" + ApiJsonQuote(source.auth_placeholder) + "}";
	auto table_function = make_uniq<TableFunctionRef>();
	vector<FunctionArgument> children;
	children.emplace_back(ConstantExpression::String(ResolveAuthenticatedPath(context, source, api_path)));
	children.emplace_back(ConstantExpression::String(api_json));
	table_function->function = make_uniq<FunctionExpression>(Identifier("open_data_api_query"), std::move(children));
	table_function->alias = Identifier(table.name);
	return std::move(table_function);
}

static unique_ptr<TableRef> OpenDataDuckReplacementScan(ClientContext &context, ReplacementScanInput &input,
                                                        optional_ptr<ReplacementScanData> data) {
	auto table_name = ReplacementScan::GetFullPath(input);
	auto lower_table_name = StringUtil::Lower(table_name);
	if (lower_table_name == "odd.index") {
		return TableFunctionReplacement("open_data_sources", "index");
	}
	if (lower_table_name == "odd.tables") {
		return TableFunctionReplacement("open_data_tables", "tables");
	}

	// odd.<provider>.<release>.<table>: discover the source's tables, then bind reader(path).
	// The release segment may be `latest` or a quoted raw upstream release such as "2026-10-21.0".
	// Use QualifiedName parts instead of splitting GetFullPath() so dots inside quoted identifiers stay intact.
	string matched_namespace;
	string wanted;
	auto parts = QualifiedNameParts(input.name);
	for (auto &source : GetEmbeddedRegistry()) {
		if (source.tables_namespace.empty()) {
			continue;
		}
		auto namespace_parts = DotParts(source.tables_namespace);
		if (parts.size() != 4 || namespace_parts.size() != 3) {
			continue;
		}
		if (StringUtil::Lower(parts[0]) != StringUtil::Lower(namespace_parts[0]) ||
		    StringUtil::Lower(parts[1]) != StringUtil::Lower(namespace_parts[1])) {
			continue;
		}
		const auto requested_release = parts[2];
		const auto namespace_release = namespace_parts[2];
		if (StringUtil::Lower(requested_release) != StringUtil::Lower(namespace_release) &&
		    StringUtil::Lower(namespace_release) != "latest") {
			continue;
		}
		matched_namespace = source.tables_namespace;
		wanted = StringUtil::Lower(parts[3]);
		const auto release_override = StringUtil::Lower(requested_release) == StringUtil::Lower(namespace_release)
		                                  ? string()
		                                  : requested_release;
		// Fail fast for key-protected sources before table discovery installs/loads
		// reader extensions or touches source-controlled API URLs. This gives users
		// the setup message for any table under the protected namespace.
		if (source.auth_required && source.auth_type == "api_key") {
			ResolveSourceAuthValue(context, source);
		}
		auto discovered = DiscoverTables(context, source, release_override);
		for (auto &table : discovered.tables) {
			if (StringUtil::Lower(table.name) != wanted) {
				continue;
			}
			if (StringUtil::Lower(table.reader) == "sql") {
				return SqlQueryReplacement(context, source, table);
			}
			EnsureSourceExtensions(context, source);
			ApplyTableOptions(context, source.id, table);
			ApplySourceForceDownload(context, source, table);
			auto table_function = make_uniq<TableFunctionRef>();
			vector<FunctionArgument> children;
			auto path = ResolveAuthenticatedPath(context, source, table.path);
			children.emplace_back(ConstantExpression::String(PathWithoutGdalPrefix(context, path)));
			if (StringUtil::Lower(table.reader) == "open_data_api_query") {
				return ApiQueryReplacement(context, source, table);
			}
			if (StringUtil::Lower(table.reader) == "open_data_pxweb_v1_post") {
				// The POST body is the second positional argument, not a named reader
				// option: AppendReaderOptions only admits CSV/JSON readers.
				children.emplace_back(ConstantExpression::String(PxWebV1PostQueryFromReaderOptions(source.id, table)));
				table_function->function = make_uniq<FunctionExpression>(Identifier(table.reader), std::move(children));
				table_function->alias = Identifier(table.name);
				return std::move(table_function);
			}
			if (!table.layer.empty() && StringUtil::Lower(table.reader) == "st_read") {
				// Same shape as AppendReaderOptions: the DuckDB v2.0.0 distribution
				// binder only keeps the `name = expression` comparison form as a named
				// argument for replacement scans. The explicit FunctionArgument name
				// constructor bound `layer` positionally and failed as
				// ST_Read(STRING_LITERAL, STRING_LITERAL).
				auto layer_option = make_uniq<ComparisonExpression>(ExpressionType::COMPARE_EQUAL,
				                                                    make_uniq<ColumnRefExpression>(Identifier("layer")),
				                                                    ConstantExpression::String(table.layer));
				children.emplace_back(std::move(layer_option));
			}
			AppendReaderOptions(source.id, table, children);
			table_function->function = make_uniq<FunctionExpression>(Identifier(table.reader), std::move(children));
			table_function->alias = Identifier(table.name);
			return std::move(table_function);
		}
	}
	if (!matched_namespace.empty()) {
		throw InvalidInputException("open_data_duck: no table '%s' under %s. SELECT table_reference FROM odd.tables "
		                            "lists what this release exposes.",
		                            wanted, matched_namespace);
	}
	return nullptr;
}

//===--------------------------------------------------------------------===//
// open_data_duck storage extension catalog
//===--------------------------------------------------------------------===//

class OpenDataDuckCatalogViewGenerator : public DefaultGenerator {
public:
	OpenDataDuckCatalogViewGenerator(Catalog &catalog, SchemaCatalogEntry &schema)
	    : DefaultGenerator(catalog), schema(schema) {
	}

	unique_ptr<CatalogEntry> CreateDefaultEntry(ClientContext &context, const Identifier &entry_name) override {
		string sql;
		if (entry_name == Identifier("index")) {
			sql = "SELECT * FROM open_data_sources()";
		} else if (entry_name == Identifier("tables")) {
			sql = "SELECT * FROM open_data_tables()";
		} else if (entry_name == Identifier("auth")) {
			sql = "SELECT * FROM open_data_auth()";
		} else {
			return nullptr;
		}

		auto view = make_uniq<CreateViewInfo>();
		view->SetQualifiedName(QualifiedName({Identifier::DefaultSchema()}, entry_name));
		view->sql = sql;
		auto parser = Parser::GetBuiltinParser();
		auto view_info = CreateViewInfo::FromSelect(parser, std::move(view));
		return make_uniq_base<CatalogEntry, ViewCatalogEntry>(catalog, schema, *view_info);
	}

	vector<Identifier> GetDefaultEntries() override {
		return {Identifier("index"), Identifier("tables"), Identifier("auth")};
	}

private:
	SchemaCatalogEntry &schema;
};

static unique_ptr<Catalog> OpenDataDuckStorageAttach(optional_ptr<StorageExtensionInfo> storage_info,
                                                     ClientContext &context, AttachedDatabase &db, const string &name,
                                                     AttachInfo &info, AttachOptions &attach_options) {
	info.path = IN_MEMORY_PATH;
	auto catalog = make_uniq<DuckCatalog>(db);
	catalog->Initialize(false);

	auto system_transaction = CatalogTransaction::GetSystemTransaction(db.GetDatabase());
	auto &schema = catalog->GetSchema(system_transaction, Identifier::DefaultSchema());
	auto &duck_schema = schema.Cast<DuckSchemaEntry>();
	auto &catalog_set = duck_schema.GetCatalogSet(CatalogType::VIEW_ENTRY);
	catalog_set.SetDefaultGenerator(make_uniq<OpenDataDuckCatalogViewGenerator>(*catalog, schema));

	return std::move(catalog);
}

static unique_ptr<TransactionManager> OpenDataDuckStorageTransactionManager(optional_ptr<StorageExtensionInfo> storage_info,
                                                                           AttachedDatabase &db, Catalog &catalog) {
	return make_uniq<DuckTransactionManager>(db);
}

struct OpenDataDuckStorageExtension : StorageExtension {
	OpenDataDuckStorageExtension() {
		attach = OpenDataDuckStorageAttach;
		create_transaction_manager = OpenDataDuckStorageTransactionManager;
	}
};

//===--------------------------------------------------------------------===//
// Registration
//===--------------------------------------------------------------------===//

static void RegisterSourceAuthSettings(ExtensionLoader &loader) {
	auto &config = DBConfig::GetConfig(loader.GetDatabaseInstance());
#ifdef ODD_TEST_HOOKS
	if (!config.HasExtensionOption(Identifier(TEST_SKIP_SQL_POLICY_SETTING))) {
		config.AddExtensionOption(Identifier(TEST_SKIP_SQL_POLICY_SETTING),
		                          "TEST BUILD ONLY: skip the source SQL statement guard and parsed-tree check so "
		                          "tests can prove the isolated discovery instance by itself",
		                          LogicalType::BOOLEAN, Value::BOOLEAN(false));
	}
#endif
	if (!config.HasExtensionOption(Identifier(STRICT_DISCOVERY_SETTING))) {
		config.AddExtensionOption(Identifier(STRICT_DISCOVERY_SETTING),
		                          "Fail odd.tables / open_data_tables() on the first source whose release "
		                          "lookup or table discovery fails instead of listing it as unreachable",
		                          LogicalType::BOOLEAN, Value::BOOLEAN(false));
	}
	for (auto &source : GetEmbeddedRegistry()) {
		if (source.auth_variable.empty()) {
			continue;
		}
		const auto setting_name = Identifier(source.auth_variable);
		if (config.HasExtensionOption(setting_name)) {
			continue;
		}
		config.AddExtensionOption(setting_name, "Secret value for Open Data Duck source " + source.id,
		                          LogicalType::VARCHAR, Value());
	}
}

static void LoadInternal(ExtensionLoader &loader) {
	RegisterSourceAuthSettings(loader);
	loader.RegisterFunction(ScalarFunction("open_data_duck_ping", {}, LogicalType::VARCHAR, OpenDataDuckPingFunction));
	loader.RegisterFunction(
	    ScalarFunction("open_data_duck_version", {}, LogicalType::VARCHAR, OpenDataDuckVersionFunction));
	loader.RegisterFunction(
	    ScalarFunction("open_data_duck_user_agent", {}, LogicalType::VARCHAR, OpenDataDuckUserAgentFunction));
	loader.RegisterFunction(ScalarFunction("open_data_duck_registry_json", {}, LogicalType::VARCHAR,
	                                       OpenDataDuckRegistryJsonFunction));
	loader.RegisterFunction(ScalarFunction("open_data_duck_registry_source_count", {}, LogicalType::INTEGER,
	                                       OpenDataDuckRegistrySourceCountFunction));

	// Issue #32: core registry discovery API. Returns SQL recipes; does not execute sources.
	// Both lookups throw on unknown ids, so they must be marked fallible.
	ScalarFunction open_data_sql("open_data_sql", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                             OpenDataSqlFunction<false>);
	open_data_sql.SetFallible();
	loader.RegisterFunction(open_data_sql);
	ScalarFunction open_data_validation_sql("open_data_validation_sql", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                                        OpenDataSqlFunction<true>);
	open_data_validation_sql.SetFallible();
	loader.RegisterFunction(open_data_validation_sql);

	// Release a `latest` table resolves to: pinned variable, else cached release.latest.resolve_sql.
	ScalarFunction open_data_release("open_data_release", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                                 OpenDataReleaseFunction, OpenDataReleaseBind);
	open_data_release.SetFallible();
	loader.RegisterFunction(open_data_release);
#ifdef ODD_TEST_HOOKS
	ScalarFunction test_force_download_for("odd_test_force_download_for", {LogicalType::VARCHAR},
	                                       LogicalType::BOOLEAN, TestForceDownloadForFunction, OpenDataReleaseBind);
	test_force_download_for.SetFallible();
	loader.RegisterFunction(test_force_download_for);
#endif

	TableFunction sources("open_data_sources", {}, OpenDataSourcesScan, OpenDataSourcesBind, OpenDataSourcesInit);
	loader.RegisterFunction(sources);

	TableFunction search("open_data_search", {LogicalType::VARCHAR}, OpenDataSourcesScan, OpenDataSearchBind,
	                     OpenDataSourcesInit);
	loader.RegisterFunction(search);

	TableFunction tables("open_data_tables", {}, OpenDataTablesScan, OpenDataTablesBind, OpenDataTablesInit);
	loader.RegisterFunction(tables);

	TableFunction auth("open_data_auth", {}, OpenDataAuthScan, OpenDataAuthBind, OpenDataAuthInit);
	loader.RegisterFunction(auth);

	TableFunction nasa_power_daily_point("open_data_nasa_power_daily_point_get", {LogicalType::VARCHAR},
	                                     NasaPowerDailyPointScan, NasaPowerDailyPointBind,
	                                     NasaPowerDailyPointInit);
	loader.RegisterFunction(nasa_power_daily_point);

	TableFunction pxweb_v1_post("open_data_pxweb_v1_post", {LogicalType::VARCHAR, LogicalType::VARCHAR},
	                            PxWebV1PostScan, PxWebV1PostBind, PxWebV1PostInit);
	loader.RegisterFunction(pxweb_v1_post);

	TableFunction arcgis_layer("open_data_arcgis_layer", {LogicalType::VARCHAR}, ArcgisLayerScan, ArcgisLayerBind,
	                           ArcgisLayerInit);
	arcgis_layer.projection_pushdown = true;
	// filter_pushdown stays false so DuckDB re-applies every filter.
	arcgis_layer.pushdown_complex_filter = ArcgisPushdownFilter;
	loader.RegisterFunction(arcgis_layer);

	// Registry-driven WHERE pushdown for API-backed tables (issue #1427). The template and
	// api JSON come from the registry; filters reach the server through pushdown_complex_filter
	// and stay in the plan (filter_pushdown false), so DuckDB re-applies every one of them.
	TableFunction api_query("open_data_api_query", {LogicalType::VARCHAR, LogicalType::VARCHAR}, ApiQueryScan,
	                        ApiQueryBind, ApiQueryInit);
	api_query.projection_pushdown = true;
	api_query.pushdown_complex_filter = ApiQueryPushdownFilter;
	loader.RegisterFunction(api_query);

	// WHERE-clause parameterized series scans (issue #1044). The optimizer hands
	// series_id / time filters to pushdown_complex_filter; init turns them into
	// one bounded API request. filter_pushdown stays false so DuckDB re-applies
	// every filter to the returned rows.
	TableFunction bls_series("open_data_bls_series", {LogicalType::VARCHAR}, SeriesScanRows, BlsSeriesBind,
	                         BlsSeriesInit);
	bls_series.pushdown_complex_filter = SeriesScanPushdownComplexFilter<LogicalTypeId::INTEGER>;
	loader.RegisterFunction(bls_series);

	TableFunction fred_series("open_data_fred_series", {LogicalType::VARCHAR}, SeriesScanRows, FredSeriesBind,
	                          FredSeriesInit);
	fred_series.pushdown_complex_filter = SeriesScanPushdownComplexFilter<LogicalTypeId::DATE>;
	loader.RegisterFunction(fred_series);

	StorageExtension::Register(DBConfig::GetConfig(loader.GetDatabaseInstance()), "open_data_duck",
	                           make_shared_ptr<OpenDataDuckStorageExtension>());
	DBConfig::GetConfig(loader.GetDatabaseInstance()).replacement_scans.emplace_back(OpenDataDuckReplacementScan);
}

void OpenDataDuckExtension::Load(ExtensionLoader &loader) {
	LoadInternal(loader);
}

std::string OpenDataDuckExtension::Name() {
	return "open_data_duck";
}

std::string OpenDataDuckExtension::Version() const {
#ifdef EXT_VERSION_OPEN_DATA_DUCK
	return EXT_VERSION_OPEN_DATA_DUCK;
#else
	return "dev";
#endif
}

} // namespace duckdb

extern "C" {

DUCKDB_CPP_EXTENSION_ENTRY(open_data_duck, loader) {
	duckdb::LoadInternal(loader);
}
}
