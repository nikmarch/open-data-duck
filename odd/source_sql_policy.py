"""What source-controlled SQL may read. Mirrors src/source_sql_policy.cpp.

The checks run on DuckDB's own parse tree, never on words. The extension also refuses functions
that resolve to the user's own macros, which only it can see. tests/test_source_sql_policy.py
keeps the lists here and in C++ identical.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

import duckdb

#: Table functions that open a file or URL. Their first argument must be a remote URL.
REMOTE_READERS = frozenset(
    {
        "glob",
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
        "st_readosm",
    }
)

#: Table functions that only produce rows from their arguments.
PURE_TABLE_FUNCTIONS = frozenset({"generate_series", "json_each", "json_tree", "range", "unnest"})

#: Named reader arguments. Options that name another file, or create tables (store_rejects), stay out.
READER_OPTIONS = frozenset(
    {
        "all_varchar",
        "auto_detect",
        "columns",
        "comment",
        "compression",
        "dateformat",
        "decimal_separator",
        "delim",
        "encoding",
        "escape",
        "filename",
        "format",
        "header",
        "hive_partitioning",
        "ignore_errors",
        "layer",
        "max_line_size",
        "maximum_object_size",
        "names",
        "new_line",
        "normalize_names",
        "null_padding",
        "nullstr",
        "quote",
        "range",
        "records",
        "sample_size",
        "sep",
        "sheet",
        "skip",
        "strict_mode",
        "timestampformat",
        "types",
        "union_by_name",
    }
)

#: Scalar functions that see the caller's session, or change state.
BLOCKED_FUNCTIONS = frozenset(
    {
        "current_catalog",
        "current_connection_id",
        "current_database",
        "current_query",
        "current_query_id",
        "current_schema",
        "current_schemas",
        "current_setting",
        "current_transaction_id",
        "currval",
        "format_type",
        "get_block_size",
        "getenv",
        "getvariable",
        "in_search_path",
        "nextval",
        "pg_get_constraintdef",
        "pg_get_expr",
        "pg_get_viewdef",
        "setval",
        "txid_current",
        "write_log",
    }
)

#: DuckDB extensions a source may declare.
ALLOWED_EXTENSIONS = frozenset({"encodings", "excel", "httpfs", "parquet", "rdf", "spatial", "stac", "zipfs"})

#: Plain-http exceptions, by source id and host. Upstream offers no https for these.
HTTP_EXCEPTIONS: dict[str, frozenset[str]] = {"gdelt.events": frozenset({"data.gdeltproject.org"})}

#: The one source that may read repository test files, and the only directory it may read.
FIXTURE_SOURCE_ID = "open-data-duck.csv-reader-options-fixture"
FIXTURE_PREFIX = "test/fixtures/"

_HOST = re.compile(r"[A-Za-z0-9.-]+(:[0-9]+)?\Z")
_QUERY_NODES = frozenset({"SELECT_NODE", "SET_OPERATION_NODE", "RECURSIVE_CTE_NODE"})


class SourceSqlError(ValueError):
    """Source SQL reaches for something outside the allowed boundary."""


def is_allowed_url(source_id: str, url: str) -> bool:
    """True when url (or the literal start of a computed one) names a complete remote host."""
    if source_id == FIXTURE_SOURCE_ID and url.startswith(FIXTURE_PREFIX) and ".." not in url:
        return True
    # GDAL chains its prefixes as /vsizip/vsicurl/https://..., so /vsizip keeps the next slash.
    rest = url.removeprefix("zip://").removeprefix("/vsizip").removeprefix("/vsicurl/")
    scheme, separator, remainder = rest.partition("://")
    if not separator:
        return False
    host, slash, _ = remainder.partition("/")
    if not slash or not _HOST.match(host):
        return False
    if scheme in ("https", "s3"):
        return True
    return scheme == "http" and host in HTTP_EXCEPTIONS.get(source_id, frozenset())


def is_allowed_table(source_id: str, reader: str, path: str) -> bool:
    """True when a non-sql discovery row pairs a listed reader with a remote path."""
    return reader.lower() in REMOTE_READERS and is_allowed_url(source_id, path)


@lru_cache(maxsize=1)
def _parser() -> duckdb.DuckDBPyConnection:
    return duckdb.connect()


def parse_select(sql: str) -> dict[str, Any]:
    """Parse one SELECT with DuckDB and return its serialized query node."""
    row = _parser().execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchone()
    assert row is not None
    tree = json.loads(row[0])
    if tree.get("error"):
        raise SourceSqlError(f"does not parse as a SELECT query: {tree.get('error_message')}")
    statements = tree["statements"]
    if len(statements) != 1:
        raise SourceSqlError("must be a single statement")
    return statements[0]["node"]


def check_source_sql(source_id: str, sql: str) -> bool:
    """Raise SourceSqlError unless sql only reads CTEs, listed functions and remote URLs.

    Returns True when the query reads a URL, so callers know that running it needs the network.
    """
    walker = _Walker(source_id)
    walker.walk(parse_select(sql), frozenset())
    return walker.reads_url


class _Walker:
    def __init__(self, source_id: str) -> None:
        self.source_id = source_id
        self.reads_url = False

    def walk(self, node: Any, scope: frozenset[str]) -> None:
        if isinstance(node, list):
            for item in node:
                self.walk(item, scope)
            return
        if not isinstance(node, dict):
            return
        kind = node.get("type")
        if "cte_map" in node:
            if kind not in _QUERY_NODES:
                raise SourceSqlError("may only contain SELECT queries")
            for entry in node["cte_map"]["map"]:
                # A CTE sees only the CTEs before it; its own name still means a catalog table.
                self.walk(entry["value"], scope)
                scope = scope | {entry["key"].lower()}
        if kind == "BASE_TABLE":
            qualified = node.get("catalog_name") or node.get("schema_name") or node.get("at_clause")
            if qualified or node["table_name"].lower() not in scope:
                raise SourceSqlError(f"reads table '{node['table_name']}', which is not a CTE of the query")
        elif kind == "SHOW_REF":
            raise SourceSqlError("uses an unsupported table expression")
        elif kind == "PIVOT" and any(pivot.get("pivot_enum") for pivot in node["pivots"]):
            raise SourceSqlError("may not pivot on an enum type")
        elif kind == "TABLE_FUNCTION":
            self.check_table_function(node["function"])
        elif node.get("class") in ("FUNCTION", "WINDOW"):
            self.check_function_name(node)
            if node["function_name"].lower() in BLOCKED_FUNCTIONS:
                raise SourceSqlError(f"may not call '{node['function_name'].lower()}'")
        for key, value in node.items():
            if key == "cte_map":
                continue
            if kind == "RECURSIVE_CTE_NODE" and key == "right":
                self.walk(value, scope | {node["cte_name"].lower()})
            else:
                self.walk(value, scope)

    @staticmethod
    def check_function_name(function: dict[str, Any]) -> None:
        if function.get("catalog") or function.get("schema"):
            raise SourceSqlError(f"may not call schema-qualified function '{function['function_name']}'")

    def check_table_function(self, function: dict[str, Any]) -> None:
        self.check_function_name(function)
        name = function["function_name"].lower()
        if name in PURE_TABLE_FUNCTIONS:
            return
        if name not in REMOTE_READERS:
            raise SourceSqlError(f"may not call table function '{name}'")
        self.reads_url = True
        positional = []
        for argument in function["arguments"]:
            option = _option_name(argument)
            if option is None:
                positional.append(argument["expression"])
            elif option not in READER_OPTIONS:
                raise SourceSqlError(f"may not pass option '{option}' to '{name}'")
        if not positional or not self.is_remote(positional[0]):
            raise SourceSqlError(f"may only pass a literal remote URL to '{name}'")

    def is_remote(self, expression: dict[str, Any]) -> bool:
        return all(url is not None and is_allowed_url(self.source_id, url) for url in _url_starts(expression))


def _option_name(argument: dict[str, Any]) -> str | None:
    """Named arguments arrive as `name := value` or as the comparison `name = value`."""
    if argument.get("name"):
        return str(argument["name"]).lower()
    expression = argument["expression"]
    if expression.get("type") == "COMPARE_EQUAL" and expression["left"].get("class") == "COLUMN_REF":
        return str(expression["left"]["column_names"][-1]).lower()
    return None


def _url_starts(expression: dict[str, Any]) -> Iterator[str | None]:
    """Literal start of every URL the expression can produce; None when one is not literal."""
    kind = expression.get("class")
    if kind == "CONSTANT":
        literal = expression["literal"]
        yield literal["text"] if literal["kind"] == "STRING" else None
    elif kind == "CASE":
        for check in expression["case_checks"]:
            yield from _url_starts(check["then_expr"])
        yield from _url_starts(expression["else_expr"])
    elif kind == "FUNCTION":
        name = expression["function_name"].lower()
        arguments = [argument["expression"] for argument in expression["arguments"]]
        if name == "||" and arguments:
            # Only the literal start matters: is_allowed_url wants the whole host inside it.
            # It must be a string, because || also joins lists and would hide the other paths.
            start = arguments[0]
            is_string = start.get("class") == "CONSTANT" or start.get("function_name") == "||"
            yield from _url_starts(start) if is_string else (None,)
        elif name == "list_value" and arguments:
            for argument in arguments:
                yield from _url_starts(argument)
        elif name == "list_transform" and len(arguments) == 2 and arguments[1].get("class") == "LAMBDA":
            yield from _url_starts(arguments[1]["expr"])
        else:
            yield None
    else:
        yield None
