from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "csu.volby_ps"
NAMESPACE = "odd.csu_volby_ps.latest"
TABLE_IDS = ["precinct_party_votes", "precinct_turnout", "candidates", "lists"]
DATA_ZIPS = {
    "ps2025": "https://www.volby.cz/opendata/ps2025/PS2025data20251005_csv.zip",
    "ps2021": "https://www.volby.cz/opendata/ps2021/PS2021_data_20211010_csv.zip",
    "ps2017": "https://www.volby.cz/opendata/ps2017/PS2017data20171021_csv.zip",
    "ps2013": "https://www.volby.cz/opendata/ps2013/PS2013_data_20230224_csv.zip",
}
REG_ZIPS = {
    "ps2025": "https://www.volby.cz/opendata/ps2025/PS2025reg20251005_csv.zip",
    "ps2021": "https://www.volby.cz/opendata/ps2021/PS2021reg20211111_csv.zip",
    "ps2017": "https://www.volby.cz/opendata/ps2017/PS2017reg20171021_csv.zip",
    "ps2013": "https://www.volby.cz/opendata/ps2013/PS2013_reg_20230428_csv.zip",
}
TURNOUT_COLUMNS_2025 = [
    "ID_OKRSKY", "TYP_FORM", "OPRAVA", "CHYBA", "OKRES", "OBEC", "OKRSEK", "KC_1", "KC_2", "ZAKRSTRANA",
    "VOL_SEZNAM", "VYD_OBALKY", "DOR_OBALKY", "DOR_ODLOZ", "ODEVZ_OBAL", "PL_HL_CELK",
]
TURNOUT_COLUMNS_2013 = [
    "ID_OKRSKY", "KRAJ", "OKRES", "OBEC", "OKRSEK", "VOL_SEZNAM", "VYD_OBALKY", "ODEVZ_OBAL", "PL_HL_CELK",
]
LIST_COLUMNS = [
    "KSTRANA", "VSTRANA", "NAZEVCELK", "NAZEV_STRK", "ZKRATKAK30", "ZKRATKAK8", "POCSTRVKO", "SLOZENI",
    "STAVREG", "PLAT_STR", "SLOZNEPLAT", "POCMANDCR", "NAZEVPLNY",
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


def test_volby_ps_is_a_cc_by_source_with_zipfs_and_election_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
    assert "ČSÚ" in source["attribution"] and "CC BY 4.0" in source["attribution"]
    assert "Act No. 247/1995" in source["authority"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}, "encodings"]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'ps2025' AS release;"
    assert release["latest"]["url"] == "https://www.volby.cz/opendata/ps2025/ps2025_opendata.htm"
    assert release["latest"]["source_release"] == "2025-10-05"
    assert release["pinned"] == {"duckdb_setting": "csu_volby_election", "example": "ps2021"}


def test_volby_ps_discovery_sql_is_safe_and_maps_each_election_to_its_zips() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens;
    # the ps2017 delimiter therefore goes through chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for release in DATA_ZIPS:
        rows = _discovery_rows(release)
        assert set(rows) == set(TABLE_IDS)
        folder = "" if release == "ps2017" else "csv_od/"
        delim = ";" if release == "ps2017" else ","

        name, reader, path, layer, options = rows["precinct_party_votes"]
        assert reader == "read_csv" and layer is None
        assert path == f"zip://{DATA_ZIPS[release]}/{folder}pst4p.csv"
        party_options = json.loads(options)
        assert party_options["header"] is True and party_options["delim"] == delim
        assert party_options["quote"] == '"' and party_options["escape"] == '"'
        assert "columns" not in party_options  # 2013 has 43 columns, the others 51

        name, reader, path, layer, options = rows["precinct_turnout"]
        assert reader == "read_csv" and layer is None
        assert path == f"zip://{DATA_ZIPS[release]}/{folder}pst4.csv"
        turnout_options = json.loads(options)
        assert turnout_options["delim"] == delim
        turnout_columns = turnout_options["columns"]
        if release == "ps2013":
            assert list(turnout_columns) == TURNOUT_COLUMNS_2013
        else:
            expected = list(TURNOUT_COLUMNS_2025)
            if release != "ps2025":
                expected = [column for column in expected if column not in {"DOR_OBALKY", "DOR_ODLOZ"}]
            assert list(turnout_columns) == expected
            assert turnout_columns["ZAKRSTRANA"] == "VARCHAR"
        assert all(kind == "BIGINT" for column, kind in turnout_columns.items() if column != "ZAKRSTRANA")

        name, reader, path, layer, options = rows["candidates"]
        if release == "ps2017":
            # Windows-1250 register with two unescaped inner quotes: only a
            # non-strict read_csv accepts it, and strict_mode is not a
            # whitelisted reader option, so the member goes through the sql reader.
            assert reader == "sql" and options is None
            assert path.startswith("SELECT * FROM read_csv('zip://" + REG_ZIPS[release] + "/psrk.csv'")
            assert "strict_mode = false" in path and "encoding = 'windows-1250'" in path
            assert "delim = chr(59)" in path and ";" not in path
        else:
            assert reader == "read_csv"
            assert path == f"zip://{REG_ZIPS[release]}/{folder}psrk.csv"
            candidate_options = json.loads(options)
            assert candidate_options["delim"] == "," and "columns" not in candidate_options
        assert layer is None

        name, reader, path, layer, options = rows["lists"]
        assert reader == "read_csv" and layer is None
        assert path == f"zip://{REG_ZIPS[release]}/{folder}psrkl.csv"
        list_options = json.loads(options)
        assert list_options["delim"] == delim
        assert list(list_options["columns"]) == LIST_COLUMNS
        assert list_options["columns"]["SLOZENI"] == "VARCHAR" and list_options["columns"]["STAVREG"] == "VARCHAR"
        assert list_options["columns"]["POCMANDCR"] == "BIGINT"
        if release == "ps2017":
            assert list_options["encoding"] == "windows-1250"
        else:
            assert "encoding" not in list_options

    # An unknown election id yields NULL paths so the facade reports "no table" instead of a 404.
    unknown = _discovery_rows("ps2010")
    assert all(row[2] is None for row in unknown.values())


def test_volby_ps_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.csu_volby_ps.ps2025.{table_id}"
        assert validation["release"] == "ps2025"
        assert validation["source_release"] == "2025-10-05"
        assert validation["compare"] == "exact"
        assert validation["limit"] in (5, 6)
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.csu_volby_ps.ps2025.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        zip_url = DATA_ZIPS["ps2025"] if table_id.startswith("precinct_") else REG_ZIPS["ps2025"]
        assert f"zip://{zip_url}/csv_od/" in direct_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)


def test_volby_ps_hints_and_warnings_cover_keys_releases_and_release_drift() -> None:
    tables = _tables()

    party = tables["precinct_party_votes"]
    for column in ("OBEC", "OKRSEK", "KSTRANA", "POC_HLASU", "HLASY_01", "HLASY_36", "POSL_KAND"):
        assert column in party["columns_hint"]
    assert [f"HLASY_{n:02d}" for n in range(1, 37)] == [c for c in party["columns_hint"] if c.startswith("HLASY_")]
    party_warnings = "\n".join(party["warnings"])
    assert "Always key on OBEC + OKRSEK" in party_warnings
    assert "never compare KSTRANA across releases" in party_warnings
    assert "do not add them to POC_HLASU" in party_warnings
    assert "999997" in party_warnings
    assert "ps2013 lacks TYP_FORM" in party_warnings
    assert "zipfs" in party_warnings
    assert "SET VARIABLE csu_volby_election = 'ps2021'" in party_warnings
    assert any("ps2021" in item for item in party["ask_for"])

    turnout = tables["precinct_turnout"]
    assert list(turnout["columns_hint"]) == TURNOUT_COLUMNS_2025
    turnout_warnings = "\n".join(turnout["warnings"])
    assert "VYD_OBALKY / VOL_SEZNAM" in turnout_warnings
    assert "DOR_OBALKY and DOR_ODLOZ exist only in ps2025" in turnout_warnings
    assert "60-character text bitmask" in turnout_warnings

    candidates = tables["candidates"]
    for column in ("VOLKRAJ", "KSTRANA", "PORCISLO", "PRIJMENI", "POCHLASU", "MANDAT", "PLATNOST"):
        assert column in candidates["columns_hint"]
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "real people" in candidate_warnings
    assert "MANDAT = 'A' marks the 200 elected" in candidate_warnings
    assert "Windows-1250" in candidate_warnings
    assert "republished 2021-11-11" in candidate_warnings

    lists = tables["lists"]
    assert list(lists["columns_hint"]) == LIST_COLUMNS
    list_warnings = "\n".join(lists["warnings"])
    assert "ANO 2011 is 22 in ps2025, 20 in ps2021, 21 in ps2017, 20 in ps2013" in list_warnings
    assert "pins them as VARCHAR" in list_warnings
