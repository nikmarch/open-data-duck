from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "growthlab.atlas_sitc"
NAMESPACE = "odd.growthlab_atlas_sitc.v18"
DATAFILE_URL = "https://dataverse.harvard.edu/api/access/datafile/{id}"
# Dataverse datafile ids for dataset doi:10.7910/DVN/H8SFD2 version 18.0.
DATAFILE_IDS = {
    "country_year": 13685143,
    "country_country_year": 13685154,
    "country_product_year_1": 13685144,
    "country_product_year_2": 13685146,
    "product_year_1": 13685157,
    "product_year_2": 13685145,
    "product_year_4": 13685156,
    "data_dictionary": 13685147,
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


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_growthlab_atlas_sitc_is_a_cc0_dataverse_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("The Growth Lab at Harvard University")
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert "doi:10.7910/DVN/H8SFD2" in source["attribution"]
    assert "CC0 1.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["source_release"] == "18.0"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(DATAFILE_IDS)


def test_growthlab_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    # Native ValidateSourceControlledSql tokenizes on every non-alphanumeric char;
    # "export_value"/"import_value" stay whole tokens, but a bare export/import would fail.
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == list(DATAFILE_IDS)
    for name, (row_name, reader, path, layer, options) in rows.items():
        assert reader == "read_csv"
        assert layer is None
        assert path == DATAFILE_URL.format(id=DATAFILE_IDS[name])
        parsed = json.loads(options)
        assert parsed["header"] is True
        # Explicit columns keep SITC codes as VARCHAR (auto-detect turns '0011' into 11).
        assert list(parsed["columns"]) == list(_tables()[name]["columns_hint"])
        if "product_sitc_code" in parsed["columns"]:
            assert parsed["columns"]["product_sitc_code"] == "VARCHAR"


def test_growthlab_reader_columns_keep_leading_zeros(tmp_path: Path) -> None:
    options = json.loads(_discovery_rows()["product_year_4"][4])
    columns = ", ".join(f"'{name}': '{kind}'" for name, kind in options["columns"].items())
    sample = tmp_path / "sitc_product_year_4.csv"
    sample.write_text(
        "product_id,product_sitc_code,year,export_value,import_value,pci\n"
        "650,0011,1962,392906486,392906486,-1.611\n"
    )
    row = duckdb.connect().execute(
        f"SELECT product_sitc_code, year, export_value FROM read_csv('{sample}', header = true, columns = {{{columns}}})"
    ).fetchone()
    assert row == ("0011", 1962, 392906486)


def test_growthlab_tables_have_matching_validation_pairs() -> None:
    rows = _discovery_rows()
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "v18"
        assert validation["source_release"] == "18.0"
        assert validation["compare"] == "exact"

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_csv(" not in odd_sql
        assert f"read_csv('{rows[table_id][2]}',\n" in direct_sql
        columns = json.loads(rows[table_id][4])["columns"]
        flat_direct = re.sub(r"\s+", " ", direct_sql)
        assert ", ".join(f"'{name}': '{kind}'" for name, kind in columns.items()) in flat_direct

        def select_and_tail(sql: str) -> str:
            start = sql.index("\nSELECT ")
            select = sql[start : sql.index("\n", start + 1)]
            match = re.search(r"\n(WHERE|ORDER BY) ", sql)
            assert match is not None
            return select + sql[match.start() :]

        assert select_and_tail(direct_sql) == select_and_tail(odd_sql)
        assert f"LIMIT {validation['limit']};" in odd_sql


def test_growthlab_warnings_cover_atlas_pitfalls() -> None:
    tables = _tables()
    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "mirror-reconciled" in warnings
        assert "version 18.0" in warnings
        assert "rate-limits" in warnings
        assert "cepii.baci" in warnings
    assert "tiny territories" in "\n".join(tables["country_year"]["warnings"])
    assert "both sides" in "\n".join(tables["country_country_year"]["warnings"])
    for table_id in ("country_product_year_1", "country_product_year_2"):
        assert "export_rca" in "\n".join(tables[table_id]["warnings"])
