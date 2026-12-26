"""Request contract of the native open_data_api_query reader (Socrata dialect), against a fake server.

Needs a built extension: set ``ODD_EXTENSION_PATH`` to an ``open_data_duck.duckdb_extension``
built for the installed DuckDB version. CI runs it against the distribution artifact.
"""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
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

RESOURCE_PATH = "/resource/fake-1234.csv"
FIELDS = ["id", "name", "area", "ward", "date"]
COLUMNS = [["id", "BIGINT"], ["name", "VARCHAR"], ["area", "BIGINT"], ["ward", "BIGINT"], ["date", "TIMESTAMP"]]
FILTERS = {
    "date": {"type": "timestamp", "required": True},
    "name": {"type": "text"},
    "area": {"type": "text"},
    "ward": {"type": "integer"},
}
START = datetime(2024, 1, 1)


class FakeSocrata:
    """A Socrata resource with ``total`` rows; ``$where`` is evaluated by SQLite with SoQL-like semantics."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.requests: list[dict[str, str]] = []
        self.user_agents: list[str] = []
        self.url = ""
        self._lock = threading.Lock()

    def row(self, index: int) -> dict:
        names = ["O'MALLEY", "smith", "SMITH", None]
        return {
            "id": index + 1,
            "name": names[index % len(names)],
            "area": str(index % 5 + 30),
            "ward": index % 3 if index % 7 else None,
            "date": (START + timedelta(hours=index)).strftime("%Y-%m-%dT%H:%M:%S.000"),
        }

    def matching(self, where: str | None) -> list[dict]:
        rows = [self.row(index) for index in range(self.total)]
        if not where:
            return rows
        with sqlite3.connect(":memory:") as database:
            database.execute("CREATE TABLE t (id INTEGER, name TEXT, area TEXT, ward INTEGER, date TEXT, position INTEGER)")
            database.executemany(
                "INSERT INTO t VALUES (?, ?, ?, ?, ?, ?)",
                [(r["id"], r["name"], r["area"], r["ward"], r["date"], p) for p, r in enumerate(rows)],
            )
            found = database.execute(f"SELECT position FROM t WHERE {where} ORDER BY id").fetchall()
        return [rows[position] for (position,) in found]

    def reply(self, path: str, query: dict[str, str], user_agent: str) -> tuple[int, str]:
        assert path == RESOURCE_PATH
        with self._lock:
            self.requests.append(query)
            self.user_agents.append(user_agent)
        try:
            rows = self.matching(query.get("$where"))
        except sqlite3.Error as error:
            return 400, json.dumps({"message": f"bad $where: {error}"})
        offset = int(query.get("$offset", 0))
        limit = int(query.get("$limit", 1000))
        out = io.StringIO()
        writer = csv.writer(out, quoting=csv.QUOTE_NONNUMERIC, lineterminator="\n")
        writer.writerow(FIELDS)
        for row in rows[offset : offset + limit]:
            # Socrata writes NULL as an empty unquoted field and every value quoted.
            out.write(",".join("" if row[f] is None else '"' + str(row[f]).replace('"', '""') + '"' for f in FIELDS) + "\n")
        return 200, out.getvalue()

    def wheres(self) -> list[str | None]:
        return [request.get("$where") for request in self.requests]


@pytest.fixture
def serve() -> Iterator[Callable[[FakeSocrata], FakeSocrata]]:
    servers: list[ThreadingHTTPServer] = []

    def start(resource: FakeSocrata) -> FakeSocrata:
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
        resource.url = f"http://127.0.0.1:{server.server_port}{RESOURCE_PATH}"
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


def reader(resource: FakeSocrata, *, columns: list | None = COLUMNS, page_size: int | None = None, filters: dict | None = None) -> str:
    api: dict = {"dialect": "socrata", "filters": filters if filters is not None else FILTERS}
    if columns is not None:
        api["columns"] = columns
    options: dict = {"api": api, "ref": "odd.fake.latest.rows", "example": "date >= TIMESTAMP '2024-01-01'"}
    if page_size:
        options["page_size"] = page_size
    template = f"{resource.url}?$select={','.join(FIELDS)}&$where={{where}}&$order=id"
    return f"open_data_api_query('{template}', '{json.dumps(options).replace(chr(39), chr(39) * 2)}')"


def local_copy(resource: FakeSocrata) -> duckdb.DuckDBPyConnection:
    """The fake resource as a plain DuckDB table, to compute what a query should return."""
    local = duckdb.connect()
    local.execute("CREATE TABLE local (id BIGINT, name VARCHAR, area BIGINT, ward BIGINT, date TIMESTAMP)")
    rows = [resource.row(index) for index in range(resource.total)]
    local.executemany(
        "INSERT INTO local VALUES (?, ?, ?, ?, ?)",
        [(r["id"], r["name"], int(r["area"]), r["ward"], datetime.fromisoformat(r["date"])) for r in rows],
    )
    return local


def scan(connection: duckdb.DuckDBPyConnection, resource: FakeSocrata, sql: str, **kwargs) -> list[tuple]:
    return connection.execute(sql.format(t=reader(resource, **kwargs))).fetchall()


DATE_RANGE = "date >= TIMESTAMP '2024-01-01' AND date < TIMESTAMP '2024-01-03'"


def test_required_filter_missing_fails_before_any_request(connection, serve) -> None:
    resource = serve(FakeSocrata(10))
    with pytest.raises(duckdb.InvalidInputException, match=r"odd\.fake\.latest\.rows needs a date filter, e\.g\. WHERE date >= "):
        scan(connection, resource, "SELECT * FROM {t} WHERE name = 'smith'")
    assert resource.requests == []


@pytest.mark.parametrize(
    "where",
    [
        "date >= TIMESTAMP '2024-01-01' OR name = 'x'",
        "strftime(date, '%Y') = '2024'",
        "date <> TIMESTAMP '2024-01-01'",
    ],
)
def test_unsafe_date_filters_do_not_satisfy_the_requirement(connection, serve, where: str) -> None:
    resource = serve(FakeSocrata(10))
    with pytest.raises(duckdb.InvalidInputException, match="needs a date filter"):
        scan(connection, resource, f"SELECT * FROM {{t}} WHERE {where}")
    assert resource.requests == []


def test_date_range_is_sent_as_iso_floating_timestamps(connection, serve) -> None:
    resource = serve(FakeSocrata(100))
    rows = scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {DATE_RANGE}")
    assert rows == [(48,)]
    assert resource.wheres() == ["date >= '2024-01-01T00:00:00.000' AND date < '2024-01-03T00:00:00.000'"]
    assert resource.requests[0]["$order"] == "id"
    assert resource.requests[0]["$limit"] == "50000"
    assert resource.requests[0]["$offset"] == "0"
    assert resource.user_agents[0].startswith("open-data-duck/")


def test_between_and_flipped_comparison(connection, serve) -> None:
    resource = serve(FakeSocrata(100))
    sql = "SELECT count(*) FROM {t} WHERE date BETWEEN TIMESTAMP '2024-01-01 05:00' AND TIMESTAMP '2024-01-01 09:00' AND 3 > ward"
    assert scan(connection, resource, sql) == [(len([r for r in range(5, 10) if r % 7]),)]
    assert resource.wheres() == [
        "date >= '2024-01-01T05:00:00.000' AND date <= '2024-01-01T09:00:00.000' AND ward < 3"
    ]


def test_text_quotes_and_case_are_preserved(connection, serve) -> None:
    resource = serve(FakeSocrata(100))
    rows = scan(connection, resource, f"SELECT DISTINCT name FROM {{t}} WHERE {DATE_RANGE} AND name = 'O''MALLEY'")
    assert rows == [("O'MALLEY",)]
    assert "name = 'O''MALLEY'" in resource.wheres()[0]

    scan(connection, resource, f"SELECT * FROM {{t}} WHERE {DATE_RANGE} AND name = 'smith'")
    assert "name = 'smith'" in resource.wheres()[-1]


def test_in_list_and_integer_column_read_as_upstream_text(connection, serve) -> None:
    resource = serve(FakeSocrata(100))
    sql = f"SELECT count(*), count(DISTINCT id) FROM {{t}} WHERE {DATE_RANGE} AND name IN ('smith', 'SMITH') AND area = 32"
    expected = len([i for i in range(48) if i % 4 in (1, 2) and i % 5 == 2])
    assert scan(connection, resource, sql) == [(expected, expected)]
    where = resource.wheres()[0]
    assert "name IN ('smith', 'SMITH')" in where
    # area is BIGINT in the facade but text upstream (Chicago community_area): quoted.
    assert "area = '32'" in where


def test_is_null_and_is_not_null(connection, serve) -> None:
    resource = serve(FakeSocrata(50))
    rows = scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {DATE_RANGE} AND name IS NULL AND ward IS NOT NULL")
    assert rows == [(len([i for i in range(48) if i % 4 == 3 and i % 7]),)]
    assert "name IS NULL" in resource.wheres()[0]
    assert "ward IS NOT NULL" in resource.wheres()[0]


@pytest.mark.parametrize(
    ("extra", "kept_out"),
    [
        ("AND (name = 'smith' OR name = 'SMITH')", "name"),
        ("AND name LIKE 'sm%'", "name"),
        ("AND name <> 'smith'", "name"),
        ("AND lower(name) = 'smith'", "name"),
        ("AND name > 'a'", "name"),
    ],
)
def test_unsafe_filters_stay_in_duckdb(connection, serve, extra: str, kept_out: str) -> None:
    resource = serve(FakeSocrata(100))
    expected = local_copy(resource).execute(f"SELECT count(*) FROM local WHERE {DATE_RANGE} {extra}").fetchall()
    assert scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {DATE_RANGE} {extra}") == expected
    assert kept_out not in resource.wheres()[0]
    assert resource.wheres() == ["date >= '2024-01-01T00:00:00.000' AND date < '2024-01-03T00:00:00.000'"]


def test_optional_only_table_drops_the_where_parameter(connection, serve) -> None:
    resource = serve(FakeSocrata(30))
    filters = {"name": {"type": "text"}, "ward": {"type": "integer"}}
    assert scan(connection, resource, "SELECT count(*) FROM {t}", filters=filters) == [(30,)]
    assert "$where" not in resource.requests[0]
    assert resource.requests[0]["$select"] == ",".join(FIELDS)


def test_optional_filter_default_is_sent_when_omitted(connection, serve) -> None:
    resource = serve(FakeSocrata(30))
    filters = {"ward": {"type": "integer", "default": "1"}}
    scan(connection, resource, "SELECT count(*) FROM {t}", filters=filters)
    assert resource.wheres() == ["ward = 1"]


def test_paging_reads_every_row_once(connection, serve) -> None:
    resource = serve(FakeSocrata(250))
    sql = "SELECT count(*), count(DISTINCT id), min(id), max(id) FROM {t} WHERE date >= TIMESTAMP '2024-01-01'"
    assert scan(connection, resource, sql, page_size=100) == [(250, 250, 1, 250)]
    assert [request["$offset"] for request in resource.requests] == ["0", "100", "200"]
    assert {request["$limit"] for request in resource.requests} == {"100"}


def test_exact_page_multiple_stops_on_the_empty_page(connection, serve) -> None:
    resource = serve(FakeSocrata(200))
    assert scan(connection, resource, "SELECT count(*) FROM {t} WHERE date >= TIMESTAMP '2024-01-01'", page_size=100) == [(200,)]
    assert [request["$offset"] for request in resource.requests] == ["0", "100", "200"]


def test_types_nulls_and_projection(connection, serve) -> None:
    resource = serve(FakeSocrata(8))
    described = scan(connection, resource, "SELECT column_name, column_type FROM (DESCRIBE FROM {t})")
    assert described == [tuple(column) for column in COLUMNS]
    rows = scan(connection, resource, "SELECT id, name, ward, date FROM {t} WHERE date < TIMESTAMP '2024-01-01 02:00' ORDER BY id")
    assert rows == [(1, "O'MALLEY", None, datetime(2024, 1, 1, 0)), (2, "smith", 1, datetime(2024, 1, 1, 1))]


def test_schema_is_sniffed_without_api_columns(connection, serve) -> None:
    resource = serve(FakeSocrata(20))
    described = scan(connection, resource, "SELECT column_name, column_type FROM (DESCRIBE FROM {t})", columns=None)
    assert described == [("id", "BIGINT"), ("name", "VARCHAR"), ("area", "BIGINT"), ("ward", "BIGINT"), ("date", "TIMESTAMP")]
    assert resource.requests[0]["$limit"] == "200"
    assert "$where" not in resource.requests[0]


def test_over_long_in_list_stays_in_duckdb(connection, serve) -> None:
    resource = serve(FakeSocrata(50))
    names = ", ".join(f"'n{index}'" for index in range(500))
    scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {DATE_RANGE} AND name IN ({names}, 'smith')")
    assert "name" not in resource.wheres()[0]


def test_server_error_is_reported(connection, serve) -> None:
    resource = serve(FakeSocrata(10))
    resource.reply = lambda path, query, agent: (400, json.dumps({"message": "query.soql.type-mismatch"}))  # type: ignore[method-assign]
    with pytest.raises(duckdb.IOException, match="type-mismatch"):
        scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {DATE_RANGE}")


def test_unknown_template_variable_is_a_bind_error(connection, serve) -> None:
    resource = serve(FakeSocrata(10))
    options = json.dumps({"api": {"dialect": "socrata", "filters": FILTERS, "columns": COLUMNS}})
    with pytest.raises(duckdb.InvalidInputException, match="names no declared api filter"):
        connection.execute(f"SELECT * FROM open_data_api_query('{resource.url}?x={{nope}}', '{options}')").fetchall()
    assert resource.requests == []
