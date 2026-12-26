"""Request contract of the native open_data_api_query reader's PxWeb dialect, against a fake server.

Needs a built extension: set ``ODD_EXTENSION_PATH`` to an ``open_data_duck.duckdb_extension``
built for the installed DuckDB version. CI runs it against the distribution artifact.

The fake service speaks the PxWeb API v2 subset SSB and SCB expose: ``/tables/<id>/metadata``
answers JSON-stat 2 (``id`` order plus ``dimension.<code>.category.index``); ``/tables/<id>/data``
takes one ``valueCodes[<dim>]`` comma list per dimension (``*`` selects all), refuses an unknown
code with 400 ``Non-existent value`` and a selection above ``maxDataCells`` with 400, and
answers one CSV with codes (``outputFormatParams=UseCodes``) and ``..`` for a missing value.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import duckdb
import pytest

EXTENSION_PATH = os.environ.get("ODD_EXTENSION_PATH")

# A local dev build is stamped with the duckdb submodule commit rather than the release tag.
METADATA_MISMATCH = {"allow_extensions_metadata_mismatch": "true"} if os.environ.get("ODD_ALLOW_METADATA_MISMATCH") else {}

pytestmark = pytest.mark.skipif(not EXTENSION_PATH, reason="set ODD_EXTENSION_PATH to a built extension")

TABLE_PATH = "/api/pxwebapi/v2/tables/14310"
# Region codes deliberately do not sort as text in metadata order ('0' < '03' < '0301' would,
# but '31' before '0301' does not), so a range on Region must stay in DuckDB.
REGIONS = ["0", "31", "0301", "3103", "4601", "5001"]
TYPES = ["00", "01", "02", "03"]
CONTENTS = ["KvPris", "Omsetninger"]
PERIODS = ["2025K1", "2025K2", "2025K3", "2025K4", "2026K1", "2026K2", "2026K3"]
DIMENSIONS = {"Region": REGIONS, "Boligtype": TYPES, "ContentsCode": CONTENTS, "Tid": PERIODS}
COLUMNS = [["Region", "VARCHAR"], ["Boligtype", "VARCHAR"], ["Tid", "VARCHAR"], ["KvPris", "BIGINT"], ["Omsetninger", "BIGINT"]]
FILTERS = {"Region": {"type": "text"}, "Boligtype": {"type": "text"}, "Tid": {"type": "period"}}


def _cell(region: str, dwelling: str, period: str, content: str) -> int | None:
    base = (DIMENSIONS["Region"].index(region) + 1) * 1000 + (TYPES.index(dwelling) + 1) * 100 + PERIODS.index(period)
    if content == "KvPris":
        # Small regions publish no price for detached houses: suppressed, written as '..'.
        return None if region in ("31", "3103") and dwelling == "01" else base * 10
    return base


class FakePxWeb:
    """One PxWeb v2 table with a cell cap, answering metadata (JSON-stat 2) and CSV data."""

    def __init__(self, max_cells: int = 1_000_000) -> None:
        self.max_cells = max_cells
        self.requests: list[dict[str, str]] = []
        self.metadata_requests = 0
        self.user_agents: list[str] = []
        self.url = ""
        self._lock = threading.Lock()

    def metadata(self) -> dict:
        return {
            "version": "2.0",
            "class": "dataset",
            "label": "14310: fake",
            "id": list(DIMENSIONS),
            "size": [len(codes) for codes in DIMENSIONS.values()],
            "role": {"time": ["Tid"], "geo": ["Region"], "metric": ["ContentsCode"]},
            "dimension": {
                code: {
                    "label": code,
                    "category": {"index": {value: position for position, value in enumerate(values)}, "label": dict.fromkeys(values, code)},
                    "extension": {"elimination": code == "Boligtype", "show": "code"},
                }
                for code, values in DIMENSIONS.items()
            },
        }

    def selection(self, query: dict[str, str], dimension: str) -> list[str]:
        raw = query.get(f"valueCodes[{dimension}]")
        if raw is None:
            if dimension == "Boligtype":
                return ["00"]  # eliminated to the total, as SSB does
            raise ValueError("Missing selection for mandantory variable")
        if raw == "*":
            return DIMENSIONS[dimension]
        codes = raw.split(",")
        for code in codes:
            if code not in DIMENSIONS[dimension]:
                raise ValueError("Non-existent value")
        return [code for code in DIMENSIONS[dimension] if code in codes]

    def reply(self, path: str, query: dict[str, str], user_agent: str) -> tuple[int, str, str]:
        if path == TABLE_PATH + "/metadata":
            with self._lock:
                self.metadata_requests += 1
            assert query.get("outputFormat") == "json-stat2"
            return 200, "application/json", json.dumps(self.metadata())
        assert path == TABLE_PATH + "/data", path
        with self._lock:
            self.requests.append(query)
            self.user_agents.append(user_agent)
        assert query.get("outputFormat") == "csv"
        assert query.get("outputFormatParams") == "UseCodes"
        try:
            selected = {dimension: self.selection(query, dimension) for dimension in DIMENSIONS}
        except ValueError as error:
            return 400, "application/json", json.dumps({"type": "Parameter error", "title": str(error), "status": 400})
        cells = 1
        for codes in selected.values():
            cells *= len(codes)
        if cells > self.max_cells:
            return 400, "application/json", json.dumps({"type": "Parameter error", "title": "Too many data cells", "status": 400})
        lines = [",".join(f'"{name}"' for name in ["Region", "Boligtype", "Tid", *selected["ContentsCode"]])]
        for region in selected["Region"]:
            for dwelling in selected["Boligtype"]:
                for period in selected["Tid"]:
                    values = []
                    for content in selected["ContentsCode"]:
                        cell = _cell(region, dwelling, period, content)
                        values.append(".." if cell is None else str(cell))
                    lines.append(",".join([f'"{region}"', f'"{dwelling}"', f'"{period}"', *values]))
        return 200, "text/csv", "\r\n".join(lines) + "\r\n"

    def selections(self, dimension: str) -> list[str | None]:
        return [request.get(f"valueCodes[{dimension}]") for request in self.requests]


@pytest.fixture
def serve() -> Iterator[Callable[[FakePxWeb], FakePxWeb]]:
    servers: list[ThreadingHTTPServer] = []

    def start(resource: FakePxWeb) -> FakePxWeb:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parts = urlsplit(self.path)
                query = {key: values[0] for key, values in parse_qs(parts.query, keep_blank_values=True).items()}
                status, content_type, body = resource.reply(parts.path, query, self.headers.get("User-Agent", ""))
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
        resource.url = f"http://127.0.0.1:{server.server_port}{TABLE_PATH}/data"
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


def template(resource: FakePxWeb, *, contents: str = "%2A") -> str:
    return (
        f"{resource.url}?lang=en&outputFormat=csv&outputFormatParams=UseCodes"
        f"&valueCodes%5BRegion%5D={{Region}}&valueCodes%5BBoligtype%5D={{Boligtype}}"
        f"&valueCodes%5BContentsCode%5D={contents}&valueCodes%5BTid%5D={{Tid}}&stub=Region,Boligtype,Tid&heading=ContentsCode"
    )


def reader(
    resource: FakePxWeb,
    *,
    columns: list | None = COLUMNS,
    filters: dict | None = None,
    page_size: int | None = None,
    url: str | None = None,
) -> str:
    api: dict = {"dialect": "pxweb", "filters": filters if filters is not None else FILTERS}
    if columns is not None:
        api["columns"] = columns
    options: dict = {"api": api, "ref": "odd.fake.latest.price_per_sqm", "example": "Boligtype = '03' AND Tid = '2026K3'"}
    if page_size:
        options["page_size"] = page_size
    return f"open_data_api_query('{url or template(resource)}', '{json.dumps(options).replace(chr(39), chr(39) * 2)}')"


def local_copy() -> duckdb.DuckDBPyConnection:
    """The fake cube as a plain DuckDB table, to compute what a query should return."""
    local = duckdb.connect()
    local.execute("CREATE TABLE local (Region VARCHAR, Boligtype VARCHAR, Tid VARCHAR, KvPris BIGINT, Omsetninger BIGINT)")
    local.executemany(
        "INSERT INTO local VALUES (?, ?, ?, ?, ?)",
        [
            (region, dwelling, period, _cell(region, dwelling, period, "KvPris"), _cell(region, dwelling, period, "Omsetninger"))
            for region in REGIONS
            for dwelling in TYPES
            for period in PERIODS
        ],
    )
    return local


def scan(connection: duckdb.DuckDBPyConnection, resource: FakePxWeb, sql: str, **kwargs) -> list[tuple]:
    return connection.execute(sql.format(t=reader(resource, **kwargs))).fetchall()


def expected(sql: str) -> list[tuple]:
    return local_copy().execute(sql.format(t="local")).fetchall()


def test_equality_and_in_select_exact_code_lists(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT * FROM {t} WHERE Region IN ('0', '0301', '4601') AND Boligtype = '03' AND Tid = '2026K3' ORDER BY Region"
    rows = scan(connection, resource, sql)
    assert rows == expected(sql)
    assert len(rows) == 3
    assert resource.metadata_requests == 1
    (request,) = resource.requests
    assert request["valueCodes[Region]"] == "0,0301,4601"
    assert request["valueCodes[Boligtype]"] == "03"
    assert request["valueCodes[Tid]"] == "2026K3"
    assert request["valueCodes[ContentsCode]"] == "*"
    assert request["outputFormatParams"] == "UseCodes"
    assert resource.user_agents[0].startswith("open-data-duck/")


def test_unset_optional_dimension_selects_everything(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT count(*), count(DISTINCT Region) FROM {t} WHERE Boligtype = '03' AND Tid = '2026K3'"
    assert scan(connection, resource, sql) == expected(sql) == [(len(REGIONS), len(REGIONS))]
    # The whole dimension is sent as `*`, not as a list of every code.
    assert resource.selections("Region") == ["*"]


def test_no_where_reads_the_whole_cube(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT count(*) FROM {t}"
    assert scan(connection, resource, sql) == expected(sql) == [(len(REGIONS) * len(TYPES) * len(PERIODS),)]
    assert len(resource.requests) == 1


def test_period_range_uses_metadata_order(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT count(*), min(Tid), max(Tid) FROM {t} WHERE Region = '0301' AND Boligtype = '03' AND Tid BETWEEN '2025K3' AND '2026K1'"
    assert scan(connection, resource, sql) == expected(sql) == [(3, "2025K3", "2026K1")]
    assert resource.selections("Tid") == ["2025K3,2025K4,2026K1"]

    sql = "SELECT count(*) FROM {t} WHERE Region = '0301' AND Boligtype = '03' AND Tid > '2026K1' AND Tid < '2026K3'"
    assert scan(connection, resource, sql) == expected(sql) == [(1,)]
    assert resource.selections("Tid")[-1] == "2026K2"

    sql = "SELECT count(*) FROM {t} WHERE Region = '0301' AND Boligtype = '03' AND Tid >= '2026K2'"
    assert scan(connection, resource, sql) == expected(sql) == [(2,)]
    assert resource.selections("Tid")[-1] == "2026K2,2026K3"


def test_range_on_unordered_codes_stays_in_duckdb(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT count(*) FROM {t} WHERE Region >= '31' AND Boligtype = '03' AND Tid = '2026K3'"
    assert scan(connection, resource, sql) == expected(sql)
    # Region codes do not sort as text in metadata order, so every region is requested.
    assert resource.selections("Region") == ["*"]


def test_unknown_code_is_not_sent_and_matches_nothing(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT count(*) FROM {t} WHERE Region IN ('0301', '9999') AND Boligtype = '03' AND Tid = '2026K3'"
    assert scan(connection, resource, sql) == [(1,)]
    assert resource.selections("Region") == ["0301"]

    sql = "SELECT count(*) FROM {t} WHERE Region = '9999' AND Boligtype = '03' AND Tid = '2026K3'"
    assert scan(connection, resource, sql) == [(0,)]
    # Nothing can match: no data request at all (the API would answer 400 Non-existent value).
    assert len(resource.requests) == 1


def test_contradicting_equalities_send_no_request(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT count(*) FROM {t} WHERE Region = '0301' AND Region = '4601' AND Tid = '2026K3'"
    assert scan(connection, resource, sql) == [(0,)]
    assert resource.requests == []


def test_case_is_preserved_in_codes(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT count(*) FROM {t} WHERE Region = '0301' AND Boligtype = '03' AND Tid = '2026k3'"
    # '2026k3' is not a code the metadata knows; SSB happens to match case-insensitively, but
    # DuckDB would then drop the row anyway, so nothing is requested.
    assert scan(connection, resource, sql) == [(0,)]
    assert resource.requests == []


def test_selection_syntax_in_a_value_is_not_sent(connection, serve) -> None:
    resource = serve(FakePxWeb())
    for value in ("*", "0301,4601", "top(2)", "03*", "a&b", "x=y"):
        sql = f"SELECT count(*) FROM {{t}} WHERE Region = '{value.replace(chr(39), chr(39) * 2)}' AND Boligtype = '03' AND Tid = '2026K3'"
        assert scan(connection, resource, sql) == [(0,)]
    # A refused value drops the condition: every region is requested and DuckDB filters.
    assert all(selection == "*" for selection in resource.selections("Region"))


def test_null_markers_read_as_null_in_numeric_columns(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT Region, KvPris, Omsetninger FROM {t} WHERE Region IN ('31', '0301') AND Boligtype = '01' AND Tid = '2026K3' ORDER BY Region"
    rows = scan(connection, resource, sql)
    assert rows == expected(sql)
    assert rows[1][0] == "31" and rows[1][1] is None and rows[1][2] is not None


def test_wide_selection_is_split_under_the_cell_cap(connection, serve) -> None:
    # 6 regions x 4 types x 2 contents x 7 periods = 336 cells; a cap of 100 forces splits.
    resource = serve(FakePxWeb(max_cells=100))
    sql = "SELECT count(*), count(DISTINCT Region || Boligtype || Tid), sum(Omsetninger) FROM {t}"
    assert scan(connection, resource, sql, page_size=100) == expected(sql)
    assert len(resource.requests) >= 4
    # Every request is complete in itself and the union is the whole cube, with no overlap.
    seen: set[tuple[str, str, str]] = set()
    for request in resource.requests:
        regions = resource.selection(request, "Region")
        dwellings = resource.selection(request, "Boligtype")
        periods = resource.selection(request, "Tid")
        assert len(regions) * len(dwellings) * len(periods) * len(CONTENTS) <= 100
        for key in ((r, d, p) for r in regions for d in dwellings for p in periods):
            assert key not in seen
            seen.add(key)
    assert len(seen) == len(REGIONS) * len(TYPES) * len(PERIODS)
    assert resource.metadata_requests == 1


def test_long_code_lists_are_split_under_the_url_length_limit(connection, serve) -> None:
    # SSB answers 404 for URLs over about 2,100 characters. A range on a long, text-ordered
    # dimension resolves to hundreds of codes; the reader splits them across requests so
    # every URL stays under its budget, and sends `*` when a request covers the whole dimension.
    long_regions = [f"R{i:05d}" for i in range(500)]
    DIMENSIONS["Region"] = long_regions
    try:
        resource = serve(FakePxWeb())
        sql = "SELECT count(*) FROM {t} WHERE Boligtype = '03' AND Tid = '2026K3'"
        assert scan(connection, resource, sql) == [(500,)]
        assert resource.selections("Region") == ["*"]

        sql = "SELECT count(*), min(Region), max(Region) FROM {t} WHERE Boligtype = '03' AND Tid = '2026K3' AND Region >= 'R00100'"
        assert scan(connection, resource, sql) == [(400, "R00100", "R00499")]
        split = resource.requests[1:]
        assert len(split) >= 2
        for request in split:
            url = resource.url + "?" + "&".join(f"{key}={value}" for key, value in request.items())
            assert len(url) < 2000
        assert sorted(code for request in split for code in request["valueCodes[Region]"].split(",")) == long_regions[100:]
    finally:
        DIMENSIONS["Region"] = REGIONS


def test_fixed_template_selection_counts_toward_the_cap(connection, serve) -> None:
    # ContentsCode fixed to one measure halves the cells per request: 168 cells fit 2 requests of <=100.
    resource = serve(FakePxWeb(max_cells=100))
    url = template(resource, contents="KvPris")
    sql = "SELECT count(*) FROM {t}"
    assert scan(connection, resource, sql, page_size=100, url=url, columns=[["Region", "VARCHAR"], ["Boligtype", "VARCHAR"], ["Tid", "VARCHAR"], ["KvPris", "BIGINT"]]) == [(168,)]
    assert len(resource.requests) == 2
    assert all(request["valueCodes[ContentsCode]"] == "KvPris" for request in resource.requests)


def test_required_filter_missing_fails_before_any_request(connection, serve) -> None:
    resource = serve(FakePxWeb())
    filters = {**FILTERS, "Tid": {"type": "period", "required": True}}
    with pytest.raises(duckdb.InvalidInputException, match=r"odd\.fake\.latest\.price_per_sqm needs a Tid filter, e\.g\. WHERE Boligtype = '03' AND Tid = '2026K3'"):
        scan(connection, resource, "SELECT * FROM {t} WHERE Region = '0301'", filters=filters)
    assert resource.requests == [] and resource.metadata_requests == 0

    sql = "SELECT count(*) FROM {t} WHERE Region = '0301' AND Tid >= '2026K2'"
    assert scan(connection, resource, sql, filters=filters) == expected(sql)


def test_default_fills_an_unset_dimension(connection, serve) -> None:
    resource = serve(FakePxWeb())
    filters = {**FILTERS, "Boligtype": {"type": "text", "default": "00"}}
    sql = "SELECT count(*), min(Boligtype), max(Boligtype) FROM {t} WHERE Region = '0301' AND Tid = '2026K3'"
    assert scan(connection, resource, sql, filters=filters) == [(1, "00", "00")]
    assert resource.selections("Boligtype") == ["00"]
    # An explicit filter wins over the default.
    sql = "SELECT count(*) FROM {t} WHERE Region = '0301' AND Boligtype = '03' AND Tid = '2026K3'"
    assert scan(connection, resource, sql, filters=filters) == [(1,)]
    assert resource.selections("Boligtype")[-1] == "03"


def test_or_and_functions_stay_in_duckdb(connection, serve) -> None:
    resource = serve(FakePxWeb())
    sql = "SELECT count(*) FROM {t} WHERE (Region = '0301' OR Region = '4601') AND Boligtype = '03' AND Tid = '2026K3'"
    assert scan(connection, resource, sql) == expected(sql) == [(2,)]
    assert resource.selections("Region") == ["*"]

    sql = "SELECT count(*) FROM {t} WHERE Region = '0301' AND Boligtype = '03' AND Tid LIKE '2026%'"
    assert scan(connection, resource, sql) == expected(sql) == [(3,)]
    assert resource.selections("Tid")[-1] == "*"


def test_pxweb_needs_declared_columns(connection, serve) -> None:
    resource = serve(FakePxWeb())
    with pytest.raises(duckdb.InvalidInputException, match="must declare api.columns"):
        scan(connection, resource, "SELECT * FROM {t} WHERE Region = '0301'", columns=None)
    assert resource.requests == []


def test_pxweb_template_rules(connection, serve) -> None:
    resource = serve(FakePxWeb())
    with pytest.raises(duckdb.InvalidInputException, match="has no {Tid:min} variable"):
        scan(connection, resource, "SELECT * FROM {t}", url=template(resource).replace("{Tid}", "{Tid:min}"))
    with pytest.raises(duckdb.InvalidInputException, match="has no {where} variable"):
        scan(connection, resource, "SELECT * FROM {t}", url=template(resource).replace("{Tid}", "{where}"))
    with pytest.raises(duckdb.InvalidInputException, match="must set outputFormatParams=UseCodes"):
        scan(connection, resource, "SELECT * FROM {t}", url=template(resource).replace("UseCodes", "UseTexts"))
    assert resource.requests == []
