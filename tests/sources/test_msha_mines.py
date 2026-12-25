from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "msha.mines"
NAMESPACE = "odd.msha.latest"
REF = f"{NAMESPACE}.mines"
ZIP_URL = "https://arlweb.msha.gov/OpenGovernmentData/DataSets/Mines.zip"
MEMBER_URL = f"zip://{ZIP_URL}/Mines.txt"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# The 59 upstream headers of Mines.txt, in file order.
UPSTREAM_COLUMNS = [
    "MINE_ID", "CURRENT_MINE_NAME", "COAL_METAL_IND", "CURRENT_MINE_TYPE", "CURRENT_MINE_STATUS",
    "CURRENT_STATUS_DT", "CURRENT_CONTROLLER_ID", "CURRENT_CONTROLLER_NAME", "CURRENT_OPERATOR_ID",
    "CURRENT_OPERATOR_NAME", "STATE", "BOM_STATE_CD", "FIPS_CNTY_CD", "FIPS_CNTY_NM", "CONG_DIST_CD",
    "COMPANY_TYPE", "CURRENT_CONTROLLER_BEGIN_DT", "DISTRICT", "OFFICE_CD", "OFFICE_NAME", "ASSESS_CTRL_NO",
    "PRIMARY_SIC_CD", "PRIMARY_SIC", "PRIMARY_SIC_CD_1", "PRIMARY_SIC_CD_SFX", "SECONDARY_SIC_CD",
    "SECONDARY_SIC", "SECONDARY_SIC_CD_1", "SECONDARY_SIC_CD_SFX", "PRIMARY_CANVASS_CD", "PRIMARY_CANVASS",
    "SECONDARY_CANVASS_CD", "SECONDARY_CANVASS", "CURRENT_103I", "CURRENT_103I_DT", "PORTABLE_OPERATION",
    "PORTABLE_FIPS_ST_CD", "DAYS_PER_WEEK", "HOURS_PER_SHIFT", "PROD_SHIFTS_PER_DAY", "MAINT_SHIFTS_PER_DAY",
    "NO_EMPLOYEES", "PART48_TRAINING", "LONGITUDE", "LATITUDE", "AVG_MINE_HEIGHT", "MINE_GAS_CATEGORY_CD",
    "METHANE_LIBERATION", "NO_PRODUCING_PITS", "NO_NONPRODUCING_PITS", "NO_TAILING_PONDS",
    "PILLAR_RECOVERY_USED", "HIGHWALL_MINER_USED", "MULTIPLE_PITS", "MINERS_REP_IND", "SAFETY_COMMITTEE_IND",
    "MILES_FROM_OFFICE", "DIRECTIONS_TO_MINE", "NEAREST_TOWN",
]
# A header and two records copied from the 2026-12 file. The second record has
# a Windows-1252 byte (0xED) inside UTF-8 text and an unescaped quote pair
# inside a quoted field, the two things that make read_csv reject Mines.txt.
HEADER = "|".join(f'"{column}"' for column in UPSTREAM_COLUMNS)
ROW_1 = (
    '"0100003"|"O\'Neal Quarry & Mill"|"M"|"Surface"|"Active"|"01/22/1979"|"M00174"|"Martin Marietta Materials Inc"'
    '|"L16197"|"Martin Marietta Materials, Inc."|"AL"|"01"|"117"|"Shelby"|"06"|"Corporation"|"09/01/2026"|"M3"'
    '|"M3661"|"Birmingham AL Field Office (A)"|"000648021"|"327400"|"Lime"|"3274"|"00"|"142200"'
    '|"Crushed, Broken Limestone NEC"|"1422"|"00"|"6"|"Stone"|"6"|"Stone"|"Never Had 103I Status"||"N"||7|8|3|0|108'
    '|"Y"|"-86.758889"|"33.177778"||||||0|"N"|"N"|"N"|"N"|"N"|100'
    '|"Approx 7 miles south of the city of Alabaster on Hwy 31."|"Calera"'
)
ROW_2 = (
    '"5400298"|"Cantera Hip\xedromo "|"M"|"Surface"|"Abandoned"|"01/29/2020"|"M32074"|"Jose  Carro"|"L32074"'
    '|"Construcciones Jose Carro S.E."|"PR"|"54"|"053"|"Fajardo"||"Partnership"|"07/18/2019"|"M3"|"M3651"'
    '|"San Juan PR Field Office"|"000433698"|"142900"|"Crushed, Broken Stone NEC"|"1429"|"00"|||||"6"|"Stone"|||'
    '"Never Had 103I Status"||"N"||0|0|0|0|0|"N"|||||||0|"N"|"N"|"N"|"N"|"N"|"N"|0'
    '|"At the 1st "Y" go right."|"Fajardo"'
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def test_msha_is_a_keyless_public_domain_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"][0] == "energy"
    assert source["authority"].startswith("U.S. Department of Labor, Mine Safety and Health Administration (MSHA)")
    assert source["license_url"] == "https://www.dol.gov/general/aboutdol/copyright"
    assert ZIP_URL in source["attribution"]
    assert "public domain" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-url", "url": ZIP_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["mines"]


def test_msha_is_classified_as_us_national() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("energy", "us-national")


def test_msha_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert (name, reader) == ("mines", "sql")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_TOKENS
    # Whole-member blob read: read_csv cannot parse the mixed-encoding file.
    assert f"FROM read_blob('{MEMBER_URL}')" in path
    assert "decode(content, 'replace')" in path
    assert "read_csv" not in path
    duckdb.connect().execute(f"EXPLAIN SELECT * FROM ({path.replace(f'read_blob({chr(39)}{MEMBER_URL}{chr(39)})', '(SELECT NULL::BLOB AS content)')})")


def _local_facade(con: duckdb.DuckDBPyConnection) -> str:
    path = _discovery_row()[2]
    blob = "\n".join([HEADER, ROW_1, ROW_2, ""]).replace("\n", "\r\n").encode("latin-1")
    con.execute("CREATE TABLE sample AS SELECT ?::BLOB AS content", [blob])
    return path.replace(f"read_blob('{MEMBER_URL}')", "sample")


def test_msha_facade_survives_bad_bytes_and_unescaped_quotes() -> None:
    con = duckdb.connect()
    local_sql = _local_facade(con)

    columns = [row[0] for row in con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()]
    assert columns == [column.lower() for column in UPSTREAM_COLUMNS]

    rows = con.execute(
        "SELECT mine_id, current_mine_name, current_mine_status, current_status_dt, state, fips_cnty_cd,"
        " no_employees, latitude, longitude, directions_to_mine, nearest_town"
        f" FROM ({local_sql}) ORDER BY mine_id"
    ).fetchall()
    assert len(rows) == 2
    alabama, puerto_rico = rows
    assert alabama[:9] == ("0100003", "O'Neal Quarry & Mill", "Active", date(1979, 1, 22),
                           "AL", "117", 108, 33.177778, -86.758889)
    assert puerto_rico[0] == "5400298"
    # DuckDB decode(..., 'replace') turns the bad byte (and the bytes it swallowed) into '?'.
    assert puerto_rico[1].startswith("Cantera Hip?") and puerto_rico[1].endswith("omo")
    assert puerto_rico[5:9] == ("053", 0, None, None)
    assert puerto_rico[9] == 'At the 1st "Y" go right.'
    assert puerto_rico[10] == "Fajardo"

    described = {row[0]: row[1] for row in con.execute(f"DESCRIBE SELECT * FROM ({local_sql})").fetchall()}
    assert described["mine_id"] == "VARCHAR"
    assert described["current_status_dt"] == "DATE"
    assert described["no_employees"] == "INTEGER"
    assert described["latitude"] == "DOUBLE"
    assert described["fips_cnty_cd"] == "VARCHAR"


def test_msha_table_has_matching_validation_pair() -> None:
    (table,) = _source()["tables"]
    assert table["ref"] == REF
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 0
    for column in table["columns_hint"]:
        assert column in [c.lower() for c in UPSTREAM_COLUMNS], column

    (validation,) = table["validations"]
    assert validation["id"] == REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["no_employees DESC NULLS LAST", "mine_id"]
    assert validation["limit"] == 5

    direct_sql = validation["direct_sql"]
    odd_sql = validation["odd_sql"]
    assert f"read_blob('{MEMBER_URL}')" in direct_sql
    assert "INSTALL zipfs FROM community" in direct_sql
    assert f"FROM {REF}\n" in odd_sql
    assert "read_blob" not in odd_sql
    assert "zipfs" not in odd_sql
    tail = lambda sql: sql[sql.rindex("WHERE state") :]
    assert tail(direct_sql) == tail(odd_sql)
    # The direct control embeds exactly the facade SELECT the discovery row returns.
    assert _discovery_row()[2] in direct_sql.replace("\n  ", "\n")


def test_msha_warnings_cover_encoding_refresh_and_overlap() -> None:
    (table,) = _source()["tables"]
    warnings = " ".join(table["warnings"])
    assert "Windows-1252" in warnings
    assert "replaces invalid bytes with '?'" in warnings
    assert "every week" in warnings
    assert "Overlap: usgs.mrds.deposits" in warnings
    assert "current_mine_status = 'Active'" in warnings
