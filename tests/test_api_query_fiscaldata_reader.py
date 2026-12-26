"""Request contract of the native open_data_api_query reader's Fiscal Data dialect, against a fake server.

Needs a built extension: set ``ODD_EXTENSION_PATH`` to an ``open_data_duck.duckdb_extension``
built for the installed DuckDB version. CI runs it against the distribution artifact.

The fake service speaks the Treasury Fiscal Data API grammar: ``filter=col:op:value,...`` with
``eq``/``lt``/``lte``/``gt``/``gte``/``in``, no quoting, ``sort=``, ``page[size]``/``page[number]``
paging (``page[size]`` at most 10,000), a quoted CSV answer where NULL is the text ``null``, and
HTTP 404 ``Not Found`` for an unknown field, an unknown operator or a page past the last row.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import duckdb
import pytest

EXTENSION_PATH = os.environ.get("ODD_EXTENSION_PATH")

# A local dev build is stamped with the duckdb submodule commit rather than the release tag.
METADATA_MISMATCH = {"allow_extensions_metadata_mismatch": "true"} if os.environ.get("ODD_ALLOW_METADATA_MISMATCH") else {}

pytestmark = pytest.mark.skipif(not EXTENSION_PATH, reason="set ODD_EXTENSION_PATH to a built extension")

DATASET_PATH = "/services/api/fiscal_service/v1/accounting/od/fake_rates"
FIELDS = ["record_date", "country", "currency", "exchange_rate", "src_line_nbr", "note"]
COLUMNS = [
    ["record_date", "DATE"],
    ["country", "VARCHAR"],
    ["currency", "VARCHAR"],
    ["exchange_rate", "VARCHAR"],
    ["src_line_nbr", "BIGINT"],
    ["note", "VARCHAR"],
]
FILTERS = {
    "record_date": {"type": "date"},
    "country": {"type": "text"},
    "currency": {"type": "text"},
    "src_line_nbr": {"type": "integer"},
}

def _quarter_end(index: int) -> date:
    """Quarter-end record dates from 2024-03-31 on, as Fiscal Data publishes them."""
    year, quarter = divmod(index, 4)
    month = 3 * (quarter + 1)
    first_of_next = date(2024 + year + (month == 12), month % 12 + 1, 1)
    return first_of_next - timedelta(days=1)


COUNTRIES = ["Canada", "Cote D'Ivoire", "Antigua & Barbuda", "canada", "Cambodia (Khmer)"]
CURRENCIES = ["Dollar", "Cfa Franc", "East Caribbean Dollar", "Dollar", "Riel"]
NOTES = ["amended", None]
MAX_PAGE_SIZE = 10000

_ITEM = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):(eq|lt|lte|gt|gte|in):(.*)$", re.DOTALL)


class NotFound(Exception):
    pass


def _decode_once_more(value: str) -> str:
    """The real service percent-decodes filter values a second time."""
    return unquote(value)


def _parse_filter(text: str) -> list[tuple[str, str, list[str]]]:
    if text == "":
        return []
    result: list[tuple[str, str, list[str]]] = []
    pending: list[str] | None = None
    for item in text.split(","):
        if pending is not None:
            # The comma split tore an IN list apart: `c:in:(a`, `b)`.
            pending.append(item)
            if item.endswith(")"):
                pending = None
            continue
        match = _ITEM.match(item)
        if not match:
            # Also `a,` and `,a`: the real service answers an empty body or 404; the fake is strict.
            raise NotFound()
        field, operator, value = match.groups()
        if field not in FIELDS:
            raise NotFound()
        values = [value]
        result.append((field, operator, values))
        if operator == "in":
            if not value.startswith("("):
                raise NotFound()
            if not value.endswith(")"):
                pending = values
    if pending is not None:
        raise NotFound()
    parsed = []
    for field, operator, values in result:
        if operator == "in":
            values = ",".join(values)[1:-1].split(",")
        parsed.append((field, operator, [_decode_once_more(value) for value in values]))
    return parsed


def _typed(field: str, text: str):
    if field == "record_date":
        return date.fromisoformat(text)
    if field == "src_line_nbr":
        return int(text)
    return text


def _matches(row: dict, filters: list[tuple[str, str, list[str]]]) -> bool:
    for field, operator, values in filters:
        actual = row[field]
        try:
            expected = [_typed(field, value) for value in values]
        except ValueError:
            # The real service treats an unparsable date as matching nothing.
            return False
        if operator == "in":
            if actual not in expected:
                return False
            continue
        if actual is None:
            return False
        value = expected[0]
        if not {
            "eq": actual == value,
            "lt": actual < value,
            "lte": actual <= value,
            "gt": actual > value,
            "gte": actual >= value,
        }[operator]:
            return False
    return True


class FakeFiscalData:
    """A Fiscal Data dataset with ``total`` rows that answers quoted CSV."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.requests: list[dict[str, str]] = []
        self.user_agents: list[str] = []
        self.url = ""
        self._lock = threading.Lock()

    def row(self, index: int) -> dict:
        return {
            "record_date": _quarter_end(index // len(COUNTRIES)),
            "country": COUNTRIES[index % len(COUNTRIES)],
            "currency": CURRENCIES[index % len(CURRENCIES)],
            "exchange_rate": f"{1 + index / 8:.3f}",
            "src_line_nbr": index % len(COUNTRIES) + 1,
            "note": NOTES[index % len(NOTES)],
        }

    def matching(self, filter_text: str | None) -> list[dict]:
        rows = [self.row(index) for index in range(self.total)]
        if filter_text is None:
            return rows
        filters = _parse_filter(filter_text)
        return [row for row in rows if _matches(row, filters)]

    def reply(self, path: str, query: dict[str, str], user_agent: str) -> tuple[int, str]:
        with self._lock:
            self.requests.append(query)
            self.user_agents.append(user_agent)
        if path != DATASET_PATH:
            return 404, "Not Found"
        try:
            rows = self.matching(query.get("filter"))
            size = int(query.get("page[size]", 100))
            number = int(query.get("page[number]", 1))
        except (NotFound, ValueError):
            return 404, "Not Found"
        if size < 1 or size > MAX_PAGE_SIZE or number < 1:
            return 404, "Not Found"
        for key in reversed(query.get("sort", "").split(",")):
            if key:
                reverse = key.startswith("-")
                rows.sort(key=lambda row, k=key.lstrip("-"): (row[k] is None, row[k]), reverse=reverse)
        if not rows:
            return 200, ""
        page = rows[(number - 1) * size : number * size]
        if not page:
            return 404, "Not Found"
        lines = [",".join(f'"{field}"' for field in FIELDS)]
        for row in page:
            cells = []
            for field in FIELDS:
                value = row[field]
                text = "null" if value is None else str(value)
                cells.append('"' + text.replace('"', '""') + '"')
            lines.append(",".join(cells))
        return 200, "\n".join(lines) + "\n"

    def filters(self) -> list[str | None]:
        return [request.get("filter") for request in self.requests]

    def pages(self) -> list[tuple[str, str]]:
        return [(request.get("page[size]", ""), request.get("page[number]", "")) for request in self.requests]


@pytest.fixture
def serve() -> Iterator[Callable[[FakeFiscalData], FakeFiscalData]]:
    servers: list[ThreadingHTTPServer] = []

    def start(resource: FakeFiscalData) -> FakeFiscalData:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parts = urlsplit(self.path)
                query = {key: values[0] for key, values in parse_qs(parts.query, keep_blank_values=True).items()}
                status, body = resource.reply(parts.path, query, self.headers.get("User-Agent", ""))
                payload = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/csv; charset=utf-8" if status == 200 else "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        resource.url = f"http://127.0.0.1:{server.server_port}{DATASET_PATH}"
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
    resource: FakeFiscalData,
    *,
    columns: list | None = COLUMNS,
    page_size: int | None = None,
    filters: dict | None = None,
    template: str | None = None,
) -> str:
    api: dict = {"dialect": "fiscaldata", "filters": filters if filters is not None else FILTERS}
    if columns is not None:
        api["columns"] = columns
    options: dict = {"api": api, "ref": "odd.fake.latest.rates", "example": "record_date = DATE '2024-03-31'"}
    if page_size:
        options["page_size"] = page_size
    if template is None:
        template = f"{resource.url}?format=csv&filter={{where}}&sort=record_date,src_line_nbr"
    return f"open_data_api_query('{template}', '{json.dumps(options).replace(chr(39), chr(39) * 2)}')"


def local_copy(resource: FakeFiscalData) -> duckdb.DuckDBPyConnection:
    """The fake dataset as a plain DuckDB table, to compute what a query should return."""
    local = duckdb.connect()
    local.execute(
        "CREATE TABLE local (record_date DATE, country VARCHAR, currency VARCHAR, exchange_rate VARCHAR, src_line_nbr BIGINT, note VARCHAR)"
    )
    rows = [resource.row(index) for index in range(resource.total)]
    local.executemany(
        "INSERT INTO local VALUES (?, ?, ?, ?, ?, ?)",
        [(r["record_date"], r["country"], r["currency"], r["exchange_rate"], r["src_line_nbr"], r["note"]) for r in rows],
    )
    return local


def scan(connection: duckdb.DuckDBPyConnection, resource: FakeFiscalData, sql: str, **kwargs) -> list[tuple]:
    return connection.execute(sql.format(t=reader(resource, **kwargs))).fetchall()


def expected(resource: FakeFiscalData, sql: str) -> list[tuple]:
    return local_copy(resource).execute(sql.format(t="local")).fetchall()


def test_equality_is_rendered_as_colon_eq_joined_with_commas(connection, serve) -> None:
    resource = serve(FakeFiscalData(40))
    sql = "SELECT count(*), count(DISTINCT src_line_nbr) FROM {t} WHERE country = 'Canada' AND record_date = DATE '2024-06-30'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert scan(connection, resource, sql) != [(0, 0)]
    assert resource.filters()[0] == "record_date:eq:2024-06-30,country:eq:Canada"
    request = resource.requests[0]
    assert request["sort"] == "record_date,src_line_nbr"
    assert request["format"] == "csv"
    assert resource.pages()[0] == ("10000", "1")
    assert resource.user_agents[0].startswith("open-data-duck/")


def test_text_case_and_spaces_and_apostrophes_are_sent(connection, serve) -> None:
    resource = serve(FakeFiscalData(40))
    assert scan(connection, resource, "SELECT count(*) FROM {t} WHERE country = 'canada'") == [(8,)]
    assert resource.filters()[0] == "country:eq:canada"

    sql = "SELECT DISTINCT country FROM {t} WHERE country = 'Cote D''Ivoire'"
    assert scan(connection, resource, sql) == [("Cote D'Ivoire",)]
    assert resource.filters()[-1] == "country:eq:Cote D'Ivoire"

    sql = "SELECT count(*) FROM {t} WHERE currency = 'East Caribbean Dollar'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[-1] == "currency:eq:East Caribbean Dollar"


@pytest.mark.parametrize("value", ["Antigua & Barbuda", "Cambodia (Khmer)", "a,b", "a:b", "100%", " ", "tab\there"])
def test_text_with_grammar_or_double_decoded_characters_stays_in_duckdb(connection, serve, value: str) -> None:
    resource = serve(FakeFiscalData(40))
    literal = value.replace("'", "''")
    sql = f"SELECT count(*) FROM {{t}} WHERE record_date = DATE '2024-03-31' AND country = '{literal}'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters() == ["record_date:eq:2024-03-31"]


def test_in_list_is_rendered_with_parentheses(connection, serve) -> None:
    resource = serve(FakeFiscalData(40))
    sql = "SELECT count(*), count(DISTINCT record_date) FROM {t} WHERE country IN ('Canada', 'canada') AND src_line_nbr IN (1, 4)"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert scan(connection, resource, sql) != [(0, 0)]
    assert resource.filters()[0] == "country:in:(Canada,canada),src_line_nbr:in:(1,4)"


def test_in_list_with_one_unsafe_member_stays_in_duckdb(connection, serve) -> None:
    resource = serve(FakeFiscalData(40))
    sql = "SELECT count(*) FROM {t} WHERE country IN ('Canada', 'Antigua & Barbuda')"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert "filter" not in resource.requests[0]


def test_integer_column_declared_as_text_is_sent_bare(connection, serve) -> None:
    resource = serve(FakeFiscalData(20))
    filters = dict(FILTERS, src_line_nbr={"type": "text"})
    sql = "SELECT count(*) FROM {t} WHERE src_line_nbr = 3"
    assert scan(connection, resource, sql, filters=filters) == expected(resource, sql)
    assert resource.filters()[0] == "src_line_nbr:eq:3"


def test_integer_ranges_use_gte_gt_lte_lt(connection, serve) -> None:
    resource = serve(FakeFiscalData(40))
    sql = "SELECT count(*) FROM {t} WHERE src_line_nbr >= 2 AND 4 > src_line_nbr"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[0] == "src_line_nbr:gte:2,src_line_nbr:lt:4"

    sql = "SELECT count(*) FROM {t} WHERE src_line_nbr BETWEEN 2 AND 3"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[-1] == "src_line_nbr:gte:2,src_line_nbr:lte:3"


def test_date_range_is_sent_as_iso_dates(connection, serve) -> None:
    resource = serve(FakeFiscalData(60))
    sql = "SELECT count(*) FROM {t} WHERE record_date >= DATE '2024-06-30' AND record_date < DATE '2025-01-01'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert scan(connection, resource, sql) != [(0,)]
    assert resource.filters()[0] == "record_date:gte:2024-06-30,record_date:lt:2025-01-01"

    sql = "SELECT count(*) FROM {t} WHERE record_date IN (DATE '2024-03-31', DATE '2024-09-30')"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters()[-1] == "record_date:in:(2024-03-31,2024-09-30)"


def test_text_ranges_stay_in_duckdb(connection, serve) -> None:
    resource = serve(FakeFiscalData(20))
    sql = "SELECT count(*) FROM {t} WHERE country > 'B' AND record_date = DATE '2024-03-31'"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters() == ["record_date:eq:2024-03-31"]


def test_null_tests_stay_in_duckdb(connection, serve) -> None:
    """The grammar has no NULL test, and the CSV spells NULL as the text `null`."""
    resource = serve(FakeFiscalData(20))
    sql = "SELECT count(*) FROM {t} WHERE record_date = DATE '2024-03-31' AND note IS NULL"
    assert scan(connection, resource, sql) == [(0,)]
    assert resource.filters() == ["record_date:eq:2024-03-31"]
    sql = "SELECT count(*) FROM {t} WHERE record_date = DATE '2024-03-31' AND note = 'null'"
    assert scan(connection, resource, sql) == [(2,)]
    assert resource.filters()[-1] == "record_date:eq:2024-03-31"


@pytest.mark.parametrize(
    "extra",
    [
        "AND (country = 'Canada' OR country = 'canada')",
        "AND country LIKE 'Can%'",
        "AND country <> 'Canada'",
        "AND lower(country) = 'canada'",
        "AND src_line_nbr <> 1",
    ],
)
def test_unsafe_filters_stay_in_duckdb(connection, serve, extra: str) -> None:
    resource = serve(FakeFiscalData(40))
    sql = f"SELECT count(*) FROM {{t}} WHERE record_date = DATE '2024-03-31' {extra}"
    assert scan(connection, resource, sql) == expected(resource, sql)
    assert resource.filters() == ["record_date:eq:2024-03-31"]


def test_required_filter_missing_fails_before_any_request(connection, serve) -> None:
    resource = serve(FakeFiscalData(10))
    filters = dict(FILTERS, record_date={"type": "date", "required": True})
    with pytest.raises(duckdb.InvalidInputException, match=r"odd\.fake\.latest\.rates needs a record_date filter, e\.g\. WHERE record_date = DATE '2024-03-31'"):
        scan(connection, resource, "SELECT * FROM {t} WHERE country = 'Canada'", filters=filters)
    assert resource.requests == []


def test_optional_only_table_drops_the_filter_parameter(connection, serve) -> None:
    resource = serve(FakeFiscalData(30))
    assert scan(connection, resource, "SELECT count(*) FROM {t}") == [(30,)]
    assert "filter" not in resource.requests[0]
    assert resource.requests[0]["sort"] == "record_date,src_line_nbr"
    assert resource.requests[0]["format"] == "csv"


def test_filter_inside_a_larger_parameter_becomes_a_record_date_tautology(connection, serve) -> None:
    resource = serve(FakeFiscalData(30))
    template = f"{resource.url}?format=csv&filter=src_line_nbr%3Agte%3A2%2C{{where}}&sort=record_date,src_line_nbr"
    assert scan(connection, resource, "SELECT count(*) FROM {t}", template=template) == [(24,)]
    assert resource.filters()[0] == "src_line_nbr:gte:2,record_date:gte:0001-01-01"
    assert scan(connection, resource, "SELECT count(*) FROM {t} WHERE country = 'Canada'", template=template) == [(0,)]
    assert resource.filters()[-1] == "src_line_nbr:gte:2,country:eq:Canada"


def test_optional_filter_default_is_sent_when_omitted(connection, serve) -> None:
    resource = serve(FakeFiscalData(30))
    filters = {"record_date": {"type": "date", "default": "2024-06-30"}}
    assert scan(connection, resource, "SELECT count(*) FROM {t}", filters=filters) == [(5,)]
    assert resource.filters() == ["record_date:eq:2024-06-30"]


def test_paging_with_page_number_reads_every_row_once(connection, serve) -> None:
    resource = serve(FakeFiscalData(250))
    sql = "SELECT count(*), count(DISTINCT (record_date, src_line_nbr)) FROM {t}"
    assert scan(connection, resource, sql, page_size=100) == [(250, 250)]
    assert resource.pages() == [("100", "1"), ("100", "2"), ("100", "3")]
    assert {request["sort"] for request in resource.requests} == {"record_date,src_line_nbr"}


def test_exact_page_multiple_ends_on_the_404_page(connection, serve) -> None:
    """Fiscal Data answers 404 Not Found for a page past the end; the reader treats it as the end."""
    resource = serve(FakeFiscalData(200))
    assert scan(connection, resource, "SELECT count(*) FROM {t}", page_size=50) == [(200,)]
    assert resource.pages() == [("50", "1"), ("50", "2"), ("50", "3"), ("50", "4"), ("50", "5")]


def test_first_page_404_is_an_error(connection, serve) -> None:
    resource = serve(FakeFiscalData(10))
    template = f"{resource.url}_missing?format=csv&filter={{where}}&sort=record_date"
    with pytest.raises(duckdb.IOException, match="API request failed"):
        scan(connection, resource, "SELECT count(*) FROM {t}", template=template)


def test_empty_result_is_an_empty_body(connection, serve) -> None:
    resource = serve(FakeFiscalData(10))
    assert scan(connection, resource, "SELECT count(*) FROM {t} WHERE country = 'Atlantis'") == [(0,)]
    assert resource.filters() == ["country:eq:Atlantis"]


def test_template_must_carry_sort(connection, serve) -> None:
    resource = serve(FakeFiscalData(10))
    template = f"{resource.url}?format=csv&filter={{where}}"
    with pytest.raises(duckdb.InvalidInputException, match="must set sort"):
        scan(connection, resource, "SELECT * FROM {t}", template=template)
    assert resource.requests == []


@pytest.mark.parametrize("parameter", ["page%5Bsize%5D=5", "page%5Bnumber%5D=2", "page[size]=5"])
def test_template_must_not_page_itself(connection, serve, parameter: str) -> None:
    resource = serve(FakeFiscalData(10))
    template = f"{resource.url}?format=csv&filter={{where}}&sort=record_date&{parameter}"
    with pytest.raises(duckdb.InvalidInputException, match="must not set"):
        scan(connection, resource, "SELECT * FROM {t}", template=template)
    assert resource.requests == []


def test_types_nulls_and_projection(connection, serve) -> None:
    resource = serve(FakeFiscalData(8))
    described = scan(connection, resource, "SELECT column_name, column_type FROM (DESCRIBE FROM {t})")
    assert described == [tuple(column) for column in COLUMNS]
    rows = scan(connection, resource, "SELECT record_date, country, exchange_rate, note FROM {t} ORDER BY record_date, src_line_nbr LIMIT 2")
    # The service writes NULL as the quoted text `null`; the reader keeps it as text, as read_csv does.
    assert rows == [(date(2024, 3, 31), "Canada", "1.000", "amended"), (date(2024, 3, 31), "Cote D'Ivoire", "1.125", "null")]


def test_schema_is_sniffed_without_api_columns(connection, serve) -> None:
    resource = serve(FakeFiscalData(20))
    described = scan(connection, resource, "SELECT column_name, column_type FROM (DESCRIBE FROM {t})", columns=None, filters={"src_line_nbr": {"type": "integer"}})
    assert described == [
        ("record_date", "TIMESTAMP"),
        ("country", "VARCHAR"),
        ("currency", "VARCHAR"),
        ("exchange_rate", "DOUBLE"),
        ("src_line_nbr", "BIGINT"),
        ("note", "VARCHAR"),
    ]
    assert resource.pages()[0] == ("200", "1")
    assert "filter" not in resource.requests[0]


def test_over_long_in_list_stays_in_duckdb(connection, serve) -> None:
    resource = serve(FakeFiscalData(50))
    countries = ", ".join(f"'c{index}'" for index in range(500))
    scan(connection, resource, f"SELECT count(*) FROM {{t}} WHERE record_date = DATE '2024-03-31' AND country IN ({countries}, 'Canada')")
    assert resource.filters()[0] == "record_date:eq:2024-03-31"
