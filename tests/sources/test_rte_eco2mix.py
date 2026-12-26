from __future__ import annotations

import re
from datetime import date, datetime, time
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "rte.eco2mix"
NAMESPACE = "odd.rte_eco2mix.latest"
EXPORT_URL = (
    "https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets/eco2mix-national-cons-def/exports/parquet"
)
# The direct side reads a day-bounded ODSQL export (the full export takes ~1 min);
# the facade reads the full export and filters in SQL.
DAY_URL = f"{EXPORT_URL}?where=date%3D%272025-12-01%27"
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
COLUMNS = [
    "perimetre", "nature", "date", "heure", "date_heure", "consommation", "prevision_j1", "prevision_j",
    "fioul", "charbon", "gaz", "nucleaire", "eolien", "solaire", "hydraulique", "pompage", "bioenergies",
    "ech_physiques", "taux_co2", "ech_comm_angleterre", "ech_comm_espagne", "ech_comm_italie",
    "ech_comm_suisse", "ech_comm_allemagne_belgique", "fioul_tac", "fioul_cogen", "fioul_autres",
    "gaz_tac", "gaz_cogen", "gaz_ccg", "gaz_autres", "hydraulique_fil_eau_eclusee", "hydraulique_lacs",
    "hydraulique_step_turbinage", "bioenergies_dechets", "bioenergies_biomasse", "bioenergies_biogaz",
]
# Upstream stores date and heure as text, date_heure as TIMESTAMPTZ, and two power
# columns as text because a few rows say 'ND' (non disponible).
UPSTREAM_TEXT_POWER_COLUMNS = ("ech_comm_allemagne_belgique", "gaz_cogen")


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _path() -> str:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert rows == [("national_mix", "sql", rows[0][2])]
    return rows[0][2]


def _fixture(path: Path) -> None:
    """A two-row slice of the upstream export in its upstream types."""
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    numeric = [c for c in COLUMNS[5:] if c not in UPSTREAM_TEXT_POWER_COLUMNS]
    con.execute(
        f"""
        COPY (
          SELECT 'France' AS perimetre, 'Données définitives' AS nature, '2025-12-01' AS "date", '12:00' AS heure,
                 TIMESTAMPTZ '2025-12-01 11:00:00+00' AS date_heure,
                 {", ".join(f"CAST(70945 AS BIGINT) AS {c}" for c in numeric)},
                 '-1234' AS ech_comm_allemagne_belgique, 'ND' AS gaz_cogen
          UNION ALL
          SELECT 'France', 'Données définitives', '2025-12-01', '12:15',
                 TIMESTAMPTZ '2025-12-01 11:15:00+00',
                 {", ".join("NULL" for _ in numeric)},
                 'ND', NULL
        ) TO '{path.as_posix()}' (FORMAT parquet)
        """
    )


def test_license_and_table() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"].endswith("ETALAB-Licence-Ouverte-v2.0.pdf")
    assert "Licence Ouverte v2.0" in source["attribution"]
    assert "RTE" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-parquet", "url": EXPORT_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    table = _table()
    assert table["id"] == "national_mix"
    assert table["ref"] == f"{NAMESPACE}.national_mix"
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 0


def test_source_controlled_sql_passes_the_native_rules() -> None:
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(";") == 1
    tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
    assert "exports" in tokens  # the URL path segment must never collapse to 'export'
    assert not tokens & BLOCKED_TOKENS


def test_facade_reads_the_full_export_not_a_fixed_day() -> None:
    path = _path()
    assert re.findall(r"https://[^']+", path) == [EXPORT_URL]
    assert "?where=" not in path
    for column in COLUMNS:
        assert re.search(rf"\b{column}\b", path), column


def test_columns_hint_lists_every_facade_column_in_order() -> None:
    table = _table()
    assert list(table["columns_hint"]) == COLUMNS
    assert set(table["key_columns"]) <= set(COLUMNS)
    # Half-hourly columns are NULL on :15/:45 rows, so they are not key columns.
    assert "consommation" not in table["key_columns"]
    assert "nucleaire" not in table["key_columns"]
    assert table["columns_hint"]["date_heure"].startswith("TIMESTAMP ")
    assert table["columns_hint"]["date"].startswith("DATE ")
    assert table["columns_hint"]["heure"].startswith("TIME ")
    for column in UPSTREAM_TEXT_POWER_COLUMNS:
        assert table["columns_hint"][column].startswith("BIGINT ")
        assert "ND" in table["columns_hint"][column]


def test_reader_types_dates_converts_utc_and_nulls_nd(tmp_path: Path) -> None:
    fixture = tmp_path / "eco2mix.parquet"
    _fixture(fixture)
    con = duckdb.connect()
    con.execute("SET TimeZone = 'Europe/Paris'")  # the UTC conversion must not depend on the session zone
    result = con.execute(_path().replace(EXPORT_URL, fixture.as_posix()))
    assert [column[0] for column in result.description] == COLUMNS
    types = {column[0]: column[1] for column in result.description}
    assert types["date"] == "DATE"
    assert types["heure"] == "TIME"
    assert types["date_heure"] == "TIMESTAMP"
    assert {str(types[c]) for c in COLUMNS[5:]} == {"BIGINT"}
    full, quarter = [dict(zip(COLUMNS, row)) for row in result.fetchall()]
    assert full["date"] == date(2025, 12, 1)
    assert full["heure"] == time(12, 0)
    assert full["date_heure"] == datetime(2025, 12, 1, 11, 0)
    assert full["consommation"] == 70945
    assert full["ech_comm_allemagne_belgique"] == -1234
    assert full["gaz_cogen"] is None
    assert quarter["date_heure"] == datetime(2025, 12, 1, 11, 15)
    assert quarter["consommation"] is None
    assert quarter["ech_comm_allemagne_belgique"] is None
    assert quarter["gaz_cogen"] is None


def test_validation_compares_a_day_bounded_export_with_the_facade() -> None:
    (validation,) = _table()["validations"]
    assert validation["id"] == _table()["ref"]
    assert validation["source_release_floats"] is True
    assert DAY_URL in validation["direct_sql"]
    assert "make_timestamp(epoch_us(date_heure))" in validation["direct_sql"]
    assert f"FROM {_table()['ref']}\n" in validation["odd_sql"]
    assert "DATE '2025-12-01'" in validation["odd_sql"]
    assert "LOAD spatial" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY date_heure" in sql
        assert "LIMIT 2" in sql
