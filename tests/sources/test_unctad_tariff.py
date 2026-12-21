from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "unctad.tariff"
NAMESPACE = "odd.unctad.latest"
BASE_URL = "https://unctadstat-api.unctad.org/datamart-api/US.Tariff/cur/"
FACTS_SELECT = (
    "%24format=csv&%24select=Year%2CMarket%2FCode%2COrigin%2FCode%2CProductCategory%2FCode%2CDutyType%2FCode"
    "%2CM4030%2FValue%2CM4030%2FFootnote%2FCode%2CM4030%2FMissingValue%2FCode"
    "%2CM4031%2FValue%2CM4031%2FFootnote%2FCode%2CM4031%2FMissingValue%2FCode"
)
FACT_COLUMNS = {
    "Year": "INTEGER",
    "Market_Code": "VARCHAR",
    "Origin_Code": "VARCHAR",
    "ProductCategory_Code": "VARCHAR",
    "DutyType_Code": "VARCHAR",
    "M4030_Value": "DOUBLE",
    "M4030_Footnote_Code": "INTEGER",
    "M4030_MissingValue_Code": "VARCHAR",
    "M4031_Value": "DOUBLE",
    "M4031_Footnote_Code": "INTEGER",
    "M4031_MissingValue_Code": "VARCHAR",
}
MARKET_COLUMNS = {
    "Code": "VARCHAR",
    "Label": "VARCHAR",
    "IsTarget": "BOOLEAN",
    "ValidFrom": "INTEGER",
    "ValidTo": "INTEGER",
    "Hidden": "BOOLEAN",
    "Note": "VARCHAR",
    "SortOrder": "INTEGER",
}
LOOKUP_COLUMNS = {
    "Code": "VARCHAR",
    "Label": "VARCHAR",
    "Hidden": "BOOLEAN",
    "Note": "VARCHAR",
    "SortOrder": "INTEGER",
}
TABLES = {
    "tariff_rates": FACT_COLUMNS,
    "tariff_markets": MARKET_COLUMNS,
    "tariff_product_categories": LOOKUP_COLUMNS,
    "tariff_duty_types": LOOKUP_COLUMNS,
}
ENDPOINTS = {
    "tariff_rates": f"Facts?{FACTS_SELECT}",
    "tariff_markets": "Markets?%24format=csv",
    "tariff_product_categories": "ProductCategories?%24format=csv",
    "tariff_duty_types": "DutyTypes?%24format=csv",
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


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_unctad_tariff_is_a_keyless_cc_by_igo_odata_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("UN Trade and Development (UNCTAD), Statistics Service")
    assert "US.Tariff" in source["authority"]
    assert "TRAINS" in source["authority"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/"
    assert "CC BY 3.0 IGO" in source["attribution"]
    assert "UNCTADstat Data Centre" in source["attribution"]
    assert "US.Tariff" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{BASE_URL}Years?%24format=csv"
    assert source["release"]["pinned"] == {"duckdb_setting": "unctad_tariff_year", "example": "2024"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_unctad_tariff_shares_the_unctad_namespace_without_ref_collisions() -> None:
    # unctad.trade_matrix and unctad.trade_services already own tables in
    # odd.unctad.latest; the tariff tables carry a tariff_ prefix so the
    # discovered facades never shadow each other.
    refs: dict[str, str] = {}
    for source in _registry()["sources"]:
        if source.get("discovery", {}).get("namespace") != NAMESPACE:
            continue
        for table in source["tables"]:
            assert table["ref"] not in refs, f"{table['ref']} declared by both {refs[table['ref']]} and {source['id']}"
            refs[table["ref"]] = source["id"]
    for table_id in TABLES:
        assert table_id.startswith("tariff_")
        assert refs[f"{NAMESPACE}.{table_id}"] == SOURCE_ID
    assert refs[f"{NAMESPACE}.economies"] == "unctad.trade_matrix"


def test_unctad_tariff_release_resolves_the_newest_year_from_the_years_dimension() -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", resolve_sql.lower())) & BLOCKED_TOKENS
    assert f"read_csv('{BASE_URL}Years?%24format=csv'" in resolve_sql
    assert "max(Code)" in resolve_sql
    assert "AS release" in resolve_sql

    # Same statement over an inline stand-in for the Years CSV: the newest year wins.
    local_sql = re.sub(
        r"read_csv\('[^']*'[^)]*\)",
        "(VALUES (2023, 2023, false, NULL, 5), (2024, 2024, false, NULL, 6), (2019, 2019, false, NULL, 1))"
        " AS years(Code, Label, Hidden, Note, SortOrder)",
        resolve_sql,
    )
    assert duckdb.connect().execute(local_sql).fetchall() == [("2024",)]


def test_unctad_tariff_discovery_is_safe_source_controlled_read_csv_rows() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char
    # and ignores string literals, so the URLs and JSON must stay keyword-free.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    # The whole 46k-row Facts table is read, so no {release} window is needed.
    assert "{release}" not in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for name, columns in TABLES.items():
        table_name, reader, path, layer, reader_options = rows[name]
        assert table_name == name
        assert reader == "read_csv"
        assert layer is None
        assert path == f"{BASE_URL}{ENDPOINTS[name]}"
        assert not any(ch in path for ch in "*[]")  # never a glob
        assert "$" not in path and " " not in path  # $ and spaces stay percent-encoded
        assert json.loads(reader_options) == {"header": True, "columns": columns}


def test_unctad_tariff_facts_select_flattens_every_dimension_and_both_measures() -> None:
    # Each selected OData field becomes exactly one flattened CSV column, in order.
    select = FACTS_SELECT.split("%24select=")[1]
    fields = [field.replace("%2F", "_") for field in select.split("%2C")]
    assert fields == list(FACT_COLUMNS)
    assert {field.split("_")[0] for field in fields if re.match(r"M\d{4}_", field)} == {"M4030", "M4031"}


def test_unctad_tariff_tables_have_matching_validation_pairs() -> None:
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

    rates = _tables()["tariff_rates"]["validations"][0]["odd_sql"]
    assert "Origin_Code = '0000' AND ProductCategory_Code = '13'" in rates
    assert "ORDER BY Market_Code, DutyType_Code" in rates


def test_unctad_tariff_warnings_cover_codes_percent_overlap_weights_and_the_eu() -> None:
    tables = _tables()
    rates = "\n".join(tables["tariff_rates"]["warnings"])
    assert "leading zeros" in rates
    assert "percentages" in rates and "not fractions" in rates
    assert "never sum or average across ProductCategory_Code" in rates
    assert "no agriculture" in rates
    assert "trade-weighted average (M4031_Value) exceeds the simple average" in rates
    assert "applied simple average above MFN" in rates
    assert "'3412'" in rates and "27 members" in rates
    assert "pre-2019" in rates
    assert "float" in rates
    assert "no server-side pushdown" in rates
    assert "Overlap:" in rates
    assert "unctad.trade_matrix" in rates
    assert "only ODD source with tariff or duty rates" in rates

    markets = "\n".join(tables["tariff_markets"]["warnings"])
    assert "IsTarget" in markets
    assert "Member of the European Union" in markets
    assert "Live dimension" in markets
    categories = "\n".join(tables["tariff_product_categories"]["warnings"])
    assert "overlap" in categories
    assert "never sum or average" in categories
    duty = "\n".join(tables["tariff_duty_types"]["warnings"])
    assert "MFN (1301)" in duty
    assert "effectively applied (1302)" in duty
    for table_id in ("tariff_markets", "tariff_product_categories", "tariff_duty_types"):
        assert "renamed to avoid a reserved word" in tables[table_id]["columns_hint"]["SortOrder"]
