"""Paging contract of the native ArcGIS layer reader, against a local fake server.

Needs a built extension: set ``ODD_EXTENSION_PATH`` to an ``open_data_duck.duckdb_extension``
built for the installed DuckDB version. CI runs it against the distribution artifact.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import duckdb
import pytest

EXTENSION_PATH = os.environ.get("ODD_EXTENSION_PATH")

pytestmark = pytest.mark.skipif(not EXTENSION_PATH, reason="set ODD_EXTENSION_PATH to a built extension")

LAYER_PATH = "/arcgis/rest/services/Fake/FeatureServer/0"
Reply = tuple[int, dict]


class FakeLayer:
    """An ArcGIS layer with ``total`` features, object ids 1, 3, 5, ..."""

    def __init__(self, total: int, page_cap: int = 100) -> None:
        self.total = total
        self.page_cap = page_cap
        self.declared_page_cap = page_cap
        self.reported_count = total
        self.object_id = lambda index: index * 2 + 1
        self.object_id_field: str | None = "OBJECTID"
        # (offset, attempt) -> reply that replaces the normal page
        self.page_hook: Callable[[int, int], Reply | None] = lambda offset, attempt: None
        self.standard_sql = True
        self.page_requests: list[dict[str, str]] = []
        self.count_filters: list[str] = []
        self.count_requests = 0
        self.url = ""
        self._lock = threading.Lock()

    def offsets(self) -> list[int]:
        return [int(request["resultOffset"]) for request in self.page_requests]

    def reply(self, path: str, query: dict[str, str]) -> Reply:
        if path == LAYER_PATH:
            return 200, self.metadata()
        assert path == f"{LAYER_PATH}/query"
        if query.get("returnCountOnly") == "true":
            with self._lock:
                self.count_requests += 1
                self.count_filters.append(query["where"])
            if query["where"] == "1=1":
                return 200, {"count": self.reported_count}
            return 200, {"count": len(self.matching(query["where"]))}
        offset = int(query["resultOffset"])
        with self._lock:
            self.page_requests.append(query)
            attempt = self.offsets().count(offset)
        return self.page_hook(offset, attempt) or (200, self.page(offset, int(query["resultRecordCount"]), query))

    def metadata(self) -> dict:
        metadata = {
            "maxRecordCount": self.declared_page_cap,
            "useStandardizedQueries": self.standard_sql,
            "advancedQueryCapabilities": {"supportsPagination": True, "supportsOrderBy": True},
            "fields": [
                {"name": "OBJECTID", "type": "esriFieldTypeOID"},
                {"name": "NAME", "type": "esriFieldTypeString"},
                {"name": "HEIGHT", "type": "esriFieldTypeDouble"},
                {"name": "BUILT", "type": "esriFieldTypeDate"},
                {"name": "SHAPE", "type": "esriFieldTypeGeometry"},
            ],
        }
        if self.object_id_field:
            metadata["objectIdField"] = self.object_id_field
        return metadata

    def row(self, index: int) -> dict:
        return {
            "OBJECTID": self.object_id(index),
            "NAME": None if index == 1 else f"feature {index}",
            "HEIGHT": index if index % 2 else index + 0.5,
            "BUILT": 86_400_000 * index,
        }

    def matching(self, where: str) -> list[dict]:
        """Rows that pass ``where``, ignoring letter case in text like hosted ArcGIS layers do."""
        rows = [self.row(index) for index in range(self.total)]
        if where == "1=1":
            return rows
        with sqlite3.connect(":memory:") as database:
            database.execute("CREATE TABLE layer (OBJECTID INTEGER, NAME TEXT COLLATE NOCASE, position INTEGER)")
            values = [(row["OBJECTID"], row["NAME"], position) for position, row in enumerate(rows)]
            database.executemany("INSERT INTO layer VALUES (?, ?, ?)", values)
            found = database.execute(f"SELECT position FROM layer WHERE {where} ORDER BY OBJECTID").fetchall()
        return [rows[position] for (position,) in found]

    def page(self, offset: int, limit: int, query: dict[str, str]) -> dict:
        rows = self.matching(query["where"])
        end = min(offset + min(limit, self.page_cap), len(rows))
        wanted = list(rows[0]) if rows and query["outFields"] == "*" else query["outFields"].split(",")
        payload: dict = {
            "features": [{"attributes": {name: row[name] for name in wanted}} for row in rows[offset:end]]
        }
        if end < len(rows):
            payload["exceededTransferLimit"] = True
        return payload


@pytest.fixture
def serve() -> Iterator[Callable[[FakeLayer], FakeLayer]]:
    servers: list[ThreadingHTTPServer] = []

    def start(layer: FakeLayer) -> FakeLayer:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parts = urlsplit(self.path)
                query = {key: values[0] for key, values in parse_qs(parts.query).items()}
                status, payload = layer.reply(parts.path, query)
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        layer.url = f"http://127.0.0.1:{server.server_port}{LAYER_PATH}"
        return layer

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def connection() -> Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect(config={"allow_unsigned_extensions": "true"})
    connection.execute(f"LOAD '{EXTENSION_PATH}'")
    yield connection
    connection.close()


def scan(connection: duckdb.DuckDBPyConnection, layer: FakeLayer, sql: str) -> list[tuple]:
    return connection.execute(sql.format(layer=f"open_data_arcgis_layer('{layer.url}')")).fetchall()


@pytest.mark.parametrize("total", [0, 1, 99, 100, 101, 200, 2345])
def test_reads_every_feature_once(connection, serve, total: int) -> None:
    layer = serve(FakeLayer(total))

    assert scan(connection, layer, "SELECT count(*), count(DISTINCT OBJECTID) FROM {layer}") == [(total, total)]
    assert len(layer.offsets()) == len(set(layer.offsets()))
    assert layer.count_requests == 1


def test_count_star_reads_the_whole_layer(connection, serve) -> None:
    layer = serve(FakeLayer(250))

    assert scan(connection, layer, "SELECT count(*) FROM {layer}") == [(250,)]


def test_limit_sends_one_data_request(connection, serve) -> None:
    layer = serve(FakeLayer(50_000))

    assert scan(connection, layer, "SELECT OBJECTID FROM {layer} LIMIT 5") == [(1,), (3,), (5,), (7,), (9,)]
    assert layer.offsets() == [0]
    assert layer.count_requests == 0


def test_types_nulls_and_projection(connection, serve) -> None:
    layer = serve(FakeLayer(2))

    described = scan(connection, layer, "SELECT column_name, column_type FROM (DESCRIBE FROM {layer})")
    assert described == [("OBJECTID", "BIGINT"), ("NAME", "VARCHAR"), ("HEIGHT", "DOUBLE"), ("BUILT", "TIMESTAMP")]
    assert scan(connection, layer, "SELECT NAME, HEIGHT, BUILT::VARCHAR FROM {layer}") == [
        ("feature 0", 0.5, "1970-01-01 00:00:00"),
        (None, 1.0, "1970-01-02 00:00:00"),
    ]
    request = layer.page_requests[-1]
    assert sorted(request["outFields"].split(",")) == ["BUILT", "HEIGHT", "NAME", "OBJECTID"]
    assert request["returnGeometry"] == "false"
    assert request["orderByFields"] == "OBJECTID"

    scan(connection, layer, "SELECT NAME FROM {layer}")
    assert layer.page_requests[-1]["outFields"] == "OBJECTID,NAME"


def test_object_id_field_found_by_type(connection, serve) -> None:
    layer = FakeLayer(150)
    layer.object_id_field = None

    assert scan(connection, serve(layer), "SELECT count(*) FROM {layer}") == [(150,)]


def test_server_page_smaller_than_declared(connection, serve) -> None:
    layer = FakeLayer(1000, page_cap=30)
    layer.declared_page_cap = 100

    assert scan(connection, serve(layer), "SELECT count(*), count(DISTINCT OBJECTID) FROM {layer}") == [(1000, 1000)]


@pytest.mark.parametrize("failing_offset", [0, 100, 900])
def test_error_body_behind_http_200_raises(connection, serve, failing_offset: int) -> None:
    layer = FakeLayer(1000)
    error = {"error": {"code": 400, "message": "Unable to complete operation."}}
    layer.page_hook = lambda offset, attempt: (200, error) if offset == failing_offset else None

    with pytest.raises(duckdb.IOException, match="Unable to complete operation"):
        scan(connection, serve(layer), "SELECT count(*) FROM {layer}")
    assert layer.offsets().count(failing_offset) == 1


def test_failing_page_raises_after_retries(connection, serve) -> None:
    layer = FakeLayer(1000)
    layer.page_hook = lambda offset, attempt: (500, {}) if offset == 300 else None

    with pytest.raises(duckdb.IOException, match="ArcGIS request failed"):
        scan(connection, serve(layer), "SELECT count(*) FROM {layer}")
    assert layer.offsets().count(300) > 1


@pytest.mark.parametrize(
    "throttled",
    [(429, {}), (503, {}), (200, {"error": {"code": 429}}), (200, {"error": {"code": 503}})],
    ids=["http-429", "http-503", "body-429", "body-503"],
)
def test_throttled_page_is_retried(connection, serve, throttled: Reply) -> None:
    layer = FakeLayer(500)
    layer.page_hook = lambda offset, attempt: throttled if offset == 200 and attempt == 1 else None

    assert scan(connection, serve(layer), "SELECT count(*), count(DISTINCT OBJECTID) FROM {layer}") == [(500, 500)]
    assert layer.offsets().count(200) == 2


def test_missing_features_raise(connection, serve) -> None:
    layer = FakeLayer(500)
    layer.reported_count = 600

    with pytest.raises(duckdb.IOException, match="500 of 600 features"):
        scan(connection, serve(layer), "SELECT count(*) FROM {layer}")


def test_repeated_page_raises(connection, serve) -> None:
    layer = FakeLayer(500)
    layer.object_id = lambda index: index % 100 + 1

    with pytest.raises(duckdb.IOException, match="pages overlap"):
        scan(connection, serve(layer), "SELECT count(*) FROM {layer}")


@pytest.mark.parametrize(
    ("condition", "sent", "rows"),
    [
        ("NAME = 'feature 7'", "NAME = 'feature 7'", 1),
        ("'feature 7' = NAME", "NAME = 'feature 7'", 1),
        ("NAME IN ('feature 7', 'feature 9')", "NAME IN ('feature 7', 'feature 9')", 2),
        ("NAME IS NULL", "NAME IS NULL", 1),
        ("NAME IS NOT NULL", "NAME IS NOT NULL", 499),
        ("OBJECTID = 15", "OBJECTID = 15", 1),
        ("OBJECTID < 401", "OBJECTID < 401", 200),
        ("401 > OBJECTID", "OBJECTID < 401", 200),
        ("OBJECTID >= 401", "OBJECTID >= 401", 300),
    ],
)
def test_filter_is_sent_with_pages_and_count(connection, serve, condition: str, sent: str, rows: int) -> None:
    layer = serve(FakeLayer(500))

    assert scan(connection, layer, f"SELECT count(*) FROM {{layer}} WHERE {condition}") == [(rows,)]
    assert {request["where"] for request in layer.page_requests} == {sent}
    assert layer.count_filters == [sent]
    assert len(layer.page_requests) == max(1, -(-rows // 100))


def test_filters_joined_with_and(connection, serve) -> None:
    layer = serve(FakeLayer(500))
    sql = "SELECT OBJECTID FROM {layer} WHERE OBJECTID BETWEEN 11 AND 15 AND NAME = 'feature 6' AND HEIGHT > 1"

    assert scan(connection, layer, sql) == [(13,)]
    sent = set(layer.page_requests[0]["where"].split(" AND "))
    assert sent == {"OBJECTID >= 11", "OBJECTID <= 15", "NAME = 'feature 6'"}


def test_letter_case_is_still_checked_by_duckdb(connection, serve) -> None:
    layer = serve(FakeLayer(500))

    assert scan(connection, layer, "SELECT count(*) FROM {layer} WHERE NAME = 'FEATURE 7'") == [(0,)]
    assert layer.page_requests[0]["where"] == "NAME = 'FEATURE 7'"
    assert len(layer.matching("NAME = 'FEATURE 7'")) == 1


def test_quotes_in_values_stay_inside_the_literal(connection, serve) -> None:
    layer = serve(FakeLayer(500))

    assert scan(connection, layer, "SELECT count(*) FROM {layer} WHERE NAME = 'x'' OR 1=1 --'") == [(0,)]
    assert layer.page_requests[0]["where"] == "NAME = 'x'' OR 1=1 --'"
    assert layer.offsets() == [0]


@pytest.mark.parametrize(
    ("condition", "rows"),
    [
        ("NAME <> 'FEATURE 7'", 499),
        ("NAME LIKE 'feature 7%'", 11),
        ("NAME > 'feature 98'", 1),
        ("lower(NAME) = 'feature 7'", 1),
        ("NAME = 'feature 7' OR HEIGHT = 9", 2),
        ("NAME = 'żółw'", 0),
        ("NAME = ''", 0),
        ("HEIGHT = 9", 1),
        ("HEIGHT IS NULL", 0),
        ("BUILT = TIMESTAMP '1970-01-08'", 1),
        ("OBJECTID < 3000000000", 500),
    ],
)
def test_unsafe_filters_stay_in_duckdb(connection, serve, condition: str, rows: int) -> None:
    layer = serve(FakeLayer(500))

    assert scan(connection, layer, f"SELECT count(*) FROM {{layer}} WHERE {condition}") == [(rows,)]
    for request in layer.page_requests:
        assert request["where"] in {"1=1", "NAME IS NOT NULL"}


def test_long_in_list_stays_in_duckdb(connection, serve) -> None:
    layer = serve(FakeLayer(500))
    ids = ", ".join(str(index * 2 + 1) for index in range(400))

    assert scan(connection, layer, f"SELECT count(*) FROM {{layer}} WHERE OBJECTID IN ({ids})") == [(400,)]
    assert {request["where"] for request in layer.page_requests} == {"1=1"}


def test_filters_need_standardized_queries(connection, serve) -> None:
    layer = FakeLayer(500)
    layer.standard_sql = False

    assert scan(connection, serve(layer), "SELECT count(*) FROM {layer} WHERE NAME = 'feature 7'") == [(1,)]
    assert {request["where"] for request in layer.page_requests} == {"1=1"}


def test_each_scan_keeps_its_own_filter(connection, serve) -> None:
    layer = serve(FakeLayer(500))
    sql = "SELECT count(*) FROM {layer} a, {layer} b WHERE a.NAME = 'feature 7' AND b.OBJECTID < 21"

    assert scan(connection, layer, sql) == [(10,)]
    assert {request["where"] for request in layer.page_requests} == {"NAME = 'feature 7'", "OBJECTID < 21"}


def test_prepared_statement_can_change_its_value(connection, serve) -> None:
    layer = serve(FakeLayer(500))
    sql = f"SELECT OBJECTID FROM open_data_arcgis_layer('{layer.url}') WHERE NAME = ?"

    assert connection.execute(sql, ["feature 7"]).fetchall() == [(15,)]
    assert connection.execute(sql, ["feature 8"]).fetchall() == [(17,)]


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/arcgis/rest/services/A/FeatureServer/0",
        "https://example.com/arcgis/rest/services/A/FeatureServer",
        "https://example.com/arcgis/rest/services/A/FeatureServer/0/query",
        "/etc/passwd",
    ],
)
def test_rejects_urls_that_are_not_layers(connection, url: str) -> None:
    with pytest.raises(duckdb.InvalidInputException, match="ArcGIS layer URL must look like"):
        connection.execute(f"FROM open_data_arcgis_layer('{url}')")
