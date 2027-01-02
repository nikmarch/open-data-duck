from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "csu.volby_kz"
NAMESPACE = "odd.csu_volby_kz.latest"
TABLE_IDS = ["candidates", "lists", "precinct_turnout", "precinct_list_votes", "regions"]
DATA_ZIPS = {
    "kz2024": "https://www.volby.cz/opendata/kz2024/KZ2024data20240922_csv.zip",
    "kz2020": "https://www.volby.cz/opendata/kz2020/KZ2020_data_20201004a_csv.zip",
    "kz2016": "https://www.volby.cz/opendata/kz2016/KZ2016_data_20230223_csv.zip",
    "kz2012": "https://www.volby.cz/opendata/kz2012/KZ2012_data_20230223_csv.zip",
}
REG_ZIPS = {
    "kz2024": "https://www.volby.cz/opendata/kz2024/KZ2024reg20240922_csv.zip",
    "kz2020": "https://www.volby.cz/opendata/kz2020/KZ2020reg20201004a_csv.zip",
    "kz2016": "https://www.volby.cz/opendata/kz2016/KZ2016_reg_20230223_csv.zip",
    "kz2012": "https://www.volby.cz/opendata/kz2012/KZ2012_reg_20230223_csv.zip",
}
CIS_ZIPS = {
    "kz2024": "https://www.volby.cz/opendata/kz2024/KZ2024ciselniky20240922_csv.zip",
    "kz2020": "https://www.volby.cz/opendata/kz2020/KZ2020ciselniky20200918_csv.zip",
    "kz2016": "https://www.volby.cz/opendata/kz2016/KZ2016_cisel_20230223_csv.zip",
    "kz2012": "https://www.volby.cz/opendata/kz2012/KZ2012_cisel_20230223_csv.zip",
}
LIST_COLUMNS = [
    "KRZAST", "KSTRANA", "VSTRANA", "NAZEVCELK", "NAZEV_STRK", "ZKRATKAK30", "ZKRATKAK8", "POCSTRVKO",
    "SLOZENI", "STAVREG", "PLAT_STR", "SLOZNEPLAT",
]
REGION_COLUMNS = ["KRZAST", "NAZEVKRZ", "MANDATYKRZ", "KRAJ"]
TURNOUT_COLUMNS = [
    "ID_OKRSKY", "TYP_FORM", "OPRAVA", "CHYBA", "OKRES", "OBEC", "OKRSEK", "KC_1", "VOL_SEZNAM", "VYD_OBALKY",
    "ODEVZ_OBAL", "PL_HL_CELK", "KC_2", "ZAKRSTRANA",
]
# Keys IsSafeReaderOption (src/open_data_duck_extension.cpp) accepts for read_csv members.
NATIVE_READ_CSV_OPTIONS = {
    "all_varchar", "auto_detect", "columns", "compression", "dateformat", "delim", "encoding", "escape", "header",
    "ignore_errors", "max_line_size", "names", "new_line", "null_padding", "nullstr", "quote", "sample_size", "sep",
    "skip", "timestampformat",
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
    match = re.search(r"\n(WHERE|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_volby_kz_is_a_cc_by_source_with_zipfs_and_election_releases() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "CZ"}]
    assert source["license_url"] == "https://csu.gov.cz/conditions_for_use_and_further_dissemination"
    assert "ČSÚ" in source["attribution"] and "CC BY 4.0" in source["attribution"]
    assert "regional council elections" in source["attribution"]
    assert "Act No. 130/2000" in source["authority"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}, "encodings"]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == TABLE_IDS

    release = source["release"]
    assert release["latest"]["resolve_sql"].strip() == "SELECT 'kz2024' AS release;"
    assert release["latest"]["url"] == "https://www.volby.cz/opendata/kz2024/kz2024_opendata.htm"
    assert release["latest"]["source_release"] == "2024-09-22"
    assert release["pinned"] == {"duckdb_setting": "csu_volby_kz_election", "example": "kz2020"}


def test_volby_kz_discovery_sql_is_safe_and_maps_each_election_to_its_zips() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens;
    # the kz2020 delimiter therefore goes through chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for release in DATA_ZIPS:
        rows = _discovery_rows(release)
        assert set(rows) == set(TABLE_IDS)
        folder = "" if release == "kz2020" else "csv_od/"
        delim = ";" if release == "kz2020" else ","
        options_by_table = {}
        for table_id, (name, reader, path, layer, options) in rows.items():
            assert name == table_id and layer is None
            if release == "kz2020" and table_id == "candidates":
                # Fields the strict sniffer rejects need strict_mode = false, which is
                # not a whitelisted reader option, so the member goes through the sql reader.
                assert reader == "sql" and options is None
                assert path == (
                    f"SELECT * FROM read_csv('zip://{REG_ZIPS[release]}/kzrk.csv', header = true, delim = chr(59), "
                    "quote = '\"', escape = '\"', encoding = 'windows-1250', strict_mode = false)"
                )
                continue
            assert reader == "read_csv"
            parsed = json.loads(options)
            assert set(parsed) <= NATIVE_READ_CSV_OPTIONS
            assert parsed["header"] is True and parsed["delim"] == delim
            assert parsed["quote"] == '"' and parsed["escape"] == '"'
            options_by_table[table_id] = parsed

        if release != "kz2020":
            assert rows["candidates"][2] == f"zip://{REG_ZIPS[release]}/{folder}kzrk.csv"
        assert rows["lists"][2] == f"zip://{REG_ZIPS[release]}/{folder}kzrkl.csv"
        assert rows["precinct_turnout"][2] == f"zip://{DATA_ZIPS[release]}/{folder}kzt6.csv"
        assert rows["precinct_list_votes"][2] == f"zip://{DATA_ZIPS[release]}/{folder}kzt6p.csv"
        assert rows["regions"][2] == f"zip://{CIS_ZIPS[release]}/{folder}kzciskr.csv"

        # Column sets differ by release (BYDLISTEK, the 2016/2012 KRAJ column,
        # control sums), so the register and data members rely on the header.
        if release != "kz2020":
            assert "columns" not in options_by_table["candidates"]
        votes = options_by_table["precinct_list_votes"]
        assert "columns" not in votes and "encoding" not in votes

        turnout = options_by_table["precinct_turnout"]
        assert "encoding" not in turnout
        if release in {"kz2024", "kz2020"}:
            # The 99-character 0/1 bitmask must stay text; 2016 and 2012 have no such column.
            assert list(turnout["columns"]) == TURNOUT_COLUMNS
            assert turnout["columns"]["ZAKRSTRANA"] == "VARCHAR"
            assert all(kind == "BIGINT" for column, kind in turnout["columns"].items() if column != "ZAKRSTRANA")
        else:
            assert "columns" not in turnout

        lists = options_by_table["lists"]
        assert list(lists["columns"]) == LIST_COLUMNS
        assert lists["columns"]["SLOZENI"] == "VARCHAR" and lists["columns"]["STAVREG"] == "BIGINT"
        regions = options_by_table["regions"]
        assert list(regions["columns"]) == REGION_COLUMNS
        assert regions["columns"]["NAZEVKRZ"] == "VARCHAR"

        # kz2020: Windows-1250 register and code-list members. The data ZIP is UTF-8.
        for table_id in ("candidates", "lists", "regions"):
            if table_id not in options_by_table:
                continue
            if release == "kz2020":
                assert options_by_table[table_id]["encoding"] == "windows-1250"
            else:
                assert "encoding" not in options_by_table[table_id]

    # An unknown election id yields NULL paths so the facade reports "no table" instead of a 404.
    unknown = _discovery_rows("kz2008")
    assert set(unknown) == set(TABLE_IDS)
    assert all(row[2] is None for row in unknown.values())


def test_volby_kz_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        (validation,) = table["validations"]
        assert validation["id"] == f"odd.csu_volby_kz.kz2024.{table_id}"
        assert validation["release"] == "kz2024"
        assert validation["source_release"] == "2024-09-22"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM odd.csu_volby_kz.kz2024.{table_id}\n" in odd_sql
        assert "read_" not in odd_sql
        assert "INSTALL zipfs FROM community;" in direct_sql
        if table_id.startswith("precinct_"):
            zip_url = DATA_ZIPS["kz2024"]
        elif table_id == "regions":
            zip_url = CIS_ZIPS["kz2024"]
        else:
            zip_url = REG_ZIPS["kz2024"]
        assert f"zip://{zip_url}/csv_od/" in direct_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        assert _after_from(direct_sql) == _after_from(odd_sql)


def test_volby_kz_hints_and_warnings_cover_keys_regions_and_release_drift() -> None:
    tables = _tables()
    for table_id in TABLE_IDS:
        warnings = "\n".join(tables[table_id]["warnings"])
        assert "SET VARIABLE csu_volby_kz_election = 'kz2020'" in warnings
        assert "Smoke sample (2027-01-02), kz2024" in warnings
        assert any("kz2020" in item for item in tables[table_id]["ask_for"])

    candidates = tables["candidates"]
    for column in ("KRZAST", "KSTRANA", "PORCISLO", "PRIJMENI", "POCHLASU", "MANDAT", "PLATNOST"):
        assert column in candidates["columns_hint"]
    assert "SKRUTINIUM" not in candidates["columns_hint"]
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "real people" in candidate_warnings
    assert "Prague" in candidate_warnings
    assert "685 in kz2024" in candidate_warnings and "675 in kz2020" in candidate_warnings
    assert "Windows-1250" in candidate_warnings and "strict_mode = false" in candidate_warnings
    assert "add BYDLISTEK" in candidate_warnings
    assert "2000, 2004 and 2008 are not wired" in candidate_warnings

    lists = tables["lists"]
    assert list(lists["columns_hint"]) == LIST_COLUMNS
    list_warnings = "\n".join(lists["warnings"])
    assert "Join on KRZAST + KSTRANA" in list_warnings
    assert "There is no seat column" in list_warnings
    assert "pins it as VARCHAR" in list_warnings

    turnout = tables["precinct_turnout"]
    for column in ("OKRES", "OBEC", "OKRSEK", "VOL_SEZNAM", "VYD_OBALKY", "ODEVZ_OBAL", "PL_HL_CELK", "ZAKRSTRANA"):
        assert column in turnout["columns_hint"]
    assert "DOR_OBALKY" not in turnout["columns_hint"]
    turnout_warnings = "\n".join(turnout["warnings"])
    assert "VYD_OBALKY / VOL_SEZNAM" in turnout_warnings
    assert "OKRES // 100 * 100" in turnout_warnings
    assert "99-character text bitmask" in turnout_warnings
    assert "kz2016 and kz2012 have 9" in turnout_warnings

    votes = tables["precinct_list_votes"]
    for column in ("OBEC", "OKRSEK", "KSTRANA", "POC_HLASU", "HLASY_01", "HLASY_70", "POSL_KAND"):
        assert column in votes["columns_hint"]
    votes_warnings = "\n".join(votes["warnings"])
    assert "Always key on OBEC + OKRSEK" in votes_warnings
    assert "KSTRANA is only unique within a region" in votes_warnings
    assert "do not add them to POC_HLASU" in votes_warnings
    assert "kz2016 and kz2012 have 77" in votes_warnings

    regions = tables["regions"]
    assert list(regions["columns_hint"]) == REGION_COLUMNS
    region_warnings = "\n".join(regions["warnings"])
    assert "Prague (KRAJ 1100)" in region_warnings
    assert "685 seats" in region_warnings
