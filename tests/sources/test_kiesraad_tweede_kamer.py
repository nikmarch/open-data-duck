from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "kiesraad.tweede_kamer"
NAMESPACE = "odd.kiesraad.latest"
ZIP_URLS = {
    "tk2025": (
        "https://data.overheid.nl/sites/default/files/dataset/a16f3352-c9ce-4831-a314-f989d442a258/"
        "resources/Verkiezingsuitslag%20Tweede%20Kamer%202025%20%28CSV%20Formaat%29.zip"
    ),
    "tk2023": (
        "https://data.overheid.nl/sites/default/files/dataset/e3fe6e42-06ab-4559-a466-a32b04247f68/"
        "resources/Verkiezingsuitslag%20Tweede%20Kamer%202023%20%28CSV%20formaat%29.zip"
    ),
}
POLLING_STATION_COLUMNS = [
    "GemeenteCode",
    "GemeenteNaam",
    "Postcode",
    "StembureauNaam",
    "StembureauCode",
    "PartijNaam",
    "AantalStemmen",
]
RESULTS_COLUMNS = [
    "Regio",
    "RegioCode",
    "OuderRegioCode",
    "GrootOuderRegioCode",
    "Partij",
    "LijstNummer",
    "LijstNaam",
    "KandidaatNummer",
    "KandidaatInitialen",
    "KandidaatVoornaam",
    "KandidaatTussenvoegsel",
    "KandidaatAchternaam",
    "KandidaatWoonplaats",
    "KandidaatGeslacht",
    "VeldType",
    "Waarde",
]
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


def _discovery_rows(release: str) -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _select_list(sql: str) -> str:
    """Return the SELECT list (the line before the FROM clause)."""
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    """Return the clauses after the FROM target (WHERE / ORDER BY / LIMIT)."""
    match = re.search(r"\nWHERE ", sql)
    assert match is not None
    return sql[match.start() :]


def test_tweede_kamer_is_a_cc0_source_with_zipfs_and_election_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/deed.nl"
    assert "Kiesraad" in source["attribution"] and "CC0" in source["attribution"]
    assert "Kiesraad" in source["authority"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["polling_station_votes", "results"]

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'tk2025' AS release;"
    assert release["latest"]["url"] == "https://data.overheid.nl/dataset/verkiezingsuitslag-tweede-kamer-2025"
    assert release["pinned"] == {"duckdb_setting": "kiesraad_election", "example": "tk2023"}


def test_tweede_kamer_discovery_sql_is_safe_and_maps_each_election_to_its_zip() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for release, zip_url in ZIP_URLS.items():
        year = release[2:]
        rows = _discovery_rows(release)
        assert set(rows) == {"polling_station_votes", "results"}
        for name, reader, path, layer, reader_options in rows.values():
            assert reader == "read_csv"
            assert layer is None
            assert path.startswith(f"zip://{zip_url}/TK{year}_")
            options = json.loads(reader_options)
            assert options["delim"] == ";"
            assert options["header"] is True
            # With an explicit columns schema the sniffer picks the apostrophe of
            # 's-Gravenhage as the quote character; pin the real one.
            assert options["quote"] == '"' and options["escape"] == '"'
        polling = json.loads(rows["polling_station_votes"][4])["columns"]
        assert list(polling) == POLLING_STATION_COLUMNS
        assert polling["GemeenteCode"] == "VARCHAR" and polling["Postcode"] == "VARCHAR"
        assert polling["AantalStemmen"] == "BIGINT"
        assert rows["polling_station_votes"][2].endswith(f"/TK{year}_Stemmen_Per_Lijst_Per_Stembureau.csv")
        results = json.loads(rows["results"][4])["columns"]
        assert list(results) == RESULTS_COLUMNS
        assert results["RegioCode"] == "VARCHAR"
        assert results["LijstNummer"] == "BIGINT" and results["KandidaatNummer"] == "BIGINT"
        assert results["Waarde"] == "BIGINT"
        assert rows["results"][2].endswith(f"/TK{year}_uitslag.csv")

    # An unknown election id yields NULL paths so the facade reports "no table" instead of a 404.
    unknown = _discovery_rows("tk1999")
    assert all(row[2] is None for row in unknown.values())


def test_tweede_kamer_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.kiesraad.tk2025.{table_id}"
        assert validation["release"] == "tk2025"
        assert validation["source_release"] == "2025-11-11"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.kiesraad.tk2025.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        assert f"zip://{ZIP_URLS['tk2025']}/TK2025_" in direct_sql
        assert "delim = ';'" in direct_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)


def test_tweede_kamer_hints_and_warnings_cover_keys_levels_and_releases() -> None:
    tables = _tables()

    polling = tables["polling_station_votes"]
    assert list(polling["columns_hint"]) == POLLING_STATION_COLUMNS
    polling_warnings = "\n".join(polling["warnings"])
    assert "StembureauCode repeats across municipalities" in polling_warnings
    assert "without leading zeros" in polling_warnings
    assert "onderzoeksdata" in polling_warnings
    assert "zipfs" in polling_warnings
    assert "SET VARIABLE kiesraad_election = 'tk2023'" in polling_warnings
    assert any("tk2023" in item for item in polling["ask_for"])

    results = tables["results"]
    assert list(results["columns_hint"]) == RESULTS_COLUMNS
    for veld_type in (
        "Kiesgerechtigden", "Opkomst", "AantalGeldigeStemmen", "AantalOngeldigeStemmen", "AantalBlancoStemmen",
        "LijstAantalStemmen", "LijstAantalZetels", "KandidaatAantalStemmen", "KandidaatGekozen",
    ):
        assert veld_type in results["columns_hint"]["VeldType"]
    results_warnings = "\n".join(results["warnings"])
    assert "Always filter VeldType" in results_warnings
    assert "Never sum across RegioCode levels" in results_warnings
    assert "KandidaatAantalStemmen) exist only for L, P and K regions" in results_warnings
    assert "onderzoeksdata" in results_warnings
    assert "SET VARIABLE kiesraad_election = 'tk2023'" in results_warnings
