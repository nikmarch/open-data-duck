from __future__ import annotations

import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "idmc.gidd"
NAMESPACE = "odd.idmc.latest"
DISASTER_URL = (
    "https://data.humdata.org/dataset/bab7e849-6ac6-4936-b343-17444bff2bdb/resource/"
    "f760be9f-9a6a-4e59-a1be-163a42f5e98d/download/internal-displacements-new-displacements-associated-with-disasters.csv"
)
CONFLICT_URL = (
    "https://data.humdata.org/dataset/459fc96c-f196-44c1-a0a5-1b5a7b3592dd/resource/"
    "0fb4e415-abdb-481a-a3c6-8821e79919be/download/internal-displacements-new-displacements-idps.csv"
)
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Upstream CSV header order (no HXL row).
DISASTER_COLUMNS = (
    "iso3, country_name, year, start_date, start_date_accuracy, end_date, end_date_accuracy, event_name,"
    " hazard_category, hazard_category_name, hazard_sub_category, hazard_sub_category_name, hazard_type,"
    " hazard_type_name, hazard_sub_type, hazard_subtype_name, new_displacement, new_displacement_rounded,"
    " total_displacement, total_displacement_rounded, event_codes"
)
CONFLICT_COLUMNS = (
    "iso3, country_name, year, new_displacement, new_displacement_rounded, total_displacement,"
    " total_displacement_rounded"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _local_sql(path: str, columns: str, values: str) -> str:
    return path[: path.index("FROM read_csv(")] + f"FROM (VALUES {values}) AS t({columns})"


def test_idmc_gidd_is_a_keyless_attribution_licensed_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["authority"].startswith("Internal Displacement Monitoring Centre (IDMC")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == DISASTER_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["disaster_displacements", "conflict_displacements"]


def test_idmc_gidd_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert list(rows) == ["disaster_displacements", "conflict_displacements"]
    for (name, reader, path), url, columns in (
        (rows["disaster_displacements"], DISASTER_URL, DISASTER_COLUMNS),
        (rows["conflict_displacements"], CONFLICT_URL, CONFLICT_COLUMNS),
    ):
        assert reader == "sql"
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
        assert f"FROM read_csv('{url}', header = true, all_varchar = true)" in path
        assert "amazonaws" not in path
        for column in columns.split(", "):
            assert re.search(rf"\b{column}\b", path), (name, column)


def test_idmc_gidd_disaster_facade_casts_typed_columns() -> None:
    path = _discovery_rows()["disaster_displacements"][2]
    values = (
        "('PHL', 'Philippines', '2024', '2024-10-21', 'Day', '2024-10-27', 'Day', 'Philippines: Severe Tropical Storm"
        " Trami', '2', 'Weather related', '4', 'Meteorological', '14', 'Storm', '21', NULL, '2791407', '2791000',"
        " NULL, NULL, '[''TC-2024-000190-PHL'']'),"
        " ('AB9', NULL, '2019', '2019-08-01', 'Month', NULL, NULL, 'Abyei: Flood - 01/08/2019', '2',"
        " 'Weather related', '3', 'Hydrological', '10', 'Flood', '13', NULL, '0', NULL, '1200', '1200', '[]')"
    )
    con = duckdb.connect()
    local_sql = _local_sql(path, DISASTER_COLUMNS, values)
    rows = con.execute(
        "SELECT iso3, country_name, year, start_date::VARCHAR, end_date, hazard_type, hazard_type_name,"
        " new_displacement, total_displacement, event_codes"
        f" FROM ({local_sql}) ORDER BY iso3"
    ).fetchall()
    assert rows == [
        ("AB9", None, 2019, "2019-08-01", None, 10, "Flood", 0, 1200, "[]"),
        ("PHL", "Philippines", 2024, "2024-10-21", datetime.date(2024, 10, 27), 14, "Storm",
         2791407, None, "['TC-2024-000190-PHL']"),
    ]
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE ({local_sql})").fetchall()}
    assert list(types) == DISASTER_COLUMNS.split(", ")
    assert types["year"] == "INTEGER"
    assert types["start_date"] == types["end_date"] == "DATE"
    for column in ("hazard_category", "hazard_sub_category", "hazard_type", "hazard_sub_type"):
        assert types[column] == "INTEGER"
    for column in ("new_displacement", "new_displacement_rounded", "total_displacement", "total_displacement_rounded"):
        assert types[column] == "BIGINT"
    assert types["event_codes"] == "VARCHAR"


def test_idmc_gidd_conflict_facade_casts_typed_columns() -> None:
    path = _discovery_rows()["conflict_displacements"][2]
    values = "('SDN', 'Sudan', '2024', '3777679', '3778000', '11559970', '11560000'), ('AGO', 'Angola', '2009', '0', NULL, NULL, NULL)"
    con = duckdb.connect()
    local_sql = _local_sql(path, CONFLICT_COLUMNS, values)
    rows = con.execute(f"SELECT * FROM ({local_sql}) ORDER BY iso3").fetchall()
    assert rows == [
        ("AGO", "Angola", 2009, 0, None, None, None),
        ("SDN", "Sudan", 2024, 3777679, 3778000, 11559970, 11560000),
    ]
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE ({local_sql})").fetchall()}
    assert list(types) == CONFLICT_COLUMNS.split(", ")
    assert types["year"] == "INTEGER"
    for column in ("new_displacement", "new_displacement_rounded", "total_displacement", "total_displacement_rounded"):
        assert types[column] == "BIGINT"


def test_idmc_gidd_tables_have_matching_validation_pairs() -> None:
    expected = {
        "disaster_displacements": (DISASTER_URL, DISASTER_COLUMNS, ["new_displacement DESC", "start_date"], 3),
        "conflict_displacements": (CONFLICT_URL, CONFLICT_COLUMNS, ["year DESC"], 4),
    }
    for table in _source()["tables"]:
        url, columns, order_by, limit = expected[table["id"]]
        ref = f"{NAMESPACE}.{table['id']}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert list(table["columns_hint"]) == columns.split(", ")

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == limit

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"read_csv('{url}', all_varchar = true)" in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_csv" not in odd_sql
        tail = lambda sql: sql[sql.index("ORDER BY") :]
        assert tail(direct_sql) == tail(odd_sql)


def test_idmc_gidd_warnings_cover_data_quality_quirks() -> None:
    disaster, conflict = _source()["tables"]
    disaster_warnings = "\n".join(disaster["warnings"])
    assert "not unique people" in disaster_warnings
    assert "Do not count rows as disasters" in disaster_warnings
    assert "NULL means IDMC has no year-end stock estimate" in disaster_warnings
    assert "every May" in disaster_warnings
    assert "unhcr.population-statistics" in disaster_warnings
    conflict_warnings = "\n".join(conflict["warnings"])
    assert "no admin-1" in conflict_warnings
    assert "Do not add the two" in conflict_warnings
