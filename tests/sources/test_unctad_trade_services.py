from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "unctad.trade_services"
NAMESPACE = "odd.unctad.latest"
BASE_URL = "https://unctadstat-api.unctad.org/datamart-api/"
TOTAL_URL = f"{BASE_URL}US.TradeServCatTotal/cur/"
PARTNER_URL = f"{BASE_URL}US.TradeServCatByPartner/cur/"
FACTS_SELECT = (
    "%24format=csv&%24select=Year%2CEconomy%2FCode%2CPartner%2FCode%2CFlow%2FCode%2CCategory%2FCode"
    "%2CM0100%2FValue%2CM0100%2FFootnote%2FCode%2CM0100%2FMissingValue%2FCode"
)
MEASURES_SELECT = "%2CM5011%2FValue%2CM5022%2FValue%2CM4024%2FValue%2CM5025%2FValue"
FACT_COLUMNS = {
    "Year": "INTEGER",
    "Economy_Code": "VARCHAR",
    "Partner_Code": "VARCHAR",
    "Flow_Code": "VARCHAR",
    "Category_Code": "VARCHAR",
    "M0100_Value": "BIGINT",
    "M0100_Footnote_Code": "INTEGER",
    "M0100_MissingValue_Code": "VARCHAR",
}
CATEGORY_FACT_COLUMNS = {
    **FACT_COLUMNS,
    "M5011_Value": "DOUBLE",
    "M5022_Value": "DOUBLE",
    "M4024_Value": "DOUBLE",
    "M5025_Value": "DOUBLE",
}
CATEGORY_COLUMNS = {
    "Code": "VARCHAR",
    "Label": "VARCHAR",
    "Level": "INTEGER",
    "Hidden": "BOOLEAN",
    "Expand": "BOOLEAN",
    "Note": "VARCHAR",
    "SortOrder": "INTEGER",
}
TABLES = {
    "services_by_category": CATEGORY_FACT_COLUMNS,
    "bilateral_services_total": FACT_COLUMNS,
    "service_categories": CATEGORY_COLUMNS,
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _registry() -> dict:
    return load_registry(REGISTRY_PATH)


def _source() -> dict:
    return next(source for source in _registry()["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows(release: str = "2025") -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _year_list(last_year: int) -> str:
    return "%2C".join(str(year) for year in range(last_year - 9, last_year + 1))


def test_unctad_trade_services_is_a_keyless_cc_by_igo_odata_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("UN Trade and Development (UNCTAD), Statistics Service")
    assert "US.TradeServCatTotal" in source["authority"]
    assert "US.TradeServCatByPartner" in source["authority"]
    assert "EBOPS 2010" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/"
    assert "CC BY 3.0 IGO" in source["attribution"]
    assert "UNCTADstat Data Centre" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{TOTAL_URL}Years?%24format=csv"
    assert source["release"]["pinned"] == {"duckdb_setting": "unctad_trade_services_year", "example": "2025"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_unctad_trade_services_shares_the_unctad_namespace_without_ref_collisions() -> None:
    # unctad.trade_matrix already owns odd.unctad.latest.{bilateral_total,
    # reporter_sitc_sections, economies, products}; the services tables must
    # not reuse those names or the discovered facades would shadow each other.
    refs: dict[str, str] = {}
    for source in _registry()["sources"]:
        if source.get("discovery", {}).get("namespace") != NAMESPACE:
            continue
        for table in source["tables"]:
            assert table["ref"] not in refs, f"{table['ref']} declared by both {refs[table['ref']]} and {source['id']}"
            refs[table["ref"]] = source["id"]
    assert refs[f"{NAMESPACE}.services_by_category"] == SOURCE_ID
    assert refs[f"{NAMESPACE}.bilateral_services_total"] == SOURCE_ID
    assert refs[f"{NAMESPACE}.service_categories"] == SOURCE_ID
    assert refs[f"{NAMESPACE}.economies"] == "unctad.trade_matrix"


def test_unctad_trade_services_release_resolves_the_newest_year_from_the_years_dimension() -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", resolve_sql.lower())) & BLOCKED_TOKENS
    assert f"read_csv('{TOTAL_URL}Years?%24format=csv'" in resolve_sql
    assert "max(Code)" in resolve_sql
    assert "AS release" in resolve_sql

    # Same statement over an inline stand-in for the Years CSV: the newest year wins.
    local_sql = re.sub(
        r"read_csv\('[^']*'[^)]*\)",
        "(VALUES (2024, 2024, false, NULL, 20), (2025, 2025, false, NULL, 21), (2005, 2005, false, NULL, 1))"
        " AS years(Code, Label, Hidden, Note, SortOrder)",
        resolve_sql,
    )
    assert duckdb.connect().execute(local_sql).fetchall() == [("2025",)]


def test_unctad_trade_services_discovery_is_safe_source_controlled_read_csv_rows() -> None:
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

    # The category table is the one unfiltered Facts read (812k rows fit the
    # 5,000,000-cell cap) and carries the four analytical measures.
    assert rows["services_by_category"][2] == f"{TOTAL_URL}Facts?{FACTS_SELECT}{MEASURES_SELECT}"
    assert rows["service_categories"][2] == f"{TOTAL_URL}Categories?%24format=csv"


def test_unctad_trade_services_bilateral_window_is_total_services_for_the_resolved_release() -> None:
    for release in ("2025", "2026"):
        path = _discovery_rows(release)["bilateral_services_total"][2]
        assert path == (
            f"{PARTNER_URL}Facts?%24filter=Year%20in%20({_year_list(int(release))})"
            f"%20and%20Category%2FCode%20eq%20%27S%27&{FACTS_SELECT}"
        )
    assert _year_list(2025) == "2016%2C2017%2C2018%2C2019%2C2020%2C2021%2C2022%2C2023%2C2024%2C2025"


def test_unctad_trade_services_tables_have_matching_validation_pairs() -> None:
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
        if table_id == "bilateral_services_total":
            # The ten-year window is pinned so the direct URL and the facade agree.
            assert validation["source_release"] == "2025"
            assert "SET VARIABLE unctad_trade_services_year = '2025';" in validation["odd_sql"]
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


def test_unctad_trade_services_warnings_cover_aggregates_hierarchy_nulls_and_the_window() -> None:
    tables = _tables()
    for table_id in ("services_by_category", "bilateral_services_total"):
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "double count" in warnings
        assert "IsTarget" in warnings
        assert "leading zeros" in warnings
        assert "current US dollars" in warnings
        assert "no server-side pushdown" in warnings
        assert "float" in warnings
        assert "Overlap:" in warnings
        assert "eurostat.its" in warnings
    category = "\n".join(tables["services_by_category"]["warnings"])
    assert "never sum across Category_Code" in category
    assert "M0100_Footnote_Code = 0" in category
    assert "not zero" in category  # 43% of cells carry no value
    bilateral = "\n".join(tables["bilateral_services_total"]["warnings"])
    assert "asymmetric" in bilateral
    assert "Mirror asymmetry" in bilateral
    assert "5,000,000 cells" in bilateral
    assert "unctad_trade_services_year" in bilateral
    assert "Category/Code eq 'S'" in bilateral
    assert "not exposed as a facade" in bilateral
    lookup = "\n".join(tables["service_categories"]["warnings"])
    assert "Live dimension" in lookup
    assert "renamed to avoid a reserved word" in tables["service_categories"]["columns_hint"]["SortOrder"]
