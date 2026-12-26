"""Request contract of the native open_data_api_query reader's OData dialect, against a fake server.

Needs a built extension: set ``ODD_EXTENSION_PATH`` to an ``open_data_duck.duckdb_extension``
built for the installed DuckDB version. CI runs it against the distribution artifact.

The fake service speaks the OpenFEMA / CBS StatLine subset of OData: ``$filter`` with
``eq``/``ne``/``gt``/``ge``/``lt``/``le``/``in``/``and``/``or``, ``null``, quoted text with
``''`` escapes, bare ISO date-time literals, ``$orderby``, ``$top``/``$skip`` paging and a
CSV answer.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import duckdb
import pytest

EXTENSION_PATH = os.environ.get("ODD_EXTENSION_PATH")

# A local dev build is stamped with the duckdb submodule commit rather than the release tag.
METADATA_MISMATCH = {"allow_extensions_metadata_mismatch": "true"} if os.environ.get("ODD_ALLOW_METADATA_MISMATCH") else {}

pytestmark = pytest.mark.skipif(not EXTENSION_PATH, reason="set ODD_EXTENSION_PATH to a built extension")

ENTITY_PATH = "/api/open/v3/FakeClaims.csv"
FIELDS = ["id", "state", "zip", "year", "lossDate", "event"]
COLUMNS = [
    ["id", "BIGINT"],
    ["state", "VARCHAR"],
    ["zip", "BIGINT"],
    ["year", "BIGINT"],
    ["lossDate", "TIMESTAMP"],
    ["event", "VARCHAR"],
]
FILTERS = {
    "state": {"type": "text", "required": True},
    "zip": {"type": "text"},
    "year": {"type": "integer"},
    "lossDate": {"type": "timestamp"},
    "event": {"type": "text"},
}
START = datetime(2012, 1, 1)
STATES = ["AK", "HI", "O'AHU", "ak"]
EVENTS = ["Harvey", None, "Irma", None]

_TOKEN = re.compile(
    r"\s*(?:(?P<lparen>\()|(?P<rparen>\))|(?P<comma>,)|(?P<string>'(?:[^']|'')*')"
    r"|(?P<datetime>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?Z)|(?P<date>\d{4}-\d{2}-\d{2})"
    r"|(?P<number>-?\d+(?:\.\d+)?)|(?P<word>[A-Za-z_][A-Za-z0-9_]*))"
)


class FilterSyntaxError(ValueError):
    pass


def _tokens(text: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    position = 0
    while position < len(text):
        if text[position].isspace():
            position += 1
            continue
        match = _TOKEN.match(text, position)
        if not match:
            raise FilterSyntaxError(f"Invalid $filter syntax at character {position}")
        kind = match.lastgroup or ""
        tokens.append((kind, match.group(kind)))
        position = match.end()
    return tokens


class _Parser:
    """A strict recursive-descent evaluator for the OData subset the translator may emit."""

    def __init__(self, text: str, row: dict) -> None:
        self.tokens = _tokens(text)
        self.index = 0
        self.row = row

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.index] if self.index < len(self.tokens) else ("eof", "")

    def take(self, kind: str | None = None, value: str | None = None) -> tuple[str, str]:
        token = self.peek()
        if (kind and token[0] != kind) or (value is not None and token[1] != value):
            raise FilterSyntaxError(f"Invalid $filter syntax near {token[1]!r}")
        self.index += 1
        return token

    def parse(self) -> bool:
        result = self.disjunction()
        if self.peek()[0] != "eof":
            raise FilterSyntaxError(f"Invalid $filter syntax near {self.peek()[1]!r}")
        return result

    def disjunction(self) -> bool:
        result = self.conjunction()
        while self.peek() == ("word", "or"):
            self.take()
            result = self.conjunction() or result
        return result

    def conjunction(self) -> bool:
        result = self.comparison()
        while self.peek() == ("word", "and"):
            self.take()
            result = self.comparison() and result
        return result

    def comparison(self) -> bool:
        kind, value = self.peek()
        if kind == "lparen":
            self.take()
            result = self.disjunction()
            self.take("rparen")
            return result
        if (kind, value) == ("word", "true"):
            self.take()
            return True
        self.take("word")
        if value in ("and", "or", "true", "null", "eq", "ne", "gt", "ge", "lt", "le", "in"):
            raise FilterSyntaxError("EqualsExpression requires a column identifier.")
        if value not in FIELDS:
            raise FilterSyntaxError(f'Field "{value}" not found in the model path FakeClaims.')
        actual = self.row[value]
        _, operator = self.take("word")
        if operator == "in":
            self.take("lparen")
            members = [self.literal(value)]
            while self.peek()[0] == "comma":
                self.take()
                members.append(self.literal(value))
            self.take("rparen")
            return actual is not None and actual in members
        if operator not in ("eq", "ne", "gt", "ge", "lt", "le"):
            raise FilterSyntaxError(f"Invalid $filter syntax near {operator!r}")
        if self.peek() == ("word", "null"):
            self.take()
            if operator == "eq":
                return actual is None
            if operator == "ne":
                return actual is not None
            raise FilterSyntaxError("null only compares with eq and ne")
        expected = self.literal(value)
        if actual is None:
            return False
        return {
            "eq": actual == expected,
            "ne": actual != expected,
            "gt": actual > expected,
            "ge": actual >= expected,
            "lt": actual < expected,
            "le": actual <= expected,
        }[operator]

    def literal(self, field: str):
        kind, text = self.take()
        if field in ("state", "zip", "event"):
            if kind != "string":
                raise FilterSyntaxError(f'Invalid data type for "{field}" expected to be one of [null, string]')
            return text[1:-1].replace("''", "'")
        if field in ("id", "year"):
            if kind != "number":
                raise FilterSyntaxError(f'Invalid data type for "{field}" expected to be one of [null, integer]')
            return int(text)
        if field == "lossDate":
            if kind == "datetime":
                return datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
            if kind == "date":
                return datetime.strptime(text, "%Y-%m-%d")
            raise FilterSyntaxError(f'Invalid data type for "{field}" expected to be one of [null, datetime]')
        raise FilterSyntaxError(f"no literal for {field}")


class FakeOData:
    """An OData entity with ``total`` rows that answers CSV, OpenFEMA style."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.requests: list[dict[str, str]] = []
        self.user_agents: list[str] = []
        self.url = ""
        self._lock = threading.Lock()

    def row(self, index: int) -> dict:
        return {
            "id": index + 1,
            "state": STATES[index % len(STATES)],
            "zip": f"{99501 + index % 3:05d}" if index % 5 else "00501",
            "year": 2012 + index % 3,
            "lossDate": START + timedelta(hours=index),
            "event": EVENTS[index % len(EVENTS)],
        }

    def matching(self, where: str | None) -> list[dict]:
        rows = [self.row(index) for index in range(self.total)]
        if where is None:
            return rows
        return [row for row in rows if _Parser(where, row).parse()]

    def reply(self, path: str, query: dict[str, str], user_agent: str) -> tuple[int, str]:
        assert path == ENTITY_PATH
        with self._lock:
            self.requests.append(query)
            self.user_agents.append(user_agent)
        try:
            rows = self.matching(query.get("$filter"))
        except FilterSyntaxError as error:
            body = {"error": [{"name": "OData Query Parser Error", "code": "OF_OQP_002", "message": str(error)}]}
            return 400, json.dumps(body)
        orderby = query.get("$orderby", "")
        if orderby:
            rows.sort(key=lambda row: row[orderby])
        skip = int(query.get("$skip", 0))
        top = int(query.get("$top", 1000))
        lines = [",".join(FIELDS)]
        for row in rows[skip : skip + top]:
            cells = []
            for field in FIELDS:
                value = row[field]
                if value is None:
                    cells.append("")
                elif isinstance(value, datetime):
                    cells.append(value.strftime("%Y-%m-%dT%H:%M:%S.000Z"))
                elif isinstance(value, str) and ("," in value or '"' in value):
                    cells.append('"' + value.replace('"', '""') + '"')
                else:
                    cells.append(str(value))
            lines.append(",".join(cells))
        return 200, "\n".join(lines) + "\n"

    def filters(self) -> list[str | None]:
        return [request.get("$filter") for request in self.requests]


@pytest.fixture
def serve() -> Iterator[Callable[[FakeOData], FakeOData]]:
    servers: list[ThreadingHTTPServer] = []

    def start(resource: FakeOData) -> FakeOData:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parts = urlsplit(self.path)
                query = {key: values[0] for key, values in parse_qs(parts.query, keep_blank_values=True).items()}
                status, body = resource.reply(parts.path, query, self.headers.get("User-Agent", ""))
                payload = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/csv" if status == 200 else "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        resource.url = f"http://127.0.0.1:{server.server_port}{ENTITY_PATH}"
        return resource

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def connection() -> Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect(config={"allow_unsigned_extensions": "true", **METADATA_MISMATCH})
    connection.execute(f"LOAD '{EXTENSION_PATH}'")
    yield connection
    connection.close()


def reader(
    resource: FakeOData,
    *,
    columns: list | None = COLUMNS,
    page_size: int | None = None,
    filters: dict | None = None,
    version: str | None = None,
    template: str | None = None,
) -> str:
    api: dict = {"dialect": "odata", "filters": filters if filters is not None else FILTERS}
    if version:
        api["version"] = version
    if columns is not None:
        api["columns"] = columns
    options: dict = {"api": api, "ref": "odd.fake.latest.claims", "example": "state = 'AK' AND year = 2012"}
    if page_size:
        options["page_size"] = page_size
    if template is None:
        template = f"{resource.url}?$select={','.join(FIELDS)}&$filter={{where}}&$orderby=id"
    return f"open_data_api_query('{template}', '{json.dumps(options).replace(chr(39), chr(39) * 2)}')"


def local_copy(resource: FakeOData) -> duckdb.DuckDBPyConnection:
    """The fake entity as a plain DuckDB table, to compute what a query should return."""
    local = duckdb.connect()
    local.execute("CREATE TABLE local (id BIGINT, state VARCHAR, zip BIGINT, year BIGINT, lossDate TIMESTAMP, event VARCHAR)")
    rows = [resource.row(index) for index in range(resource.total)]
    local.executemany(
        "INSERT INTO local VALUES (?, ?, ?, ?, ?, ?)",
        [(r["id"], r["state"], int(r["zip"]), r["year"], r["lossDate"], r["event"]) for r in rows],
    )
    return local


def scan(connection: duckdb.DuckDBPyConnection, resource: FakeOData, sql: str, **kwargs) -> list[tuple]:
    return connection.execute(sql.format(t=reader(resource, **kwargs))).fetchall()


def expected(resource: FakeOData, sql: str) -> list[tuple]:
    return local_copy(resource).execute(sql.format(t="local")).fetchall()


AK = "state = 'AK'"


def test_required_filter_missing_fails_before_any_request(connection, serve) -> None:
    resource = serve(FakeOData(10))
    with pytest.raises(duckdb.InvalidInputException, match=r"odd\.fake\.latest\.claims needs a state filter, e\.g\. WHERE state = 'AK' AND year = 2012"):
        scan(connection, resource, "SELECT * FROM {t} WHERE year = 2012")
    assert resource.requests == []


def test_is_not_null_alone_does_not_satisfy_the_requirement(connection, serve) -> None:
    resource = serve(FakeOData(10))
    with pytest.raises(duckdb.InvalidInputException, match="needs a state filter"):
        scan(connection, resource, "SELECT * FROM {t} WHERE state IS NOT NULL")
    assert resource.requests == []


def test_equality_is_rendered_with_eq_and_lowercase_and(connection, serve) -> None:
    resource = serve(FakeOData(40))
    sql = f"SELECT count(*), count(DISTINCT id) FROM {{t}} WHERE {AK} AND year = 2012"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert scan(connection, resource, sql) != [(0, 0)]
    assert resource.filters()[0] == "state eq 'AK' and year eq 2012"
    request = resource.requests[0]
    assert request["$orderby"] == "id"
    assert request["$top"] == "10000"
    assert request["$skip"] == "0"
    assert request["$select"] == ",".join(FIELDS)
    assert resource.user_agents[0].startswith("open-data-duck/")


def test_text_quotes_and_case_are_preserved(connection, serve) -> None:
    resource = serve(FakeOData(40))
    rows = scan(connection, resource, "SELECT DISTINCT state FROM {t} WHERE state = 'O''AHU'")
    assert rows == [("O'AHU",)]
    assert resource.filters()[0] == "state eq 'O''AHU'"

    assert scan(connection, resource, "SELECT count(*) FROM {t} WHERE state = 'ak'") == [(10,)]
    assert resource.filters()[-1] == "state eq 'ak'"


def test_in_list_is_rendered_with_in_for_v4(connection, serve) -> None:
    resource = serve(FakeOData(40))
    sql = "SELECT count(*), count(DISTINCT id) FROM {t} WHERE state IN ('AK', 'HI') AND year IN (2012, 2013)"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[0] == "state in ('AK','HI') and year in (2012,2013)"


def test_in_list_is_rendered_as_or_chain_for_v3(connection, serve) -> None:
    resource = serve(FakeOData(40))
    sql = "SELECT count(*), count(DISTINCT id) FROM {t} WHERE state IN ('AK', 'HI') AND year IN (2012, 2013)"
    assert scan(connection, resource, sql, version="v3") == expected(resource, sql)
    assert resource.filters()[0] == "(state eq 'AK' or state eq 'HI') and (year eq 2012 or year eq 2013)"


def test_integer_column_declared_as_text_is_quoted(connection, serve) -> None:
    """OpenFEMA's reportedZipCode is text upstream; DuckDB sniffs it as BIGINT. Unquoted it is HTTP 400."""
    resource = serve(FakeOData(40))
    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND zip = 99502"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[0] == "state eq 'AK' and zip eq '99502'"


def test_integer_ranges_use_ge_gt_le_lt(connection, serve) -> None:
    resource = serve(FakeOData(40))
    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND year >= 2013 AND 2014 > year"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[0] == "state eq 'AK' and year ge 2013 and year lt 2014"

    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND year BETWEEN 2012 AND 2013"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[-1] == "state eq 'AK' and year ge 2012 and year le 2013"


def test_timestamp_range_is_sent_as_bare_iso_utc_literals(connection, serve) -> None:
    resource = serve(FakeOData(100))
    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND lossDate >= TIMESTAMP '2012-01-01 12:00' AND lossDate < TIMESTAMP '2012-01-03'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[0] == "state eq 'AK' and lossDate ge 2012-01-01T12:00:00Z and lossDate lt 2012-01-03T00:00:00Z"

    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND lossDate = TIMESTAMP '2012-01-01 04:00:00.250'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[-1] == "state eq 'AK' and lossDate eq 2012-01-01T04:00:00.250Z"


def test_timestamp_literals_use_datetime_prefix_for_v3(connection, serve) -> None:
    resource = serve(FakeOData(20))
    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND lossDate >= TIMESTAMP '2012-01-01 04:00'"
    # The fake service only speaks v4 literals, so the v3 request shape is checked, not the answer.
    with pytest.raises(duckdb.IOException, match="Invalid data type"):
        scan(connection, resource, sql, version="v3")
    assert resource.filters()[0] == "state eq 'AK' and lossDate ge datetime'2012-01-01T04:00:00'"


def test_sub_millisecond_timestamp_bound_stays_in_duckdb(connection, serve) -> None:
    resource = serve(FakeOData(20))
    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND lossDate > TIMESTAMP '2012-01-01 00:00:00.000001'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[0] == "state eq 'AK'"


def test_null_tests_use_eq_null_and_ne_null(connection, serve) -> None:
    resource = serve(FakeOData(40))
    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND event IS NULL"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[0] == "state eq 'AK' and event eq null"

    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} AND event IS NOT NULL"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[-1] == "state eq 'AK' and event ne null"


@pytest.mark.parametrize(
    "extra",
    [
        "AND (event = 'Harvey' OR event = 'Irma')",
        "AND event LIKE 'Har%'",
        "AND event <> 'Harvey'",
        "AND lower(event) = 'harvey'",
        "AND event > 'A'",
        "AND year <> 2012",
    ],
)
def test_unsafe_filters_stay_in_duckdb(connection, serve, extra: str) -> None:
    resource = serve(FakeOData(40))
    sql = f"SELECT count(*) FROM {{t}} WHERE {AK} {extra}"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters() == ["state eq 'AK'"]


def test_optional_only_table_drops_the_filter_parameter(connection, serve) -> None:
    resource = serve(FakeOData(30))
    filters = {"year": {"type": "integer"}, "event": {"type": "text"}}
    assert scan(connection, resource, "SELECT count(*) FROM {t}", filters=filters) == [(30,)]
    assert "$filter" not in resource.requests[0]
    assert resource.requests[0]["$orderby"] == "id"


def test_filter_inside_a_larger_parameter_becomes_true(connection, serve) -> None:
    resource = serve(FakeOData(30))
    filters = {"year": {"type": "integer"}}
    template = f"{resource.url}?$filter=year%20ge%202000%20and%20({{where}})&$orderby=id"
    assert scan(connection, resource, "SELECT count(*) FROM {t}", filters=filters, template=template) == [(30,)]
    assert resource.filters()[0] == "year ge 2000 and (true)"
    assert scan(connection, resource, "SELECT count(*) FROM {t} WHERE year = 2013", filters=filters, template=template) == [(10,)]
    assert resource.filters()[-1] == "year ge 2000 and (year eq 2013)"


def test_optional_filter_default_is_sent_when_omitted(connection, serve) -> None:
    resource = serve(FakeOData(30))
    filters = {"year": {"type": "integer", "default": "2013"}}
    assert scan(connection, resource, "SELECT count(*) FROM {t}", filters=filters) == [(10,)]
    assert resource.filters() == ["year eq 2013"]


def test_paging_with_top_and_skip_reads_every_row_once(connection, serve) -> None:
    resource = serve(FakeOData(250))
    sql = "SELECT count(*), count(DISTINCT id), min(id), max(id) FROM {t} WHERE state IN ('AK', 'HI', 'O''AHU', 'ak')"
    assert scan(connection, resource, sql, page_size=100) == [(250, 250, 1, 250)]
    assert [request["$skip"] for request in resource.requests] == ["0", "100", "200"]
    assert {request["$top"] for request in resource.requests} == {"100"}
    assert {request["$orderby"] for request in resource.requests} == {"id"}


def test_exact_page_multiple_stops_on_the_empty_page(connection, serve) -> None:
    resource = serve(FakeOData(200))
    assert scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {AK}", page_size=50) == [(50,)]
    assert [request["$skip"] for request in resource.requests] == ["0", "50"]


def test_template_must_carry_orderby(connection, serve) -> None:
    resource = serve(FakeOData(10))
    template = f"{resource.url}?$filter={{where}}"
    with pytest.raises(duckdb.InvalidInputException, match=r"must set \$orderby"):
        scan(connection, resource, f"SELECT * FROM {{t}} WHERE {AK}", template=template)
    assert resource.requests == []


@pytest.mark.parametrize("parameter", ["$top=5", "$skip=5"])
def test_template_must_not_page_itself(connection, serve, parameter: str) -> None:
    resource = serve(FakeOData(10))
    template = f"{resource.url}?$filter={{where}}&$orderby=id&{parameter}"
    with pytest.raises(duckdb.InvalidInputException, match="must not set"):
        scan(connection, resource, f"SELECT * FROM {{t}} WHERE {AK}", template=template)
    assert resource.requests == []


def test_unknown_version_is_a_bind_error(connection, serve) -> None:
    resource = serve(FakeOData(10))
    with pytest.raises(duckdb.InvalidInputException, match="odata version 'v2' is not v3 or v4"):
        scan(connection, resource, f"SELECT * FROM {{t}} WHERE {AK}", version="v2")
    assert resource.requests == []


def test_types_nulls_and_projection(connection, serve) -> None:
    resource = serve(FakeOData(8))
    described = scan(connection, resource, "SELECT column_name, column_type FROM (DESCRIBE FROM {t})")
    assert described == [tuple(column) for column in COLUMNS]
    rows = scan(connection, resource, "SELECT id, event, zip, lossDate FROM {t} WHERE state IN ('AK', 'HI') ORDER BY id LIMIT 2")
    assert rows == [(1, "Harvey", 501, datetime(2012, 1, 1, 0)), (2, None, 99502, datetime(2012, 1, 1, 1))]


def test_schema_is_sniffed_without_api_columns(connection, serve) -> None:
    resource = serve(FakeOData(20))
    filters = {"year": {"type": "integer"}}
    described = scan(connection, resource, "SELECT column_name, column_type FROM (DESCRIBE FROM {t})", columns=None, filters=filters)
    assert described == [
        ("id", "BIGINT"),
        ("state", "VARCHAR"),
        ("zip", "VARCHAR"),
        ("year", "BIGINT"),
        ("lossDate", "TIMESTAMP"),
        ("event", "VARCHAR"),
    ]
    assert resource.requests[0]["$top"] == "200"
    assert "$filter" not in resource.requests[0]


def test_over_long_in_list_stays_in_duckdb(connection, serve) -> None:
    resource = serve(FakeOData(50))
    events = ", ".join(f"'e{index}'" for index in range(500))
    scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {AK} AND event IN ({events}, 'Harvey')")
    assert resource.filters()[0] == "state eq 'AK'"


def test_server_error_is_reported(connection, serve) -> None:
    resource = serve(FakeOData(10))
    body = {"error": [{"name": "OData Query Parser Error", "code": "OF_OQP_002", "message": "Field bogus not found"}]}
    resource.reply = lambda path, query, agent: (400, json.dumps(body))  # type: ignore[method-assign]
    with pytest.raises(duckdb.IOException, match="API request failed"):
        scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {AK}")
