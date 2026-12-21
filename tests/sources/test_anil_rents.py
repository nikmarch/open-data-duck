from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "anil.rents"
NAMESPACE = "odd.anil.latest"
RESOURCE_BASE = "https://www.data.gouv.fr/api/1/datasets/r/"
EDITIONS = {
    "x2025": {"app", "app12", "app3", "mai"},
    "x2024": {"app", "app12", "app3", "mai"},
    "x2023": {"app", "app12", "app3", "mai"},
    "x2022": {"app", "app12", "app3", "mai"},
    "x2018": {"app", "mai"},
}
FACADE_COLUMNS = [
    "edition",
    "dwelling_type",
    "INSEE_C",
    "LIBGEO",
    "EPCI",
    "DEP",
    "REG",
    "loypredm2",
    "lwr.IPm2",
    "upr.IPm2",
    "TYPPRED",
    "nbobs_com",
    "nbobs_mail",
    "R2_adj",
    "id_zone",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_rows(release: str) -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_anil_rents_is_a_licence_ouverte_csv_source_with_edition_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert "DGALN" in source["authority"] and "ANIL" in source["authority"]
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence/"
    assert "Estimations ANIL" in source["attribution"]
    assert "Licence Ouverte" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "encodings"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'x2025' AS release;"
    assert release["latest"]["source_release"] == "2025-12-11"
    assert release["pinned"] == {"duckdb_setting": "anil_rents_edition", "example": "x2024"}


def test_anil_rents_discovery_sql_is_safe_and_stacks_each_edition() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens,
    # including inside string literals, so the delimiter goes through chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert not _tokens(discover_sql) & BLOCKED_TOKENS

    con = duckdb.connect()
    for release, dwelling_types in EDITIONS.items():
        (row,) = _discovery_rows(release)
        name, reader, path = row
        assert (name, reader) == ("rent_indicators", "sql")
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        assert path.count(RESOURCE_BASE) == len(dwelling_types)
        assert path.count(" UNION ALL ") == len(dwelling_types) - 1
        assert "encoding = 'windows-1252'" in path and "decimal_separator = ','" in path
        for dwelling_type in dwelling_types:
            assert f"'{dwelling_type}' AS dwelling_type" in path
        # Code-like columns stay text: leading zeros, 2A/2B, DOM_n zones.
        assert "'id_zone': 'VARCHAR'" in path and "'DEP': 'VARCHAR'" in path
        if release == "x2018":
            assert "NBobs_commune AS nbobs_com" in path
            assert "R2adj AS R2_adj" in path
            assert "THEN '0' || INSEE ELSE INSEE END AS INSEE_C" in path
        # The evaluated reader SQL must parse as exactly one SELECT statement.
        assert len(con.extract_statements(path)) == 1

    # The pinned variable also accepts a bare year; unknown editions yield no row.
    assert _discovery_rows("2024")[0][2] == _discovery_rows("x2024")[0][2]
    assert _discovery_rows("x2019") == []


def test_anil_rents_table_has_matching_validation_pairs() -> None:
    table = _table()
    assert table["id"] == "rent_indicators"
    assert table["ref"] == f"{NAMESPACE}.rent_indicators"
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == FACADE_COLUMNS

    validations = {validation["release"]: validation for validation in table["validations"]}
    assert set(validations) == {"x2025", "x2018"}
    for release, validation in validations.items():
        ref = f"odd.anil.{release}.rent_indicators"
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["commune_code"]
        odd_sql = validation["odd_sql"]
        direct_sql = validation["direct_sql"]
        assert f"FROM {ref}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "WHERE dwelling_type = 'app' AND INSEE_C IN (" in odd_sql
        assert RESOURCE_BASE in direct_sql and "encoding = 'windows-1252'" in direct_sql
        # Same filter set and ordering on both sides.
        match = re.search(r"IN \(([^)]*)\)", odd_sql)
        assert match is not None
        codes = match.group(1)
        assert f"IN ({codes})" in direct_sql
        assert direct_sql.rstrip().endswith("ORDER BY commune_code\nLIMIT 5;")
        assert odd_sql.rstrip().endswith("ORDER BY commune_code\nLIMIT 5;")


def test_anil_rents_hints_and_warnings_cover_type_filter_and_estimates() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    assert "Always filter dwelling_type" in warnings
    assert "asking" in warnings and "not signed-lease rents" in warnings
    assert "TYPPRED = 'commune'" in warnings
    assert "x2018" in warnings
    assert "arcgis.hud.fmr" in warnings
    assert '"lwr.IPm2"' in table["columns_hint"]["lwr.IPm2"]
    assert any("anil_rents_edition" in item for item in table["ask_for"])
