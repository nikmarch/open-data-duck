#include "source_sql_policy.hpp"

#include "duckdb/catalog/catalog.hpp"
#include "duckdb/catalog/catalog_entry/schema_catalog_entry.hpp"
#include "duckdb/catalog/catalog_search_path.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/common/unordered_set.hpp"
#include "duckdb/parser/expression/list.hpp"
#include "duckdb/main/client_data.hpp"
#include "duckdb/parser/parsed_expression_iterator.hpp"
#include "duckdb/parser/parser.hpp"
#include "duckdb/parser/query_node/recursive_cte_node.hpp"
#include "duckdb/parser/query_node/select_node.hpp"
#include "duckdb/parser/query_node/set_operation_node.hpp"
#include "duckdb/parser/statement/select_statement.hpp"
#include "duckdb/parser/tableref/list.hpp"

namespace duckdb {

//! Table functions that open a file or URL. Their first argument must be a remote URL.
static const unordered_set<string> REMOTE_READERS = {"glob",
                                                     "open_data_api_query",
                                                     "open_data_arcgis_layer",
                                                     "open_data_bls_series",
                                                     "open_data_fred_series",
                                                     "open_data_nasa_power_daily_point_get",
                                                     "open_data_pxweb_v1_post",
                                                     "read_blob",
                                                     "read_csv",
                                                     "read_csv_auto",
                                                     "read_json",
                                                     "read_json_auto",
                                                     "read_json_objects",
                                                     "read_ndjson",
                                                     "read_ndjson_auto",
                                                     "read_parquet",
                                                     "read_sparql",
                                                     "read_text",
                                                     "read_xlsx",
                                                     "st_read",
                                                     "st_readosm"};

//! Table functions that only produce rows from their arguments.
static const unordered_set<string> PURE_TABLE_FUNCTIONS = {"generate_series", "json_each", "json_tree", "range",
                                                           "unnest"};

//! Named reader arguments. Options that name another file, or create tables (store_rejects), stay out.
static const unordered_set<string> READER_OPTIONS = {
    "all_varchar",     "auto_detect",       "columns",       "comment",       "compression",         "dateformat",
    "decimal_separator", "delim",           "encoding",      "escape",        "filename",            "format",
    "header",          "hive_partitioning", "ignore_errors", "layer",         "max_line_size",       "maximum_object_size",
    "names",           "new_line",          "normalize_names", "null_padding", "nullstr",            "quote",
    "range",           "records",           "sample_size",   "sep",           "sheet",               "skip",
    "strict_mode",     "timestampformat",   "types",         "union_by_name"};

//! Scalar functions that see the caller's session, or change state.
static const unordered_set<string> BLOCKED_FUNCTIONS = {
    "current_catalog", "current_connection_id", "current_database", "current_query", "current_query_id",
    "current_schema", "current_schemas", "current_setting", "current_transaction_id", "currval", "format_type",
    "get_block_size", "getenv", "getvariable", "in_search_path", "nextval", "pg_get_constraintdef", "pg_get_expr",
    "pg_get_viewdef", "setval", "txid_current", "write_log"};

//! DuckDB extensions a source may declare.
static const unordered_set<string> ALLOWED_EXTENSIONS = {"encodings", "excel",   "httpfs", "parquet",
                                                         "rdf",       "spatial", "stac",   "zipfs"};

//! The one source that may read repository test files, and the only directory it may read.
static constexpr const char *FIXTURE_SOURCE_ID = "open-data-duck.csv-reader-options-fixture";
static constexpr const char *FIXTURE_PREFIX = "test/fixtures/";

//! Plain-http exceptions, by source id and host. Upstream offers no https for these.
static bool IsHttpException(const string &source_id, const string &host) {
	return source_id == "gdelt.events" && host == "data.gdeltproject.org";
}

static bool IsHost(const string &host) {
	auto colon = host.find(':');
	auto name = host.substr(0, colon);
	if (name.empty()) {
		return false;
	}
	for (auto c : name) {
		if (!StringUtil::CharacterIsAlphaNumeric(c) && c != '.' && c != '-') {
			return false;
		}
	}
	if (colon == string::npos) {
		return true;
	}
	auto port = host.substr(colon + 1);
	for (auto c : port) {
		if (!StringUtil::CharacterIsDigit(c)) {
			return false;
		}
	}
	return !port.empty();
}

static void StripPrefix(string &value, const string &prefix) {
	if (StringUtil::StartsWith(value, prefix)) {
		value = value.substr(prefix.size());
	}
}

bool SourceSqlPolicy::IsAllowedUrl(const string &source_id, const string &url) {
	if (source_id == FIXTURE_SOURCE_ID && StringUtil::StartsWith(url, FIXTURE_PREFIX) &&
	    !StringUtil::Contains(url, "..")) {
		return true;
	}
	// GDAL chains its prefixes as /vsizip/vsicurl/https://..., so /vsizip keeps the next slash.
	auto rest = url;
	StripPrefix(rest, "zip://");
	StripPrefix(rest, "/vsizip");
	StripPrefix(rest, "/vsicurl/");
	auto separator = rest.find("://");
	if (separator == string::npos) {
		return false;
	}
	auto scheme = rest.substr(0, separator);
	auto remainder = rest.substr(separator + 3);
	auto slash = remainder.find('/');
	if (slash == string::npos) {
		return false;
	}
	auto host = remainder.substr(0, slash);
	if (!IsHost(host)) {
		return false;
	}
	return scheme == "https" || scheme == "s3" || (scheme == "http" && IsHttpException(source_id, host));
}

//! Whether every URL the expression can produce starts with a literal, allowed remote host.
static bool IsRemoteUrlExpression(const string &source_id, const ParsedExpression &expr) {
	switch (expr.GetExpressionClass()) {
	case ExpressionClass::CONSTANT: {
		auto &literal = expr.Cast<ConstantExpression>().GetLiteral();
		return literal.kind == LiteralKind::STRING && SourceSqlPolicy::IsAllowedUrl(source_id, literal.text);
	}
	case ExpressionClass::CASE: {
		auto &case_expr = expr.Cast<CaseExpression>();
		for (auto &check : case_expr.CaseChecks()) {
			if (!IsRemoteUrlExpression(source_id, *check.then_expr)) {
				return false;
			}
		}
		return IsRemoteUrlExpression(source_id, case_expr.Else());
	}
	case ExpressionClass::FUNCTION: {
		auto &function = expr.Cast<FunctionExpression>();
		auto name = StringUtil::Lower(function.FunctionName().GetIdentifierName());
		auto &arguments = function.GetArguments();
		if (name == "||" && !arguments.empty()) {
			// Only the literal start matters: IsAllowedUrl wants the whole host inside it.
			// It must be a string, because || also joins lists and would hide the other paths.
			auto &start = arguments[0].GetExpression();
			bool is_string = start.GetExpressionClass() == ExpressionClass::CONSTANT ||
			                 (start.GetExpressionClass() == ExpressionClass::FUNCTION &&
			                  start.Cast<FunctionExpression>().FunctionName().GetIdentifierName() == "||");
			return is_string && IsRemoteUrlExpression(source_id, start);
		}
		if (name == "list_value" && !arguments.empty()) {
			for (auto &argument : arguments) {
				if (!IsRemoteUrlExpression(source_id, argument.GetExpression())) {
					return false;
				}
			}
			return true;
		}
		if (name == "list_transform" && arguments.size() == 2 &&
		    arguments[1].GetExpression().GetExpressionClass() == ExpressionClass::LAMBDA) {
			return IsRemoteUrlExpression(source_id, arguments[1].GetExpression().Cast<LambdaExpression>().Right());
		}
		return false;
	}
	default:
		return false;
	}
}

//! Walks a parsed query. Query nodes and table references it does not recognise are refused.
class SourceSqlWalker {
public:
	SourceSqlWalker(ClientContext &context, const string &source_id, const string &purpose)
	    : context(context), source_id(source_id), purpose(purpose) {
	}

	void WalkQuery(QueryNode &node, identifier_set_t scope) {
		for (auto &entry : node.cte_map.map) {
			// A CTE sees only the CTEs before it; its own name still means a catalog table.
			auto &cte = *entry.second;
			if (!cte.query_node) {
				Refuse("may only contain SELECT queries");
			}
			WalkQuery(*cte.query_node, scope);
			WalkAll(cte.key_targets, scope);
			WalkAll(cte.payload_aggregates, scope);
			scope.insert(entry.first);
		}
		switch (node.type) {
		case QueryNodeType::SELECT_NODE: {
			auto &select = node.Cast<SelectNode>();
			WalkAll(select.select_list, scope);
			WalkAll(select.groups.group_expressions, scope);
			WalkOptional(select.where_clause, scope);
			WalkOptional(select.having, scope);
			WalkOptional(select.qualify, scope);
			if (select.from_table) {
				WalkTable(*select.from_table, scope);
			}
			break;
		}
		case QueryNodeType::SET_OPERATION_NODE:
			for (auto &child : node.Cast<SetOperationNode>().children) {
				WalkQuery(*child, scope);
			}
			break;
		case QueryNodeType::RECURSIVE_CTE_NODE: {
			auto &recursive = node.Cast<RecursiveCTENode>();
			WalkQuery(*recursive.left, scope);
			WalkAll(recursive.key_targets, scope);
			auto recursive_scope = scope;
			recursive_scope.insert(recursive.ctename);
			WalkQuery(*recursive.right, recursive_scope);
			break;
		}
		default:
			Refuse("may only contain SELECT queries");
		}
		ParsedExpressionIterator::EnumerateQueryNodeModifiers(
		    node, [&](unique_ptr<ParsedExpression> &child) { WalkExpression(*child, scope); });
	}

private:
	ClientContext &context;
	const string &source_id;
	const string &purpose;

	[[noreturn]] void Refuse(const string &reason) const {
		throw InvalidInputException("open_data_duck: source '%s' %s SQL %s", source_id, purpose, reason);
	}

	void WalkAll(vector<unique_ptr<ParsedExpression>> &expressions, const identifier_set_t &scope) {
		for (auto &expression : expressions) {
			WalkExpression(*expression, scope);
		}
	}

	void WalkOptional(unique_ptr<ParsedExpression> &expression, const identifier_set_t &scope) {
		if (expression) {
			WalkExpression(*expression, scope);
		}
	}

	void CheckFunctionName(const QualifiedName &name, CatalogType type) const {
		if (!name.Catalog().empty() || !name.Schema().empty()) {
			Refuse("may not call schema-qualified function '" + name.Name().GetIdentifierName() + "'");
		}
		// Built-in and extension functions live in the system catalog. A match anywhere else is a macro
		// of the user, which may read the user's tables. Catalog::GetEntry would autoload extensions, so
		// walk the search path instead.
		for (auto &path : ClientData::Get(context).catalog_search_path->Get()) {
			auto catalog = Catalog::GetCatalogEntry(context, path.GetCatalog());
			if (!catalog || catalog->IsSystemCatalog()) {
				continue;
			}
			auto schema = catalog->GetSchema(context, path.GetSchema(), OnEntryNotFound::RETURN_NULL);
			if (schema && schema->LookupEntry(catalog->GetCatalogTransaction(context),
			                                  EntryLookupInfo(type, QualifiedName(name.Name())))) {
				Refuse("may not call user-defined function '" + name.Name().GetIdentifierName() + "'");
			}
		}
	}

	void CheckScalarFunction(const QualifiedName &name) const {
		CheckFunctionName(name, CatalogType::SCALAR_FUNCTION_ENTRY);
		auto function_name = StringUtil::Lower(name.Name().GetIdentifierName());
		if (BLOCKED_FUNCTIONS.count(function_name)) {
			Refuse("may not call '" + function_name + "'");
		}
	}

	void WalkExpression(ParsedExpression &expr, const identifier_set_t &scope) {
		switch (expr.GetExpressionClass()) {
		case ExpressionClass::FUNCTION:
			CheckScalarFunction(expr.Cast<FunctionExpression>().GetQualifiedName());
			break;
		case ExpressionClass::WINDOW:
			CheckScalarFunction(expr.Cast<WindowExpression>().GetQualifiedName());
			break;
		case ExpressionClass::SUBQUERY:
			// ParsedExpressionIterator does not descend into the subquery itself.
			WalkQuery(*expr.Cast<SubqueryExpression>().SubqueryMutable()->node, scope);
			break;
		default:
			break;
		}
		WalkChildren(expr, scope);
	}

	void WalkChildren(ParsedExpression &expr, const identifier_set_t &scope) {
		for (auto &child : expr.ChildrenMutable()) {
			WalkExpression(*child, scope);
		}
	}

	void WalkTable(TableRef &ref, const identifier_set_t &scope) {
		switch (ref.type) {
		case TableReferenceType::EMPTY_FROM:
			break;
		case TableReferenceType::BASE_TABLE: {
			auto &table = ref.Cast<BaseTableRef>();
			auto &name = table.GetQualifiedName();
			if (!name.Catalog().empty() || !name.Schema().empty() || table.at_clause ||
			    scope.find(name.Name()) == scope.end()) {
				Refuse("reads table '" + name.Name().GetIdentifierName() + "', which is not a CTE of the query");
			}
			break;
		}
		case TableReferenceType::SUBQUERY:
			WalkQuery(*ref.Cast<SubqueryRef>().subquery->node, scope);
			break;
		case TableReferenceType::JOIN: {
			auto &join = ref.Cast<JoinRef>();
			WalkTable(*join.left, scope);
			WalkTable(*join.right, scope);
			WalkOptional(join.condition, scope);
			WalkOptional(join.ranking_expression, scope);
			WalkAll(join.duplicate_eliminated_columns, scope);
			break;
		}
		case TableReferenceType::EXPRESSION_LIST:
			for (auto &row : ref.Cast<ExpressionListRef>().values) {
				WalkAll(row, scope);
			}
			break;
		case TableReferenceType::PIVOT: {
			auto &pivot = ref.Cast<PivotRef>();
			WalkTable(*pivot.source, scope);
			WalkAll(pivot.aggregates, scope);
			for (auto &column : pivot.pivots) {
				if (!column.pivot_enum.empty()) {
					Refuse("may not pivot on an enum type");
				}
				WalkAll(column.pivot_expressions, scope);
				for (auto &entry : column.entries) {
					WalkOptional(entry.expr, scope);
				}
				if (column.subquery) {
					WalkQuery(*column.subquery, scope);
				}
			}
			break;
		}
		case TableReferenceType::TABLE_FUNCTION:
			WalkTableFunction(ref.Cast<TableFunctionRef>(), scope);
			break;
		default:
			Refuse("uses an unsupported table expression");
		}
	}

	void WalkTableFunction(TableFunctionRef &ref, const identifier_set_t &scope) {
		if (ref.subquery) {
			WalkQuery(*ref.subquery->node, scope);
		}
		if (!ref.function || ref.function->GetExpressionClass() != ExpressionClass::FUNCTION) {
			Refuse("uses an unsupported table expression");
		}
		auto &function = ref.function->Cast<FunctionExpression>();
		CheckFunctionName(function.GetQualifiedName(), CatalogType::TABLE_FUNCTION_ENTRY);
		auto name = StringUtil::Lower(function.FunctionName().GetIdentifierName());
		if (REMOTE_READERS.count(name)) {
			CheckReaderArguments(name, function);
		} else if (!PURE_TABLE_FUNCTIONS.count(name)) {
			Refuse("may not call table function '" + name + "'");
		}
		WalkChildren(function, scope);
	}

	//! Named arguments arrive as `name := value` or as the comparison `name = value`.
	static string OptionName(const FunctionArgument &argument) {
		if (argument.HasName()) {
			return StringUtil::Lower(argument.GetName().GetIdentifierName());
		}
		auto &expr = argument.GetExpression();
		if (expr.GetExpressionType() != ExpressionType::COMPARE_EQUAL) {
			return string();
		}
		auto &left = expr.Cast<ComparisonExpression>().Left();
		if (left.GetExpressionClass() != ExpressionClass::COLUMN_REF) {
			return string();
		}
		return StringUtil::Lower(left.Cast<ColumnRefExpression>().ColumnNames().back().GetIdentifierName());
	}

	void CheckReaderArguments(const string &name, const FunctionExpression &function) const {
		bool found_url = false;
		for (auto &argument : function.GetArguments()) {
			auto option = OptionName(argument);
			if (!option.empty()) {
				if (!READER_OPTIONS.count(option)) {
					Refuse("may not pass option '" + option + "' to '" + name + "'");
				}
				continue;
			}
			if (!found_url && !IsRemoteUrlExpression(source_id, argument.GetExpression())) {
				Refuse("may only pass a literal remote URL to '" + name + "'");
			}
			found_url = true;
		}
		if (!found_url) {
			Refuse("may only pass a literal remote URL to '" + name + "'");
		}
	}
};

unique_ptr<QueryNode> SourceSqlPolicy::ParseQuery(ClientContext &context, const string &source_id,
                                                  const string &purpose, const string &sql) {
	Parser parser(context);
	parser.ParseQuery(sql);
	if (parser.statements.size() != 1 || parser.statements[0]->type != StatementType::SELECT_STATEMENT) {
		throw InvalidInputException("open_data_duck: source '%s' %s SQL must be a single SELECT query", source_id,
		                            purpose);
	}
	auto node = std::move(parser.statements[0]->Cast<SelectStatement>().node);
	SourceSqlWalker(context, source_id, purpose).WalkQuery(*node, identifier_set_t());
	return node;
}

void SourceSqlPolicy::CheckTable(const string &source_id, const string &table_name, const string &reader,
                                 const string &path) {
	if (!REMOTE_READERS.count(StringUtil::Lower(reader))) {
		throw InvalidInputException("open_data_duck: source '%s' table '%s' uses unlisted reader '%s'", source_id,
		                            table_name, reader);
	}
	if (!IsAllowedUrl(source_id, path)) {
		throw InvalidInputException("open_data_duck: source '%s' table '%s' path is not an allowed remote URL",
		                            source_id, table_name);
	}
}

void SourceSqlPolicy::CheckExtension(const string &source_id, const string &extension_name) {
	if (!ALLOWED_EXTENSIONS.count(extension_name)) {
		throw InvalidInputException("open_data_duck: source '%s' declares unlisted DuckDB extension '%s'", source_id,
		                            extension_name);
	}
}

} // namespace duckdb
