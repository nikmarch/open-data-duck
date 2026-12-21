from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bfs_ch.nrw2023"
NAMESPACE = "odd.bfs_ch_nrw.latest"
BASE_URL = "https://ogd-static.voteinfo-app.ch/v4/ogd/sd-t-17.02-NRW2023-"
TABLE_FILES = {
    "party_results_municipality": "parteien.json",
    "turnout_municipality": "wahlbeteiligung.json",
    "list_votes_municipality": "listen-gde.json",
    "parties": "metadaten.json",
}
STRUCT_FIELDS = {
    "party_results_municipality": [
        "gemeinde_nummer", "gemeinde_bezeichnung", "kanton_nummer", "partei_id", "stimmen_partei",
        "letzte_wahl_stimmen_partei", "differenz_stimmen_partei", "partei_staerke", "letzte_wahl_partei_staerke",
        "differenz_partei_staerke", "partei_rang", "flag_staerkste_partei",
    ],
    "turnout_municipality": [
        "gemeinde_nummer", "gemeinde_bezeichnung", "kanton_nummer", "wahlberechtigte", "eingelegte_wahlzettel",
        "leere_wahlzettel", "ungueltige_wahlzettel", "gueltige_wahlzettel", "wahlbeteiligung",
        "letzte_wahl_wahlbeteiligung", "differenz_wahlbeteiligung",
    ],
    "list_votes_municipality": [
        "kanton_nummer", "kanton_bezeichnung", "gemeinde_nummer", "gemeinde_bezeichnung", "liste_nummer_bfs",
        "liste_nummer_kanton", "partei_id", "stimmen_liste",
    ],
}
PARTY_COLUMNS = [
    "partei_id", "partei_kurz_de", "partei_kurz_fr", "partei_kurz_it", "partei_kurz_en", "partei_name_de",
    "partei_name_en", "parteigruppen_id", "parteigruppe_kurz_de", "parteipolitische_lager_id", "lager_kurz_de",
    "lager_kurz_en",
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


def _struct_fields(sql: str) -> list[str]:
    struct = re.search(r"STRUCT\((.*?)\)\[\]", sql)
    assert struct is not None
    return [part.strip().split(" ")[0] for part in struct.group(1).split(",")]


def test_bfs_ch_nrw2023_is_an_open_use_source_with_a_fixed_election_release() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://opendata.swiss/en/terms-of-use#terms_by"
    assert "Swiss Federal Statistical Office" in source["attribution"]
    assert "opendata.swiss" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLE_FILES)

    latest = source["release"]["latest"]
    assert latest["resolve_sql"].strip() == "SELECT 'nrw2023' AS release;"
    assert latest["source_release"] == "2023-10-22"


def test_bfs_ch_nrw2023_discovery_sql_is_safe_and_reads_the_bfs_files() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects semicolons and blocked tokens
    # anywhere in the discovery SQL and in each returned table SQL.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows("nrw2023")
    assert set(rows) == set(TABLE_FILES)
    for table_id, file_name in TABLE_FILES.items():
        name, reader, path, layer, options = rows[table_id]
        assert reader == "sql" and layer is None and options is None
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert re.findall(r"read_json\('([^']+)'", path) == [BASE_URL + file_name]
        if table_id in STRUCT_FIELDS:
            assert _struct_fields(path) == STRUCT_FIELDS[table_id]
        duckdb.connect().execute(f"EXPLAIN {path}")

    # listen-gde.json is one JSON object larger than the 16 MB default.
    assert "maximum_object_size = 300000000" in rows["list_votes_municipality"][2]


def test_bfs_ch_nrw2023_unknown_election_has_no_paths() -> None:
    rows = _discovery_rows("nrw2019")
    assert set(rows) == set(TABLE_FILES)
    assert all(row[2] is None for row in rows.values())


def test_bfs_ch_nrw2023_tables_have_hints_and_matching_validation_pairs() -> None:
    tables = _tables()
    for table_id, fields in STRUCT_FIELDS.items():
        assert list(tables[table_id]["columns_hint"]) == fields
    assert list(tables["parties"]["columns_hint"]) == PARTY_COLUMNS
    assert any("party votes, not voters" in w for w in tables["party_results_municipality"]["warnings"])

    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.bfs_ch_nrw.nrw2023.{table_id}"
        assert validation["release"] == "nrw2023"
        assert f"FROM {validation['id']}" in validation["odd_sql"]
        direct_select = validation["direct_sql"].split("\nSELECT ")[1].split("\nFROM")[0]
        odd_select = validation["odd_sql"].split("\nSELECT ")[1].split("\nFROM")[0]
        assert direct_select == odd_select
        assert validation["direct_sql"].split("\nWHERE ")[-1] == validation["odd_sql"].split("\nWHERE ")[-1]
