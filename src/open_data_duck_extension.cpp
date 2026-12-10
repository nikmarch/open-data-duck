#define DUCKDB_EXTENSION_MAIN

#include "open_data_duck_extension.hpp"
#include "open_data_duck_registry.generated.hpp"
#include "duckdb.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/common/json_document.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/common/vector_operations/unary_executor.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/function/table_function.hpp"
#include "duckdb/function/replacement_scan.hpp"
#include "duckdb/catalog/default/default_views.hpp"
#include "duckdb/catalog/duck_catalog.hpp"
#include "duckdb/catalog/catalog_entry/duck_schema_entry.hpp"
#include "duckdb/catalog/catalog_entry/view_catalog_entry.hpp"
#include "duckdb/main/client_config.hpp"
#include "duckdb/main/config.hpp"
#include "duckdb/main/connection.hpp"
#include "duckdb/main/database.hpp"
#include "duckdb/main/secret/secret_manager.hpp"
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
#include "duckdb/planner/expression/bound_function_expression.hpp"
#include "duckdb/storage/storage_extension.hpp"
#include "duckdb/transaction/duck_transaction_manager.hpp"
#include <duckdb/parser/parsed_data/create_scalar_function_info.hpp>

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <limits>
#include <memory>
#include <mutex>
#include <unordered_map>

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
};

struct OpenDataSource {

	string id;
	string name;
	string source_type;
	string status;
	string authority;
	string license_url;
	string attribution;
	vector<DuckDBExtensionRequirement> extensions;
	//! discovery.namespace: odd.<provider>.<version> prefix of this source's data tables.
	string tables_namespace;
	//! Static table refs from registry metadata, used for catalog browsing before auth is configured.
	vector<OpenDataStaticTable> static_tables;
	//! discovery.discover_sql: SQL returning (name, reader, path) rows, with {release} substituted.
	string tables_discover_sql;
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
	//! Casefolded haystack used by open_data_search(); mirrors odd.registry.Source.search_text().
	string search_text;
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

static void ValidateSourceControlledSql(const string &source_id, const string &purpose, const string &sql) {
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

//! ODD's own identifying User-Agent. Some public hosts (data.cms.gov) reject
//! DuckDB's default agent but accept any agent that names a contact URL.
static string OpenDataDuckUserAgent() {
	return "open-data-duck/" + OpenDataDuckVersionString() + " (+https://github.com/nikmarch/open-data-duck)";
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
		input.options["extra_http_headers"] =
		    Value::MAP(LogicalType::VARCHAR, LogicalType::VARCHAR, {Value("User-Agent")}, {Value(OpenDataDuckUserAgent())});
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

static void EnsureSourceExtensions(Connection &connection, const OpenDataSource &source) {
	for (auto &extension : source.extensions) {
		auto extension_name = ValidateExtensionIdentifier(source.id, "name", extension.name);
		if (extension_name.empty()) {
			continue;
		}
		auto repository_name = ValidateExtensionIdentifier(source.id, "repository", extension.repository);
		string install_sql = "INSTALL " + extension_name;
		if (!repository_name.empty()) {
			install_sql += " FROM " + repository_name;
		}
		auto install_result = connection.Query(install_sql);
		if (install_result->HasError()) {
			throw InvalidInputException(string(SOURCE_EXTENSION_INSTALL_ERROR) + " '%s' for source '%s': %s",
			                            ExtensionDisplayString(extension), source.id, install_result->GetError());
		}
		auto load_result = connection.Query("LOAD " + extension_name);
		if (load_result->HasError()) {
			throw InvalidInputException(string(SOURCE_EXTENSION_LOAD_ERROR) + " '%s' for source '%s': %s",
			                            extension_name, source.id, load_result->GetError());
		}
	}
}

static void EnsureSourceExtensions(ClientContext &context, const OpenDataSource &source) {
	Connection connection(DatabaseInstance::GetDatabase(context));
	EnsureSourceExtensions(connection, source);
	EnsureSourceHttpIdentity(context, source, SecretPersistType::TRANSACTION);
}

static unique_ptr<QueryResult> RunSourceControlledSql(ClientContext &context, const OpenDataSource &source,
                                                     const string &purpose, const string &sql) {
	ValidateSourceControlledSql(source.id, purpose, sql);
	Connection connection(DatabaseInstance::GetDatabase(context));
	// Release resolution and discovery SQL is often a constant SELECT that needs
	// none of the source's reader extensions. Only surface an install/load failure
	// when the SQL itself then fails, so offline catalog reads (open_data_release,
	// odd.tables) keep working without httpfs. Reading the table still installs
	// the extensions strictly at bind time.
	string extension_error;
	try {
		EnsureSourceExtensions(connection, source);
	} catch (InvalidInputException &ex) {
		extension_error = ErrorData(ex).RawMessage();
	}
	connection.context->RunFunctionInTransaction(
	    [&]() { EnsureSourceHttpIdentity(*connection.context, source, SecretPersistType::TEMPORARY); });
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

static string BuildSearchText(const OpenDataSource &source) {
	vector<string> parts {source.id,   source.name,       source.status,      source.source_type,
	                      source.authority, source.license_url, source.attribution};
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

struct OpenDataRegistry {
	string json;
	string source;
	idx_t schema_version = 0;
	vector<OpenDataSource> sources;
};

static idx_t JsonUnsigned(const JSONValue &object, const string &key) {
	auto member = object.GetMember(key);
	if (!member.IsValid()) {
		return 0;
	}
	if (member.GetType() == JSONValueType::UNSIGNED_INTEGER) {
		return static_cast<idx_t>(member.GetUnsignedInteger());
	}
	if (member.GetType() == JSONValueType::SIGNED_INTEGER && member.GetSignedInteger() >= 0) {
		return static_cast<idx_t>(member.GetSignedInteger());
	}
	return 0;
}

static shared_ptr<OpenDataRegistry> ParseRegistryJson(const string &json, const string &source_label, idx_t expected_count = 0) {
	auto document = JSONDocument::Parse(json.c_str(), json.size());
	auto root = document->GetRoot();
	if (!root.IsObject()) {
		throw InvalidInputException("open_data_duck: registry manifest from %s must be a JSON object", source_label);
	}
	auto schema_version = JsonUnsigned(root, "schema_version");
	if (schema_version != static_cast<idx_t>(open_data_duck::REGISTRY_SCHEMA_VERSION)) {
		throw InvalidInputException("open_data_duck: registry manifest from %s uses schema_version %llu, but this extension supports %d",
		                            source_label, (unsigned long long)schema_version, open_data_duck::REGISTRY_SCHEMA_VERSION);
	}
	auto required_capabilities = root.GetMember("required_capabilities");
	if (required_capabilities.IsValid() && required_capabilities.IsArray()) {
		required_capabilities.IterateArray([&](JSONValue item) {
			if (!item.IsString()) {
				throw InvalidInputException("open_data_duck: registry manifest from %s has a non-string capability", source_label);
			}
			auto capability = Stripped(item.GetString());
			if (capability != "registry_v2" && capability != "reader_sql" && capability != "reader_options" &&
			    capability != "table_options" && capability != "auth_api_key") {
				throw InvalidInputException("open_data_duck: registry manifest from %s requires unsupported capability '%s'",
				                            source_label, capability);
			}
		});
	}
	auto sources_value = root.GetMember("sources");
	if (!sources_value.IsValid() || !sources_value.IsArray()) {
		throw InvalidInputException("open_data_duck: registry manifest from %s has no 'sources' array", source_label);
	}

	auto registry = make_shared_ptr<OpenDataRegistry>();
	registry->json = json;
	registry->source = source_label;
	registry->schema_version = schema_version;
	sources_value.IterateArray([&](JSONValue item) {
		OpenDataSource source;
		source.id = JsonString(item, "id");
		source.name = JsonString(item, "name");
		source.source_type = JsonString(item, "source_type");
		source.status = JsonString(item, "status");
		source.authority = JsonString(item, "authority");
		source.license_url = JsonString(item, "license_url");
		source.attribution = JsonString(item, "attribution");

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
		source.search_text = BuildSearchText(source);
		registry->sources.push_back(std::move(source));
	});

	if (expected_count > 0 && registry->sources.size() != static_cast<size_t>(expected_count)) {
		throw InternalException("open_data_duck: embedded registry declares %d sources but JSON has %llu",
		                        open_data_duck::REGISTRY_SOURCE_COUNT, (unsigned long long)registry->sources.size());
	}
	return registry;
}

static shared_ptr<const OpenDataRegistry> GetEmbeddedRegistry() {
	static const auto registry = ParseRegistryJson(string(open_data_duck::REGISTRY_JSON), "embedded",
	                                             open_data_duck::REGISTRY_SOURCE_COUNT);
	return registry;
}

static string CurrentSettingString(ClientContext &context, const string &name) {
	Value value;
	if (context.TryGetCurrentSetting(Identifier(name), value) && !value.IsNull()) {
		return Stripped(value.ToString());
	}
	return string();
}

static shared_ptr<const OpenDataRegistry> GetActiveRegistry(ClientContext &context) {
	auto mode = StringUtil::Lower(CurrentSettingString(context, "odd_registry_mode"));
	if (mode.empty() || mode == "embedded") {
		return GetEmbeddedRegistry();
	}
	if (mode != "manifest" && mode != "latest" && mode != "pinned") {
		throw InvalidInputException("open_data_duck: odd_registry_mode must be one of embedded, manifest, latest, or pinned");
	}
	auto manifest_json = CurrentSettingString(context, "odd_registry_manifest_json");
	if (manifest_json.empty()) {
		throw InvalidInputException("open_data_duck: odd_registry_mode=%s requires odd_registry_manifest_json", mode);
	}
	auto manifest_url = CurrentSettingString(context, "odd_registry_manifest_url");
	auto source_label = manifest_url.empty() ? string("manifest") : manifest_url;
	static std::mutex cache_lock;
	static std::unordered_map<string, shared_ptr<const OpenDataRegistry>> cache;
	auto cache_key = mode + "\n" + source_label + "\n" + manifest_json;
	{
		std::lock_guard<std::mutex> guard(cache_lock);
		auto entry = cache.find(cache_key);
		if (entry != cache.end()) {
			return entry->second;
		}
	}
	auto parsed = ParseRegistryJson(manifest_json, source_label);
	std::lock_guard<std::mutex> guard(cache_lock);
	cache[cache_key] = parsed;
	return parsed;
}

static const OpenDataSource *FindSource(const OpenDataRegistry &registry, const string &source_id) {
	for (auto &source : registry.sources) {
		if (source.id == source_id) {
			return &source;
		}
	}
	return nullptr;
}

static const OpenDataSource &FindSourceOrThrow(const OpenDataRegistry &registry, const string &source_id) {
	auto source = FindSource(registry, source_id);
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

	static std::mutex cache_lock;
	static std::unordered_map<string, DiscoveredTables> cache;
	{
		std::lock_guard<std::mutex> guard(cache_lock);
		auto entry = cache.find(cache_key);
		if (entry != cache.end()) {
			return entry->second;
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
		result.tables.push_back(std::move(table));
	}

	std::lock_guard<std::mutex> guard(cache_lock);
	cache[cache_key] = result;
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

struct OpenDataContextBindData : public FunctionData {
	explicit OpenDataContextBindData(ClientContext &context) : context(context.shared_from_this()) {
	}

	weak_ptr<ClientContext> context;

	unique_ptr<FunctionData> Copy() const override {
		auto result = make_uniq<OpenDataContextBindData>(*context.lock());
		return std::move(result);
	}
	bool Equals(const FunctionData &other) const override {
		return true;
	}
};

static unique_ptr<FunctionData> OpenDataContextBind(BindScalarFunctionInput &input) {
	return make_uniq<OpenDataContextBindData>(input.GetClientContext());
}

static ClientContext &BoundClientContext(ExpressionState &state, const string &function_name) {
	auto &bind_data = state.expr.Cast<BoundFunctionExpression>().BindInfo()->Cast<OpenDataContextBindData>();
	auto context = bind_data.context.lock();
	if (!context) {
		throw InternalException("open_data_duck: %s lost its client context", function_name);
	}
	return *context;
}

// Active registry contract (issue #269). The compiled embedded registry remains
// the offline fallback, while compatible runtime manifests can override it.
static void OpenDataDuckRegistryJsonFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<string_t>(result);
	auto registry = GetActiveRegistry(BoundClientContext(state, "open_data_duck_registry_json()"));
	data[0] = StringVector::AddString(result, registry->json);
}

static void OpenDataDuckRegistrySourceCountFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<int32_t>(result);
	auto registry = GetActiveRegistry(BoundClientContext(state, "open_data_duck_registry_source_count()"));
	data[0] = static_cast<int32_t>(registry->sources.size());
}

static void OpenDataRegistrySourceFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<string_t>(result);
	auto registry = GetActiveRegistry(BoundClientContext(state, "open_data_registry_source()"));
	data[0] = StringVector::AddString(result, registry->source);
}

static void OpenDataRegistryVersionFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	result.SetVectorType(VectorType::CONSTANT_VECTOR);
	auto data = ConstantVector::GetData<int32_t>(result);
	auto registry = GetActiveRegistry(BoundClientContext(state, "open_data_registry_version()"));
	data[0] = static_cast<int32_t>(registry->schema_version);
}

template <bool VALIDATION>
static void OpenDataSqlFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto registry = GetActiveRegistry(BoundClientContext(state, VALIDATION ? "open_data_validation_sql()" : "open_data_sql()"));
	UnaryExecutor::Execute<string_t, string_t>(args.data[0], result, args.size(), [&](string_t source_id) {
		const string id = source_id.GetString();
		return StringVector::AddString(result, RenderSourceSql(FindSourceOrThrow(*registry, id), VALIDATION));
	});
}

static void OpenDataReleaseFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto &context = BoundClientContext(state, "open_data_release()");
	auto registry = GetActiveRegistry(context);
	UnaryExecutor::Execute<string_t, string_t>(args.data[0], result, args.size(), [&](string_t source_id) {
		const string id = source_id.GetString();
		return StringVector::AddString(result, ResolveRelease(context, FindSourceOrThrow(*registry, id)));
	});
}

//===--------------------------------------------------------------------===//
// Table functions: open_data_sources() and open_data_search(query)
//===--------------------------------------------------------------------===//

struct OpenDataSourcesBindData : public TableFunctionData {
	shared_ptr<const OpenDataRegistry> registry;
	vector<idx_t> selected;
};

struct OpenDataSourcesGlobalState : public GlobalTableFunctionState {
	idx_t offset = 0;

	idx_t MaxThreads() const override {
		return 1;
	}
};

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
}

static unique_ptr<FunctionData> OpenDataSourcesBind(ClientContext &context, TableFunctionBindInput &input,
                                                    vector<LogicalType> &return_types, vector<Identifier> &names) {
	DefineSourceColumns(return_types, names);
	auto result = make_uniq<OpenDataSourcesBindData>();
	result->registry = GetActiveRegistry(context);
	for (idx_t i = 0; i < result->registry->sources.size(); i++) {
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

	// Same matching rule as `odd search`: every whitespace-separated term must appear
	// (case-insensitively) in the source's search text. The CLI's --type/--status
	// filters map to plain SQL: WHERE source_type = ... AND status = ...
	vector<string> terms;
	for (auto &term : StringUtil::Split(StringValue::Get(input.inputs[0]), ' ')) {
		auto stripped = Stripped(term);
		if (!stripped.empty()) {
			terms.push_back(StringUtil::Lower(stripped));
		}
	}

	auto result = make_uniq<OpenDataSourcesBindData>();
	result->registry = GetActiveRegistry(context);
	for (idx_t i = 0; i < result->registry->sources.size(); i++) {
		auto &source = result->registry->sources[i];
		bool matches = true;
		for (auto &term : terms) {
			if (!StringUtil::Contains(source.search_text, term)) {
				matches = false;
				break;
			}
		}
		if (matches) {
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

static void OpenDataSourcesScan(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<OpenDataSourcesBindData>();
	auto &state = data_p.global_state->Cast<OpenDataSourcesGlobalState>();
	auto &registry = bind_data.registry->sources;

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
		count++;
	}
}

//===--------------------------------------------------------------------===//
// open_data_auth()
//===--------------------------------------------------------------------===//

struct OpenDataAuthBindData : public TableFunctionData {
	shared_ptr<const OpenDataRegistry> registry;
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
	result->registry = GetActiveRegistry(context);
	for (idx_t i = 0; i < result->registry->sources.size(); i++) {
		if (!result->registry->sources[i].auth_type.empty()) {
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
	auto &registry = bind_data.registry->sources;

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
	auto registry = GetActiveRegistry(context);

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

		if (state.source_index >= registry->sources.size()) {
			break;
		}

		auto &source = registry->sources[state.source_index++];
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

static void ValidatePxWebV1PostUrl(const string &url) {
	auto lower = StringUtil::Lower(Stripped(url));
	if (!StringUtil::StartsWith(lower, "https://")) {
		throw InvalidInputException("open_data_duck: open_data_pxweb_v1_post() only accepts https:// table URLs");
	}
	if (!StringUtil::Contains(lower, "/api/v1/")) {
		throw InvalidInputException(
		    "open_data_duck: open_data_pxweb_v1_post() table URL must contain /api/v1/ (PxWeb API v1)");
	}
	if (!StringUtil::EndsWith(lower, ".px")) {
		throw InvalidInputException("open_data_duck: open_data_pxweb_v1_post() table URL must end with .px");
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

static unique_ptr<TableFunctionRef> TableFunctionReplacement(const string &function_name, const string &alias) {
	auto table_function = make_uniq<TableFunctionRef>();
	vector<unique_ptr<ParsedExpression>> children;
	table_function->function = make_uniq<FunctionExpression>(Identifier(function_name), std::move(children));
	table_function->alias = Identifier(alias);
	return table_function;
}

static unique_ptr<TableRef> SqlQueryReplacement(ClientContext &context, const OpenDataSource &source,
                                               const OpenDataTable &table) {
	ValidateSourceControlledSql(source.id, "table SQL", table.path);
	EnsureSourceExtensions(context, source);
	auto parser = Parser(context);
	auto statement = make_uniq<SelectStatement>();
	statement->node = parser.ParseSelectNode(ResolveAuthenticatedSql(context, source, table.path));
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
	for (auto &source : GetActiveRegistry(context)->sources) {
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
			auto table_function = make_uniq<TableFunctionRef>();
			vector<FunctionArgument> children;
			children.emplace_back(ConstantExpression::String(ResolveAuthenticatedPath(context, source, table.path)));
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
	if (!config.HasExtensionOption(Identifier(STRICT_DISCOVERY_SETTING))) {
		config.AddExtensionOption(Identifier(STRICT_DISCOVERY_SETTING),
		                          "Fail odd.tables / open_data_tables() on the first source whose release "
		                          "lookup or table discovery fails instead of listing it as unreachable",
		                          LogicalType::BOOLEAN, Value::BOOLEAN(false));
	}
	for (auto &source : GetEmbeddedRegistry()->sources) {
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

static void RegisterRegistrySettings(ExtensionLoader &loader) {
	auto &config = DBConfig::GetConfig(loader.GetDatabaseInstance());
	if (!config.HasExtensionOption(Identifier("odd_registry_mode"))) {
		config.AddExtensionOption(Identifier("odd_registry_mode"),
		                          "Open Data Duck registry mode: embedded, manifest, latest, or pinned",
		                          LogicalType::VARCHAR, Value("embedded"));
	}
	if (!config.HasExtensionOption(Identifier("odd_registry_manifest_json"))) {
		config.AddExtensionOption(Identifier("odd_registry_manifest_json"),
		                          "Compatible Open Data Duck registry manifest JSON used when odd_registry_mode is not embedded",
		                          LogicalType::VARCHAR, Value());
	}
	if (!config.HasExtensionOption(Identifier("odd_registry_manifest_url"))) {
		config.AddExtensionOption(Identifier("odd_registry_manifest_url"),
		                          "Human-readable source URL for the active Open Data Duck registry manifest",
		                          LogicalType::VARCHAR, Value());
	}
}

static void LoadInternal(ExtensionLoader &loader) {
	RegisterRegistrySettings(loader);
	RegisterSourceAuthSettings(loader);
	loader.RegisterFunction(ScalarFunction("open_data_duck_ping", {}, LogicalType::VARCHAR, OpenDataDuckPingFunction));
	loader.RegisterFunction(
	    ScalarFunction("open_data_duck_version", {}, LogicalType::VARCHAR, OpenDataDuckVersionFunction));
	ScalarFunction registry_json("open_data_duck_registry_json", {}, LogicalType::VARCHAR,
	                             OpenDataDuckRegistryJsonFunction, OpenDataContextBind);
	registry_json.SetFallible();
	loader.RegisterFunction(registry_json);
	ScalarFunction registry_source_count("open_data_duck_registry_source_count", {}, LogicalType::INTEGER,
	                                     OpenDataDuckRegistrySourceCountFunction, OpenDataContextBind);
	registry_source_count.SetFallible();
	loader.RegisterFunction(registry_source_count);
	ScalarFunction registry_source("open_data_registry_source", {}, LogicalType::VARCHAR,
	                               OpenDataRegistrySourceFunction, OpenDataContextBind);
	registry_source.SetFallible();
	loader.RegisterFunction(registry_source);
	ScalarFunction registry_version("open_data_registry_version", {}, LogicalType::INTEGER,
	                                OpenDataRegistryVersionFunction, OpenDataContextBind);
	registry_version.SetFallible();
	loader.RegisterFunction(registry_version);

	// Issue #32: core registry discovery API. Returns SQL recipes; does not execute sources.
	// Both lookups throw on unknown ids, so they must be marked fallible.
	ScalarFunction open_data_sql("open_data_sql", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                             OpenDataSqlFunction<false>, OpenDataContextBind);
	open_data_sql.SetFallible();
	loader.RegisterFunction(open_data_sql);
	ScalarFunction open_data_validation_sql("open_data_validation_sql", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                                        OpenDataSqlFunction<true>, OpenDataContextBind);
	open_data_validation_sql.SetFallible();
	loader.RegisterFunction(open_data_validation_sql);

	// Release a `latest` table resolves to: pinned variable, else cached release.latest.resolve_sql.
	ScalarFunction open_data_release("open_data_release", {LogicalType::VARCHAR}, LogicalType::VARCHAR,
	                                 OpenDataReleaseFunction, OpenDataContextBind);
	open_data_release.SetFallible();
	loader.RegisterFunction(open_data_release);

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
