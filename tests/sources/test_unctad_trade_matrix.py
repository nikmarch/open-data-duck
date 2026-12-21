from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "unctad.trade_matrix"
NAMESPACE = "odd.unctad.latest"
BASE_URL = "https://unctadstat-api.unctad.org/datamart-api/US.TradeMatrix/cur/"
FACTS_SELECT = (
    "%24format=csv&%24select=Year%2CProduct%2FCode%2CEconomy%2FCode%2CFlow%2FCode%2CPartner%2FCode"
    "%2CM0100%2FValue%2CM0100%2FFootnote%2FCode%2CM0100%2FMissingValue%2FCode"
)
FACT_COLUMNS = {
    "Year": "INTEGER",
    "Product_Code": "VARCHAR",
    "Economy_Code": "VARCHAR",
    "Flow_Code": "VARCHAR",
    "Partner_Code": "VARCHAR",
    "M0100_Value": "BIGINT",
    "M0100_Footnote_Code": "INTEGER",
    "M0100_MissingValue_Code": "VARCHAR",
}
ECONOMY_COLUMNS = {
    "Code": "VARCHAR",
    "Label": "VARCHAR",
    "IsTarget": "BOOLEAN",
    "ValidFrom": "INTEGER",
    "ValidTo": "INTEGER",
    "Level": "INTEGER",
    "Hidden": "BOOLEAN",
    "Expand": "BOOLEAN",
    "Note": "VARCHAR",
    "SortOrder": "INTEGER",
}
PRODUCT_COLUMNS = {
    "Code": "VARCHAR",
    "Label": "VARCHAR",
    "Level": "INTEGER",
    "Hidden": "BOOLEAN",
    "Expand": "BOOLEAN",
    "Note": "VARCHAR",
    "SortOrder": "INTEGER",
}
TABLES = {
    "bilateral_total": FACT_COLUMNS,
    "reporter_sitc_sections": FACT_COLUMNS,
    "economies": ECONOMY_COLUMNS,
    "products": PRODUCT_COLUMNS,
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows(release: str = "2025") -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _year_list(last_year: int) -> str:
    return "%2C".join(str(year) for year in range(last_year - 9, last_year + 1))


def test_unctad_trade_matrix_is_a_keyless_cc_by_igo_odata_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("UN Trade and Development (UNCTAD), Statistics Service")
    assert "US.TradeMatrix" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/"
    assert "CC BY 3.0 IGO" in source["attribution"]
    assert "UNCTADstat Data Centre" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{BASE_URL}Years?%24format=csv"
    assert source["release"]["pinned"] == {"duckdb_setting": "unctad_trade_matrix_year", "example": "2025"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_unctad_release_resolves_the_newest_year_from_the_years_dimension() -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", resolve_sql.lower())) & BLOCKED_TOKENS
    assert f"read_csv('{BASE_URL}Years?%24format=csv'" in resolve_sql
    assert "max(Code)" in resolve_sql
    assert "AS release" in resolve_sql

    # Same statement over an inline stand-in for the Years CSV: the newest year wins.
    local_sql = re.sub(
        r"read_csv\('[^']*'[^)]*\)",
        "(VALUES (2024, 2024, false, NULL, 30), (2025, 2025, false, NULL, 31), (1995, 1995, false, NULL, 1))"
        " AS years(Code, Label, Hidden, Note, SortOrder)",
        resolve_sql,
    )
    assert duckdb.connect().execute(local_sql).fetchall() == [("2025",)]


def test_unctad_discovery_is_safe_source_controlled_read_csv_rows() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char
    # and ignores string literals, so the URLs and JSON must stay keyword-free.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    assert discover_sql.count("{release}") == 2  # range({release} - 9, {release} + 1)

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for name, columns in TABLES.items():
        table_name, reader, path, layer, reader_options = rows[name]
        assert table_name == name
        assert reader == "read_csv"
        assert layer is None
        assert path.startswith(BASE_URL)
        assert not any(ch in path for ch in "*[]")  # never a glob
        assert "$" not in path and " " not in path  # $ and spaces stay percent-encoded
        assert json.loads(reader_options) == {"header": True, "columns": columns}

    assert rows["economies"][2] == f"{BASE_URL}Economies?%24format=csv"
    assert rows["products"][2] == f"{BASE_URL}Products?%24format=csv"
    sitc_path = rows["reporter_sitc_sections"][2]
    assert sitc_path.startswith(f"{BASE_URL}Facts?%24filter=Partner%2FCode%20eq%20%270000%27%20and%20Product%2FCode%20in%20(")
    assert sitc_path.endswith(f")&{FACTS_SELECT}")
    assert sitc_path.count("%27") == 24  # '0000' partner + TOTAL + sections 0-9, each quoted


def test_unctad_bilateral_year_window_follows_the_resolved_release() -> None:
    for release in ("2025", "2026"):
        path = _discovery_rows(release)["bilateral_total"][2]
        assert path == (
            f"{BASE_URL}Facts?%24filter=Year%20in%20({_year_list(int(release))})"
            f"%20and%20Product%2FCode%20eq%20%27TOTAL%27&{FACTS_SELECT}"
        )
    assert _year_list(2025) == "2016%2C2017%2C2018%2C2019%2C2020%2C2021%2C2022%2C2023%2C2024%2C2025"


def test_unctad_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == list(TABLES[table_id])
        assert table["rows_basis"] == "full"

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        if table_id == "bilateral_total":
            # The ten-year window is pinned so the direct URL and the facade agree.
            assert validation["source_release"] == "2025"
            assert "SET VARIABLE unctad_trade_matrix_year = '2025';" in validation["odd_sql"]
        else:
            assert validation["source_release_floats"] is True
            assert "SET VARIABLE" not in validation["odd_sql"]

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "read_csv" not in odd_sql
        assert "httpfs" not in odd_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "INSTALL httpfs; LOAD httpfs;" in direct_sql
        assert f"'{rows[table_id][2]}'" in direct_sql  # direct URL is the discovered path
        columns = ", ".join(f"'{name}': '{kind}'" for name, kind in TABLES[table_id].items())
        assert f"columns = {{{columns}}}" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            return sql[start : sql.index("\n", start + 1)] + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)
        assert f"LIMIT {validation['limit']};" in odd_sql


def test_unctad_warnings_cover_aggregates_estimates_and_the_request_cap() -> None:
    tables = _tables()
    for table_id in ("bilateral_total", "reporter_sitc_sections"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "double count" in warnings
        assert "IsTarget" in warnings
        assert "estimates" in warnings
        assert "M0100_Footnote_Code = 0" in warnings
        assert "leading zeros" in warnings
        assert "current US dollars" in warnings
        assert "no server-side pushdown" in warnings
        assert "Overlap:" in warnings
    bilateral = "\n".join(tables["bilateral_total"]["warnings"])
    assert "5,000,000 cells" in bilateral
    assert "unctad_trade_matrix_year" in bilateral
    assert "Mirror asymmetry" in bilateral
    sitc = "\n".join(tables["reporter_sitc_sections"]["warnings"])
    assert "do not sum exactly to TOTAL" in sitc
    assert "Product/Level eq 3" in sitc
    for table_id in ("economies", "products"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "Live dimension" in warnings
    assert "renamed to avoid a reserved word" in tables["economies"]["columns_hint"]["SortOrder"]
