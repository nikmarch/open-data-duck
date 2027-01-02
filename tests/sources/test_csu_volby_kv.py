from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "csu.volby_kv"
NAMESPACE = "odd.csu_volby_kv.latest"
TABLE_IDS = ["lists", "candidates", "precinct_turnout", "precinct_list_votes"]
DATA_ZIPS = {
    "kv2026": "https://www.volby.cz/opendata/kv2026/KV2026_data_20261011_csv.zip",
    "kv2022": "https://www.volby.cz/opendata/kv2022/KV2022_data_20260328_csv.zip",
    "kv2018": "https://www.volby.cz/opendata/kv2018/KV2018_data_20230224_csv.zip",
    "kv2014": "https://www.volby.cz/opendata/kv2014/KV2014_data_20230224_csv.zip",
    "kv2010": "https://www.volby.cz/opendata/kv2010/KV2010_data_20230224_csv.zip",
}
REG_ZIPS = {
    "kv2026": "https://www.volby.cz/opendata/kv2026/KV2026reg20261011_csv.zip",
    "kv2022": "https://www.volby.cz/opendata/kv2022/KV2022reg20260328_csv.zip",
    "kv2018": "https://www.volby.cz/opendata/kv2018/KV2018_reg_20230224_csv.zip",
    "kv2014": "https://www.volby.cz/opendata/kv2014/KV2014_reg_20230224_csv.zip",
    "kv2010": "https://www.volby.cz/opendata/kv2010/KV2010_reg_20230224_csv.zip",
}
MEMBERS = {
    "lists": ("reg", "kvros.csv"),
    "candidates": ("reg", "kvrk.csv"),
    "precinct_turnout": ("data", "kvt3.csv"),
    "precinct_list_votes": ("data", "kvhl.csv"),
}
LIST_COLUMNS = [
    "OKRES", "KODZASTUP", "NAZEVZAST", "COBVODU", "POR_STR_HL", "OSTRANA", "VSTRANA", "NAZEVCELK",
    "ZKRATKAO30", "ZKRATKAO8", "POCSTR_SLO", "SLOZENI", "HLASY_STR", "PROCHLSTR", "MAND_STR",
]
CANDIDATE_COLUMNS = [
    "OKRES", "KODZASTUP", "COBVODU", "POR_STR_HL", "OSTRANA", "PORCISLO", "JMENO", "PRIJMENI", "TITULPRED",
    "TITULZA", "VEK", "POVOLANI", "BYDLISTEN", "PSTRANA", "NSTRANA", "PLATNOST", "POCHLASU", "PRESKOCENI",
    "POCPROCVSE", "MANDAT", "PORADIMAND", "PORADINAHR",
]
TURNOUT_COLUMNS_2026 = [
    "ID_OKRSKY", "TYP_FORM", "OPRAVA", "CHYBA", "OKRES", "OBEC", "OKRSEK", "KC_1", "TYPZASTUP", "COBVODU",
    "VOL_SEZNAM", "VYD_OBALKY", "VOL_PRUKAZ", "ODEVZ_OBAL", "PLAT_LISTKY", "PL_HL_CELK", "POCET_VS", "POC_VS_HL",
    "KC_2", "KODZASTUP",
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


def test_volby_kv_is_a_cc_by_source_with_zipfs_and_election_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "CZ"}]
    assert source["license_url"] == "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
    assert "ČSÚ" in source["attribution"] and "CC BY 4.0" in source["attribution"]
    assert "municipal council" in source["attribution"]
    assert "Act No. 491/2001" in source["authority"]
    # Every member is comma-delimited UTF-8 under csv_od/, so no encodings extension is needed.
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]
    assert release["latest"]["method"] == "static-election-id"
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'kv2026' AS release;"
    assert release["latest"]["url"] == "https://www.volby.cz/opendata/kv2026/kv2026_opendata.htm"
    assert release["latest"]["source_release"] == "2026-10-11"
    assert release["pinned"] == {"duckdb_setting": "csu_volby_kv_election", "example": "kv2022"}


def test_volby_kv_discovery_sql_is_safe_and_maps_each_election_to_its_zips() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon beyond the terminator and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for release in DATA_ZIPS:
        rows = _discovery_rows(release)
        assert set(rows) == set(TABLE_IDS)
        for table_id, (zip_kind, member) in MEMBERS.items():
            name, reader, path, layer, options = rows[table_id]
            zip_url = REG_ZIPS[release] if zip_kind == "reg" else DATA_ZIPS[release]
            assert reader == "read_csv" and layer is None
            assert path == f"zip://{zip_url}/csv_od/{member}"
            parsed = json.loads(options)
            assert parsed["header"] is True and parsed["delim"] == ","
            assert parsed["quote"] == '"' and parsed["escape"] == '"'
            assert "encoding" not in parsed
            if table_id == "lists":
                # Only the lists member pins columns: SLOZENI is leading-zero text and the
                # layout is identical across releases apart from the DATUMVOLEB prefix.
                columns = parsed["columns"]
                expected = list(LIST_COLUMNS) if release == "kv2026" else ["DATUMVOLEB", *LIST_COLUMNS]
                assert list(columns) == expected
                assert columns["SLOZENI"] == "VARCHAR" and columns["PROCHLSTR"] == "DOUBLE"
                assert columns["HLASY_STR"] == "BIGINT" and columns["MAND_STR"] == "BIGINT"
            else:
                # Column sets differ by release (kv2026 adds control columns and drops
                # DATUMVOLEB / KRAJ), so the other members rely on the header and sniffer.
                assert "columns" not in parsed

    # An unknown election id yields NULL paths so the facade reports "no table" instead of a 404.
    unknown = _discovery_rows("kv2006")
    assert all(row[2] is None for row in unknown.values())


def test_volby_kv_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(table["rows_as_of"]))
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.csu_volby_kv.kv2026.{table_id}"
        assert validation["release"] == "kv2026"
        assert validation["source_release"] == "2026-10-11"
        assert validation["compare"] == "exact"
        assert validation["limit"] in (5, 6)
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.csu_volby_kv.kv2026.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        zip_kind, member = MEMBERS[table_id]
        zip_url = REG_ZIPS["kv2026"] if zip_kind == "reg" else DATA_ZIPS["kv2026"]
        assert f"zip://{zip_url}/csv_od/{member}" in direct_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)
        order_by = validation["order_by"]
        assert f"ORDER BY {', '.join(order_by)}\n" in odd_sql


def test_volby_kv_hints_and_warnings_cover_keys_votes_and_release_drift() -> None:
    tables = _tables()

    lists = tables["lists"]
    assert list(lists["columns_hint"]) == LIST_COLUMNS
    list_warnings = "\n".join(lists["warnings"])
    assert "Votes are not voters" in list_warnings
    assert "VSTRANA 80 (NK) and 90 (SNK) are not parties" in list_warnings
    assert "never compare list numbers between councils or elections" in list_warnings
    assert "two councils per voter" in list_warnings
    assert "DATUMVOLEB" in list_warnings and "kv2026 has no DATUMVOLEB" in list_warnings
    assert "2018-11-30 repeat elections" in list_warnings and "774,365" in list_warnings
    assert "zipfs" in list_warnings
    assert "SET VARIABLE csu_volby_kv_election = 'kv2022'" in list_warnings
    assert "csu.volby_ps" in list_warnings
    assert any("kv2022" in item for item in lists["ask_for"])

    candidates = tables["candidates"]
    assert list(candidates["columns_hint"]) == CANDIDATE_COLUMNS
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "real people" in candidate_warnings
    assert "MANDAT = 'A' marks the 61,677 elected" in candidate_warnings
    assert "full candidate votes, not preferential marks" in candidate_warnings
    assert "KODZASTUP + COBVODU + POR_STR_HL" in candidate_warnings

    turnout = tables["precinct_turnout"]
    assert list(turnout["columns_hint"]) == TURNOUT_COLUMNS_2026
    turnout_warnings = "\n".join(turnout["warnings"])
    assert "VYD_OBALKY / VOL_SEZNAM on TYPZASTUP = 1" in turnout_warnings
    assert "counts them twice" in turnout_warnings
    assert "Always key on OBEC + OKRSEK" in turnout_warnings
    assert "kv2026 adds TYP_FORM, OPRAVA, CHYBA" in turnout_warnings
    assert "Precinct numbering changed in 2014" in turnout_warnings

    votes = tables["precinct_list_votes"]
    hlasy = [column for column in votes["columns_hint"] if column.startswith("HLASY_")]
    assert hlasy == [f"HLASY_{n:02d}" for n in range(1, 71)]
    for column in ("OBEC", "OKRSEK", "TYPZASTUP", "POR_STR_HL", "POC_HLASU", "POSL_KAND", "KC_SUM"):
        assert column in votes["columns_hint"]
    assert "DATUMVOLEB" not in votes["columns_hint"] and "KRAJ" not in votes["columns_hint"]
    vote_warnings = "\n".join(votes["warnings"])
    assert "Always key on OBEC + OKRSEK + TYPZASTUP" in vote_warnings
    assert "do not add them to POC_HLASU" in vote_warnings
    assert "precinct_turnout.KODZASTUP" in vote_warnings
    assert "KODZASTUP + COBVODU + POR_STR_HL" in vote_warnings
    assert "2018-11-30 repeat elections" in vote_warnings
