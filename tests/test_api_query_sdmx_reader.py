"""Request contract of the native open_data_api_query reader's SDMX dialect, against a fake server.

Needs a built extension: set ``ODD_EXTENSION_PATH`` to an ``open_data_duck.duckdb_extension``
built for the installed DuckDB version. CI runs it against the distribution artifact.

The fake service speaks the Eurostat / ECB / OECD subset of SDMX 2.1 REST: a positional series
key ``/data/<flow>/<dim1>.<dim2>.<dim3>`` where a slot is one code, a ``+`` list, or empty / ``*``
for every code; ``startPeriod`` / ``endPeriod`` as an inclusive range; one SDMX-CSV document whose
header carries provider labels (``LAST UPDATE``, ``TIME_PERIOD``); an XML SOAP fault for an unknown
code (Eurostat) and 404 ``NoRecordsFound`` when the key matches no observation (OECD).
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import duckdb
import pytest

EXTENSION_PATH = os.environ.get("ODD_EXTENSION_PATH")

# A local dev build is stamped with the duckdb submodule commit rather than the release tag.
METADATA_MISMATCH = {"allow_extensions_metadata_mismatch": "true"} if os.environ.get("ODD_ALLOW_METADATA_MISMATCH") else {}

pytestmark = pytest.mark.skipif(not EXTENSION_PATH, reason="set ODD_EXTENSION_PATH to a built extension")

DATA_PATH = "/sdmx/2.1/data/prc_fake"
HEADER = ["DATAFLOW", "LAST UPDATE", "freq", "unit", "coicop18", "geo", "TIME_PERIOD", "OBS_VALUE", "OBS_FLAG"]
COLUMNS = [
    ["dataflow", "VARCHAR"],
    ["last_updated", "VARCHAR"],
    ["freq", "VARCHAR"],
    ["unit", "VARCHAR"],
    ["coicop18", "VARCHAR"],
    ["geo", "VARCHAR"],
    ["time_period", "VARCHAR"],
    ["obs_value", "DOUBLE"],
    ["obs_flag", "VARCHAR"],
]
FILTERS = {
    "unit": {"type": "text", "required": True},
    "coicop18": {"type": "text", "default": "TOTAL"},
    "geo": {"type": "text", "default": ""},
    "time_period": {"type": "period"},
}
UNITS = ["RCH_A", "I15"]
ITEMS = ["TOTAL", "CP01", "CP04"]
GEOS = ["EA", "DE", "FR", "IT"]
PERIODS = [f"{year}-{month:02d}" for year in (2024, 2025) for month in range(1, 13)]


class KeyError_(ValueError):
    """An unknown code in the key: Eurostat answers HTTP 400 with an XML fault."""


class FakeSdmx:
    """An SDMX dataflow with one observation per unit x item x geo x month."""

    def __init__(self, *, wildcard: str = "", empty_is_404: bool = False) -> None:
        self.wildcard = wildcard
        self.empty_is_404 = empty_is_404
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.accepts: list[str] = []
        self.user_agents: list[str] = []
        self.url = ""
        self._lock = threading.Lock()

    @staticmethod
    def rows() -> list[dict]:
        rows = []
        for unit in UNITS:
            for item in ITEMS:
                for geo in GEOS:
                    for index, period in enumerate(PERIODS):
                        base = 100.0 if unit == "I15" else 2.0
                        rows.append(
                            {
                                "unit": unit,
                                "coicop18": item,
                                "geo": geo,
                                "time_period": period,
                                "obs_value": round(base + index * 0.1 + GEOS.index(geo), 2),
                                "obs_flag": "p" if period == PERIODS[-1] else None,
                            }
                        )
        return rows

    def slot(self, text: str, codes: list[str]) -> list[str]:
        if text == "" or text == "*":
            return codes
        selected = text.split("+")
        unknown = [code for code in selected if code not in codes]
        if unknown:
            raise KeyError_(", ".join(unknown))
        return selected

    def reply(self, path: str, query: dict[str, str], headers: dict[str, str]) -> tuple[int, str, str]:
        assert path.startswith(DATA_PATH + "/"), path
        key = unquote(path[len(DATA_PATH) + 1 :])
        with self._lock:
            self.requests.append((key, query))
            self.accepts.append(headers.get("Accept", ""))
            self.user_agents.append(headers.get("User-Agent", ""))
        slots = key.split(".")
        if len(slots) != 4 or slots[0] != "M":
            return 400, "application/xml", _fault("Query is invalid as per its structure's definition.")
        try:
            units = self.slot(slots[1], UNITS)
            items = self.slot(slots[2], ITEMS)
            geos = self.slot(slots[3], GEOS)
        except KeyError_ as error:
            return 400, "application/xml", _fault(f"INVALID_QUERY_DIMENSION_VALUE: {error}")
        start = query.get("startPeriod")
        end = query.get("endPeriod")
        rows = [
            row
            for row in self.rows()
            if row["unit"] in units
            and row["coicop18"] in items
            and row["geo"] in geos
            and (start is None or row["time_period"] >= start)
            and (end is None or row["time_period"] <= end)
        ]
        if not rows and self.empty_is_404:
            return 404, "text/plain", "NoRecordsFound"
        lines = [",".join(HEADER)]
        for row in rows:
            lines.append(
                ",".join(
                    [
                        "ESTAT:PRC_FAKE(1.0)",
                        "17/12/26 11:00:00",
                        "M",
                        row["unit"],
                        row["coicop18"],
                        row["geo"],
                        row["time_period"],
                        str(row["obs_value"]),
                        row["obs_flag"] or "",
                    ]
                )
            )
        return 200, "application/vnd.sdmx.data+csv;version=1.0.0", "\r\n".join(lines) + "\r\n"

    def keys(self) -> list[str]:
        return [key for key, _ in self.requests]

    def periods(self) -> list[tuple[str | None, str | None]]:
        return [(query.get("startPeriod"), query.get("endPeriod")) for _, query in self.requests]


def _fault(message: str) -> str:
    escaped = message.replace("&", "&amp;").replace("'", "&apos;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        '<?xml version="1.0" encoding="UTF-8"?><S:Fault xmlns:S="http://schemas.xmlsoap.org/soap/envelope/">'
        f"<faultcode>150</faultcode><faultstring>{escaped}</faultstring></S:Fault>"
    )


@pytest.fixture
def serve() -> Iterator[Callable[[FakeSdmx], FakeSdmx]]:
    servers: list[ThreadingHTTPServer] = []

    def start(resource: FakeSdmx) -> FakeSdmx:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parts = urlsplit(self.path)
                query = {key: values[0] for key, values in parse_qs(parts.query, keep_blank_values=True).items()}
                status, content_type, body = resource.reply(parts.path, query, dict(self.headers))
                payload = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        resource.url = f"http://127.0.0.1:{server.server_port}{DATA_PATH}"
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
    resource: FakeSdmx,
    *,
    columns: list | None = COLUMNS,
    filters: dict | None = None,
    template: str | None = None,
) -> str:
    api: dict = {"dialect": "sdmx", "filters": filters if filters is not None else FILTERS}
    if columns is not None:
        api["columns"] = columns
    options: dict = {"api": api, "ref": "odd.fake.latest.hicp", "example": "unit = 'RCH_A' AND geo = 'EA'"}
    if template is None:
        template = f"{resource.url}/M.{{unit}}.{{coicop18}}.{{geo}}?startPeriod={{time_period:min}}&endPeriod={{time_period:max}}&format=SDMX-CSV"
    return f"open_data_api_query('{template}', '{json.dumps(options).replace(chr(39), chr(39) * 2)}')"


def local_copy(resource: FakeSdmx) -> duckdb.DuckDBPyConnection:
    """The fake dataflow as a plain DuckDB table, to compute what a query should return."""
    local = duckdb.connect()
    local.execute("CREATE TABLE local (unit VARCHAR, coicop18 VARCHAR, geo VARCHAR, time_period VARCHAR, obs_value DOUBLE, obs_flag VARCHAR)")
    local.executemany(
        "INSERT INTO local VALUES (?, ?, ?, ?, ?, ?)",
        [(r["unit"], r["coicop18"], r["geo"], r["time_period"], r["obs_value"], r["obs_flag"]) for r in resource.rows()],
    )
    return local


def scan(connection: duckdb.DuckDBPyConnection, resource: FakeSdmx, sql: str, **kwargs) -> list[tuple]:
    return connection.execute(sql.format(t=reader(resource, **kwargs))).fetchall()


def expected(resource: FakeSdmx, sql: str) -> list[tuple]:
    """What the facade should return: the fixture's `coicop18` default (TOTAL) applies whenever the
    query does not filter that dimension, exactly as the registry default does on the real table."""
    if "coicop18" not in sql:
        sql = sql.replace(" WHERE ", " WHERE coicop18 = 'TOTAL' AND ", 1)
    return local_copy(resource).execute(sql.format(t="local")).fetchall()


UNIT = "unit = 'RCH_A'"


def test_required_filter_missing_fails_before_any_request(connection, serve) -> None:
    resource = serve(FakeSdmx())
    with pytest.raises(duckdb.InvalidInputException, match=r"odd\.fake\.latest\.hicp needs a unit filter, e\.g\. WHERE unit = 'RCH_A' AND geo = 'EA'"):
        scan(connection, resource, "SELECT * FROM {t} WHERE geo = 'EA'")
    assert resource.requests == []


@pytest.mark.parametrize("where", ["unit <> 'RCH_A'", "unit LIKE 'RCH%'", "unit = 'RCH_A' OR geo = 'EA'", "lower(unit) = 'rch_a'", "unit > 'A'"])
def test_unsafe_unit_filters_do_not_satisfy_the_requirement(connection, serve, where: str) -> None:
    resource = serve(FakeSdmx())
    with pytest.raises(duckdb.InvalidInputException, match="needs a unit filter"):
        scan(connection, resource, f"SELECT * FROM {{t}} WHERE {where}")
    assert resource.requests == []


def test_equality_renders_the_key_and_defaults_fill_absent_slots(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*), count(DISTINCT geo) FROM {{t}} WHERE {UNIT}"
    assert scan(connection, resource, sql) == [(len(GEOS) * len(PERIODS), len(GEOS))]
    # coicop18 defaults to TOTAL, geo defaults to the empty (all) slot, no period window.
    assert resource.keys() == ["M.RCH_A.TOTAL."]
    assert resource.periods() == [(None, None)]
    assert resource.requests[0][1]["format"] == "SDMX-CSV"
    assert "startPeriod" not in resource.requests[0][1]
    assert "endPeriod" not in resource.requests[0][1]
    assert resource.accepts[0].startswith("application/vnd.sdmx.data+csv")
    assert resource.user_agents[0].startswith("open-data-duck/")


def test_in_list_renders_as_plus_joined_codes(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo IN ('EA', 'DE') AND coicop18 IN ('CP01', 'CP04')"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.keys() == ["M.RCH_A.CP01+CP04.EA+DE"]


def test_period_range_is_sent_as_start_and_end_period(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'EA' AND time_period BETWEEN '2025-01' AND '2025-06'"
    assert scan(connection, resource, sql) == [(6,)]
    assert resource.keys() == ["M.RCH_A.TOTAL.EA"]
    assert resource.periods() == [("2025-01", "2025-06")]


def test_period_equality_sets_both_bounds(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT geo, obs_value FROM {{t}} WHERE {UNIT} AND geo = 'DE' AND time_period = '2025-12'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.periods() == [("2025-12", "2025-12")]


def test_period_in_list_sets_the_outer_bounds(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'DE' AND time_period IN ('2025-03', '2024-11', '2025-01')"
    assert scan(connection, resource, sql) == [(3,)]
    # The API sees the covering window; DuckDB keeps only the listed months.
    assert resource.periods() == [("2024-11", "2025-03")]


def test_open_period_bound_drops_the_other_parameter(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'FR' AND time_period >= '2025-10'"
    assert scan(connection, resource, sql) == [(3,)]
    assert resource.periods() == [("2025-10", None)]
    assert "endPeriod" not in resource.requests[0][1]
    scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'FR' AND time_period < '2024-03'")
    assert resource.periods()[-1] == (None, "2024-03")


def test_exclusive_period_bound_is_widened_to_inclusive(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'FR' AND time_period > '2025-10' AND time_period < '2025-12'"
    # The API window is inclusive on both ends; DuckDB removes the two boundary months.
    assert scan(connection, resource, sql) == [(1,)]
    assert resource.periods() == [("2025-10", "2025-12")]


def test_codes_are_case_sensitive_and_sent_as_written(connection, serve) -> None:
    resource = serve(FakeSdmx())
    with pytest.raises(duckdb.IOException, match="INVALID_QUERY_DIMENSION_VALUE: rch_a"):
        scan(connection, resource, "SELECT count(*) FROM {t} WHERE unit = 'rch_a'")
    assert resource.keys() == ["M.rch_a.TOTAL."]


@pytest.mark.parametrize("code", ["EA+DE", "EA.DE", "EA/DE", "EA DE", "EA'", "O'MALLEY", ""])
def test_codes_that_would_change_the_key_grammar_stay_in_duckdb(connection, serve, code: str) -> None:
    resource = serve(FakeSdmx())
    literal = code.replace("'", "''")
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = '{literal}'"
    assert scan(connection, resource, sql) == [(0,)]
    # geo falls back to its default (every geo); the odd code is applied by DuckDB only.
    assert resource.keys() == ["M.RCH_A.TOTAL."]


def test_unsafe_optional_filters_stay_in_duckdb(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND (geo = 'EA' OR geo = 'DE') AND obs_flag IS NULL"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.keys() == ["M.RCH_A.TOTAL."]


def test_unpushable_filter_on_a_defaulted_slot_still_sends_the_default(connection, serve) -> None:
    """A slot needs a value; `<>` cannot be rendered, so the registry default goes out and the
    predicate is applied to what comes back. The registry warning documents this narrowing."""
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND coicop18 <> 'TOTAL'"
    assert scan(connection, resource, sql) == [(0,)]
    assert resource.keys() == ["M.RCH_A.TOTAL."]


def test_non_key_columns_are_applied_by_duckdb(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND obs_flag IS NOT NULL AND obs_value > 3"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.keys() == ["M.RCH_A.TOTAL."]


def test_star_wildcard_default_is_sent_verbatim(connection, serve) -> None:
    resource = serve(FakeSdmx(wildcard="*"))
    filters = {**FILTERS, "geo": {"type": "text", "default": "*"}}
    assert scan(connection, resource, f"SELECT count(DISTINCT geo) FROM {{t}} WHERE {UNIT}", filters=filters) == [(len(GEOS),)]
    assert resource.keys() == ["M.RCH_A.TOTAL.*"]


def test_plus_list_default_is_sent_verbatim(connection, serve) -> None:
    resource = serve(FakeSdmx())
    filters = {**FILTERS, "geo": {"type": "text", "default": "EA+DE"}}
    assert scan(connection, resource, f"SELECT count(DISTINCT geo) FROM {{t}} WHERE {UNIT}", filters=filters) == [(2,)]
    assert resource.keys() == ["M.RCH_A.TOTAL.EA+DE"]


def test_optional_only_table_reads_everything_without_a_where(connection, serve) -> None:
    resource = serve(FakeSdmx())
    filters = {"unit": {"type": "text", "default": ""}, "coicop18": {"type": "text", "default": ""}, "geo": {"type": "text", "default": ""}, "time_period": {"type": "period"}}
    rows = scan(connection, resource, "SELECT count(*) FROM {t}", filters=filters)
    assert rows == [(len(UNITS) * len(ITEMS) * len(GEOS) * len(PERIODS),)]
    assert resource.keys() == ["M..."]
    assert resource.periods() == [(None, None)]


def test_one_document_is_the_whole_answer(connection, serve) -> None:
    resource = serve(FakeSdmx())
    scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {UNIT}")
    assert len(resource.requests) == 1
    assert not any(key.startswith("$") for key in resource.requests[0][1])


def test_not_found_is_an_empty_result(connection, serve) -> None:
    resource = serve(FakeSdmx(empty_is_404=True))
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'EA' AND time_period BETWEEN '2030-01' AND '2030-02'"
    assert scan(connection, resource, sql) == [(0,)]
    assert resource.periods() == [("2030-01", "2030-02")]


def test_empty_document_is_an_empty_result(connection, serve) -> None:
    resource = serve(FakeSdmx())
    sql = f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'EA' AND time_period BETWEEN '2030-01' AND '2030-02'"
    assert scan(connection, resource, sql) == [(0,)]


def test_xml_fault_is_reported(connection, serve) -> None:
    resource = serve(FakeSdmx())
    with pytest.raises(duckdb.IOException, match="INVALID_QUERY_DIMENSION_VALUE: XX"):
        scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'XX'")


def test_columns_map_by_position_and_types_apply(connection, serve) -> None:
    resource = serve(FakeSdmx())
    described = scan(connection, resource, "SELECT column_name, column_type FROM (DESCRIBE FROM {t})")
    assert described == [tuple(column) for column in COLUMNS]
    rows = scan(connection, resource, f"SELECT dataflow, last_updated, freq, unit, geo, time_period, obs_value, obs_flag FROM {{t}} WHERE {UNIT} AND geo = 'EA' AND time_period IN ('2024-01', '2025-12') ORDER BY time_period")
    assert rows == [
        ("ESTAT:PRC_FAKE(1.0)", "17/12/26 11:00:00", "M", "RCH_A", "EA", "2024-01", 2.0, None),
        ("ESTAT:PRC_FAKE(1.0)", "17/12/26 11:00:00", "M", "RCH_A", "EA", "2025-12", 4.3, "p"),
    ]


def test_column_count_mismatch_is_reported(connection, serve) -> None:
    resource = serve(FakeSdmx())
    with pytest.raises(duckdb.IOException, match="API response has 9 columns; api.columns declares 8"):
        scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {UNIT}", columns=COLUMNS[:-1])


def test_sdmx_requires_declared_columns(connection, serve) -> None:
    resource = serve(FakeSdmx())
    with pytest.raises(duckdb.InvalidInputException, match="dialect 'sdmx' needs api.columns"):
        scan(connection, resource, "SELECT * FROM {t}", columns=None)
    assert resource.requests == []


def test_where_variable_is_a_bind_error(connection, serve) -> None:
    resource = serve(FakeSdmx())
    template = f"{resource.url}/M.{{unit}}.TOTAL.EA?filter={{where}}"
    with pytest.raises(duckdb.InvalidInputException, match="dialect 'sdmx' has no {where} variable"):
        scan(connection, resource, "SELECT * FROM {t}", template=template)
    assert resource.requests == []


def test_key_slot_without_default_or_filter_is_required(connection, serve) -> None:
    resource = serve(FakeSdmx())
    filters = {**FILTERS, "geo": {"type": "text"}}
    with pytest.raises(duckdb.InvalidInputException, match="needs a geo filter"):
        scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {UNIT}", filters=filters)
    assert resource.requests == []
    assert scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo = 'IT'", filters=filters) == [(len(PERIODS),)]


def test_over_long_in_list_stays_in_duckdb(connection, serve) -> None:
    resource = serve(FakeSdmx())
    geos = ", ".join(f"'G{index}'" for index in range(200))
    scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE {UNIT} AND geo IN ({geos}, 'EA')")
    assert resource.keys() == ["M.RCH_A.TOTAL."]
