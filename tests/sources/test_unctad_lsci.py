from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "unctad.lsci"
NAMESPACE = "odd.unctad.latest"
API = "https://unctadstat-api.unctad.org/datamart-api/"
LSCI_COLUMNS = {
    "Quarter_Code": "VARCHAR",
    "Economy_Code": "VARCHAR",
    "Economy_Label": "VARCHAR",
    "M6047_Value": "DOUBLE",
    "M6047_Footnote_Code": "INTEGER",
    "M6047_MissingValue_Code": "VARCHAR",
    "M8004_Value": "INTEGER",
    "M4023_Value": "DOUBLE",
    "M4024_Value": "DOUBLE",
}
PLSCI_COLUMNS = {
    "Quarter_Code": "VARCHAR",
    "Port_Code": "VARCHAR",
    "Port_Label": "VARCHAR",
    "M6047_Value": "DOUBLE",
    "M6047_Footnote_Code": "INTEGER",
    "M6047_MissingValue_Code": "VARCHAR",
}
LSBCI_COLUMNS = {
    "Quarter_Code": "VARCHAR",
    "Economy_Code": "VARCHAR",
    "Partner_Code": "VARCHAR",
    "M6700_Value": "DOUBLE",
    "M6700_Footnote_Code": "INTEGER",
    "M6700_MissingValue_Code": "VARCHAR",
}
TABLES = {
    "lsci_quarterly": ("US.LSCI", LSCI_COLUMNS),
    "port_lsci_quarterly": ("US.PLSCI", PLSCI_COLUMNS),
    "bilateral_lsci": ("US.LSBCI", LSBCI_COLUMNS),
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


def _select_fields(path: str) -> list[str]:
    select = path.split("%24select=")[1]
    return [field.replace("%2F", "_") for field in select.split("%2C")]


def test_unctad_lsci_is_a_keyless_cc_by_igo_odata_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("UN Trade and Development (UNCTAD), Division on Technology and Logistics")
    for table_code in ("US.LSCI", "US.PLSCI", "US.LSBCI"):
        assert table_code in source["authority"]
        assert table_code in source["attribution"]
    assert "MDS Transmodal" in source["authority"]
    assert "MDS Transmodal" in source["attribution"]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/"
    assert "CC BY 3.0 IGO" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{API}US.LSCI/cur/Quarters?%24format=csv"
    assert source["release"]["pinned"] == {"duckdb_setting": "unctad_lsci_quarter", "example": "2026Q03"}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)


def test_unctad_lsci_shares_the_unctad_namespace_without_ref_collisions() -> None:
    refs: dict[str, str] = {}
    for source in _registry()["sources"]:
        if source.get("discovery", {}).get("namespace") != NAMESPACE:
            continue
        for table in source["tables"]:
            assert table["ref"] not in refs, f"{table['ref']} declared by both {refs[table['ref']]} and {source['id']}"
            refs[table["ref"]] = source["id"]
    for table_id in TABLES:
        assert refs[f"{NAMESPACE}.{table_id}"] == SOURCE_ID
    assert refs[f"{NAMESPACE}.economies"] == "unctad.trade_matrix"
    assert refs[f"{NAMESPACE}.tariff_rates"] == "unctad.tariff"


def test_unctad_lsci_release_resolves_the_newest_quarter() -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", resolve_sql.lower())) & BLOCKED_TOKENS
    assert f"read_csv('{API}US.LSCI/cur/Quarters?%24format=csv'" in resolve_sql
    assert "max(Code)" in resolve_sql
    assert "AS release" in resolve_sql

    # Same statement over an inline stand-in for the Quarters CSV: the newest quarter wins
    # because 'YYYYQnn' codes sort correctly as strings.
    local_sql = re.sub(
        r"read_csv\('[^']*'[^)]*\)",
        "(VALUES ('2026Q02', 'Q2 2026', false, NULL, 82), ('2026Q03', 'Q3 2026', false, NULL, 83),"
        " ('2006Q01', 'Q1 2006', false, NULL, 1)) AS quarters(Code, Label, Hidden, Note, SortOrder)",
        resolve_sql,
    )
    assert duckdb.connect().execute(local_sql).fetchall() == [("2026Q03",)]


def test_unctad_lsci_discovery_is_safe_source_controlled_read_csv_rows() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql splits on every non-alphanumeric char
    # and ignores string literals, so the URLs and JSON must stay keyword-free.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    assert "{release}" not in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for name, (table_code, columns) in TABLES.items():
        table_name, reader, path, layer, reader_options = rows[name]
        assert table_name == name
        assert reader == "read_csv"
        assert layer is None
        assert path.startswith(f"{API}{table_code}/cur/Facts?%24format=csv&%24select=")
        assert not any(ch in path for ch in "*[]")  # never a glob
        assert "$" not in path and " " not in path  # $ and spaces stay percent-encoded
        # Each selected OData field becomes exactly one flattened CSV column, in order.
        assert _select_fields(path) == list(columns)
        assert json.loads(reader_options) == {"header": True, "columns": columns}


def test_unctad_lsci_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        columns = TABLES[table_id][1]
        assert table["ref"] == ref
        assert list(table["columns_hint"]) == list(columns)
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
        typed = ", ".join(f"'{name}': '{kind}'" for name, kind in columns.items())
        assert f"columns = {{{typed}}}" in direct_sql

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            return sql[start : sql.index("\n", start + 1)] + sql[sql.index("\nWHERE ") :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)
        assert f"LIMIT {validation['limit']};" in odd_sql
        # Quarters are pinned because /cur/ floats with each quarterly edition.
        assert re.search(r"Quarter_Code = '20\d\dQ0\d'", odd_sql)

    bilateral = _tables()["bilateral_lsci"]["validations"][0]["odd_sql"]
    assert "Quarter_Code = '2026Q01'" in bilateral


def test_unctad_lsci_hints_and_warnings_cover_scale_growth_ports_and_symmetry() -> None:
    tables = _tables()
    lsci = tables["lsci_quarterly"]
    assert "year-on-year" in lsci["columns_hint"]["M4023_Value"]
    assert "previous quarter" in lsci["columns_hint"]["M4024_Value"]
    lsci_warnings = "\n".join(lsci["warnings"])
    assert "rescaled" in lsci_warnings and "not comparable" in lsci_warnings
    assert "leading zeros" in lsci_warnings
    assert "single month" in lsci_warnings
    assert "/cur/" in lsci_warnings
    assert "Overlap:" in lsci_warnings and "IS.SHP.GCNW.XQ" in lsci_warnings

    ports = tables["port_lsci_quarterly"]
    assert "UN/LOCODE" in ports["columns_hint"]["Port_Code"]
    assert "no safe split rule" in ports["columns_hint"]["Port_Label"]
    port_warnings = "\n".join(ports["warnings"])
    assert "scheduled liner calls" in port_warnings
    assert "M49" in port_warnings
    assert "Overlap:" in port_warnings

    bilateral = tables["bilateral_lsci"]
    bilateral_warnings = "\n".join(bilateral["warnings"])
    assert "Only first-quarter values" in bilateral_warnings
    assert "January 2026" in bilateral_warnings
    assert "symmetric" in bilateral_warnings and "Economy_Code < Partner_Code" in bilateral_warnings
    assert "Diagonal rows" in bilateral_warnings
    assert "Overlap:" in bilateral_warnings and "unctad.trade_matrix" in bilateral_warnings
