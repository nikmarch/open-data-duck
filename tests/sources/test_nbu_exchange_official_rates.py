from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "nbu.exchange.official-rates"
NAMESPACE = "odd.nbu.latest"
TABLE_ID = "official_rates"
API_BASE = "https://bank.gov.ua/NBU_Exchange/exchange_site"
FACADE_URL = f"{API_BASE}?start=20250101&end=20271231&json"
VALIDATION_URL = f"{API_BASE}?start=20250101&end=20250131&json"
COLUMNS = [
    "exchange_date", "calc_date", "r030", "cc", "name_uk", "name_en", "rate", "units", "rate_per_unit", "rate_group",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Three API rows as served: CRLF padding, Ukrainian names, a blank pre-2020
# calcdate, a 10-unit quote and a banking metal.
API_FIXTURE = (
    "[\r\n"
    '{ \r\n"exchangedate":"31.01.2025","r030":840,"cc":"USD","txt":"Долар США","enname":"US Dollar",'
    '"rate":41.8242,"units":1,"rate_per_unit":41.8242,"group":"1","calcdate":"30.01.2025","special":null\r\n }\r\n'
    ',{ \r\n"exchangedate":"31.01.2025","r030":392,"cc":"JPY","txt":"Єна","enname":"Yen",'
    '"rate":2.7131,"units":10,"rate_per_unit":0.27131,"group":"1","calcdate":"30.01.2025","special":null\r\n }\r\n'
    ',{ \r\n"exchangedate":"31.01.2025","r030":959,"cc":"XAU","txt":"Золото","enname":"Gold",'
    '"rate":116269.18,"units":1,"rate_per_unit":116269.18,"group":"3","calcdate":"30.01.2025","special":null\r\n }\r\n'
    ',{ \r\n"exchangedate":"31.12.2018","r030":840,"cc":"USD","txt":"Долар США","enname":null,'
    '"rate":2768.8264,"units":100,"rate_per_unit":27.688264,"group":"1","calcdate":" ","special":null\r\n }\r\n'
    "]\r\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_nbu_official_rates_is_a_keyless_cc_by_json_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("National Bank of Ukraine (NBU)")
    assert "data.gov.ua" in source["authority"]
    assert "c0e4da17-2e98-4cfd-90c0-03f32a17189b" in source["authority"]
    assert source["license_url"] == "https://data.gov.ua/dataset/c0e4da17-2e98-4cfd-90c0-03f32a17189b"
    assert source["attribution"].startswith("Source: National Bank of Ukraine")
    assert "CC BY" in source["attribution"]
    assert "data.gov.ua" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == FACADE_URL
    assert source["release"]["latest"]["source_release"] == "2025-01"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_nbu_official_rates_does_not_collide_with_other_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    others = [source for source in registry["sources"] if source["id"] != SOURCE_ID]

    assert all(source["discovery"]["namespace"] != NAMESPACE for source in others if "discovery" in source)
    assert all(not source["id"].startswith("nbu.") for source in others)


def test_nbu_official_rates_table_is_table_first() -> None:
    table = _table()

    assert table["ref"] == f"{NAMESPACE}.{TABLE_ID}"
    assert list(table["columns_hint"]) == COLUMNS
    assert table["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_basis"] == "full"
    assert table["ask_for"]
    assert "2025-01-01 to 2027-12-31" in table["description"]
    warnings = "\n".join(table["warnings"])
    assert "Smoke sample on 2026-12-22" in warnings
    assert "Overlap:" in warnings


def test_nbu_official_rates_validation_pair_matches() -> None:
    table = _table()
    [validation] = table["validations"]

    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2025-01"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["exchange_date DESC", "cc"]
    assert validation["limit"] == 6
    assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;")
    # The direct side reads one closed month, not the facade's multi-year window.
    assert f"read_json('{VALIDATION_URL}')" in validation["direct_sql"]
    assert FACADE_URL not in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "SELECT exchange_date, calc_date, cc, name_en, rate, units, rate_per_unit" in sql
        assert "WHERE cc IN ('USD', 'EUR') AND exchange_date BETWEEN DATE '2025-01-29' AND DATE '2025-01-31'" in sql
        assert "ORDER BY exchange_date DESC, cc" in sql
        assert "LIMIT 6" in sql


def test_nbu_official_rates_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    [(name, reader, path)] = _discovery_rows()
    assert (name, reader) == (TABLE_ID, "sql")
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert f"read_json('{FACADE_URL}')" in path
    assert "strptime(exchangedate, '%d.%m.%Y')::DATE AS exchange_date" in path
    assert "try_strptime(calcdate, '%d.%m.%Y')::DATE AS calc_date" in path
    assert '"group" AS rate_group' in path
    assert "special" not in path
    for column in COLUMNS:
        assert re.search(rf"\b{column}\b", path), column


def test_nbu_official_rates_facade_parses_dates_and_renames_fields(tmp_path: Path) -> None:
    fixture = tmp_path / "exchange_site.json"
    fixture.write_bytes(API_FIXTURE.encode("utf-8"))
    [(_, _, path)] = _discovery_rows()
    table = _table()

    result = duckdb.connect().execute(
        f"SELECT * FROM ({path.replace(FACADE_URL, str(fixture))}) ORDER BY exchange_date, cc"
    )

    columns = [d[0] for d in result.description]
    assert columns == COLUMNS
    assert set(table["columns_hint"]) == set(columns)
    assert [str(d[1]) for d in result.description] == [
        "DATE", "DATE", "BIGINT", "VARCHAR", "VARCHAR", "VARCHAR", "DOUBLE", "BIGINT", "DOUBLE", "VARCHAR",
    ]
    rows = result.fetchall()
    assert [row[0].isoformat() for row in rows] == ["2018-12-31", "2025-01-31", "2025-01-31", "2025-01-31"]
    legacy_usd, jpy, usd, gold = rows
    # Blank pre-2020 calcdate becomes NULL instead of failing the whole read.
    assert (legacy_usd[1], legacy_usd[3], legacy_usd[5], legacy_usd[6], legacy_usd[7]) == (None, "USD", None, 2768.8264, 100)
    assert jpy[1].isoformat() == "2025-01-30"
    assert (jpy[3], jpy[4], jpy[5], jpy[6], jpy[7], jpy[8], jpy[9]) == ("JPY", "Єна", "Yen", 2.7131, 10, 0.27131, "1")
    assert (usd[2], usd[3], usd[5], usd[6], usd[7], usd[8]) == (840, "USD", "US Dollar", 41.8242, 1, 41.8242)
    assert (gold[3], gold[5], gold[6], gold[9]) == ("XAU", "Gold", 116269.18, "3")


def test_nbu_official_rates_warnings_cover_fx_pitfalls() -> None:
    table = _table()
    hints = table["columns_hint"]
    warnings = "\n".join(table["warnings"])

    assert "UAH per `units`" in hints["rate"]
    assert "10000 for IRR" in hints["units"]
    assert "rate / units" in hints["rate_per_unit"]
    assert "'3' the four banking metals" in hints["rate_group"]
    assert "business day before exchange_date" in hints["calc_date"]
    assert "rate_per_unit (rate / units)" in warnings
    assert "start=20250101&end=20271231" in warnings
    assert "longer than three years" in warnings
    assert "valcode=usd" in warnings
    assert "strptime(exchangedate, '%d.%m.%Y')" in warnings
    assert "units is 100 for USD" in warnings
    assert "karbovanets" in warnings
    assert "weekends and holidays" in warnings
    assert "2025-04-01" in warnings and "RUB" in warnings and "BGN ends 2026-01-01" in warnings
    assert "troy ounce" in warnings
    assert "ecb.exr.exchange-rates" in warnings
    assert "customs_ua.bi_trade" in warnings
    assert "Cloudflare" in warnings
