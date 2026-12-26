from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bundeswahlleiterin.rws"
NAMESPACE = "odd.bundeswahlleiterin_rws.latest"
# Content-addressed dam/jcr URLs of the 2025 "Zeitreihe seit 1953" files.
FILES = {
    "turnout_by_age_sex": "https://www.bundeswahlleiterin.de/dam/jcr/b758ff22-aee2-4970-ae7c-f168d6f7e0ee/btw_rws_wb-1953.csv",
    "second_vote_by_age_sex": "https://www.bundeswahlleiterin.de/dam/jcr/aee0cacd-111d-4cd1-94b4-e40a4c116cbb/btw_rws_zwst-1953.csv",
}
COLUMNS = {
    "turnout_by_age_sex": [
        "election_year", "sex", "age_group", "eligible_voters", "eligible_without_voting_cert",
        "eligible_with_voting_cert", "voters", "turnout_pct",
    ],
    "second_vote_by_age_sex": [
        "election_year", "sex", "age_group", "spd_pct", "cdu_pct", "gruene_pct", "fdp_pct", "afd_pct",
        "csu_pct", "linke_pct", "other_pct",
    ],
}
TYPES = {
    "turnout_by_age_sex": ["INTEGER", "VARCHAR", "VARCHAR", "BIGINT", "BIGINT", "BIGINT", "BIGINT", "DOUBLE"],
    "second_vote_by_age_sex": ["INTEGER", "VARCHAR", "VARCHAR"] + ["DOUBLE"] * 8,
}
# German source headers as they appear in the CSV header row.
SOURCE_HEADERS = {
    "turnout_by_age_sex": [
        "Bundestagswahl", "Geschlecht", "Altersgruppe etwa von ... bis ... Jahren", "Wahlberechtigte",
        "Wahlberechtigte ohne Wahlscheinvermerk", "Wahlberechtigte mit Wahlscheinvermerk", "Wählende", "Wahlbeteiligung",
    ],
    "second_vote_by_age_sex": [
        "Bundestagswahl", "Geschlecht", "Altersgruppe etwa von ... bis ... Jahren", "SPD", "CDU", "GRÜNE", "FDP",
        "AfD", "CSU", "PDS/Die Linke", "Sonstige",
    ],
}
VALIDATION_FILTERS = {
    "turnout_by_age_sex": (
        "election_year, sex, age_group, eligible_voters, eligible_with_voting_cert, voters, turnout_pct",
        "WHERE election_year IN (2021, 2025) AND sex = 'total' AND age_group IN ('18-20', '>=70', 'total')",
        "ORDER BY election_year, age_group",
        ["election_year", "age_group"],
        6,
    ),
    "second_vote_by_age_sex": (
        "election_year, sex, age_group, spd_pct, cdu_pct, afd_pct, linke_pct",
        "WHERE election_year = 2025 AND sex = 'total'",
        "ORDER BY age_group",
        ["age_group"],
        8,
    ),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Both files open with a UTF-8 BOM and '#'-prefixed license / methodology lines padded
# with empty semicolon fields, then a German header row, CRLF line ends, comma decimals.
TURNOUT_PREAMBLE = (
    "\ufeff# (c) Die Bundeswahlleiterin, Statistisches Bundesamt (Destatis), 2025;;;;;;;\r\n"
    "# Datenlizenz Deutschland – Namensnennung – Version 2.0 (https://www.govdata.de/dl-de/by-2-0);;;;;;;\r\n"
    "# ;;;;;;;\r\n"
    "# 1994 und 1998 wurde die repräsentative Wahlstatistik durch den Gesetzgeber ausgesetzt.;;;;;;;\r\n"
    "# ;;;;;;;\r\n"
    "Bundestagswahl;Geschlecht;Altersgruppe etwa von ... bis ... Jahren;Wahlberechtigte;"
    "Wahlberechtigte ohne Wahlscheinvermerk;Wahlberechtigte mit Wahlscheinvermerk;Wählende;Wahlbeteiligung\r\n"
)
SECOND_VOTE_PREAMBLE = (
    "\ufeff# (c) Die Bundeswahlleiterin, Statistisches Bundesamt (Destatis), 2025;;;;;;;;;;\r\n"
    "# Datenlizenz Deutschland – Namensnennung – Version 2.0 (https://www.govdata.de/dl-de/by-2-0);;;;;;;;;;\r\n"
    "# 1953 und 1957: Ergebnisse der CSU in CDU enthalten.;;;;;;;;;;\r\n"
    "# ;;;;;;;;;;\r\n"
    "Bundestagswahl;Geschlecht;Altersgruppe etwa von ... bis ... Jahren;SPD;CDU;GRÜNE;FDP;AfD;CSU;PDS/Die Linke;Sonstige\r\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _local_facade_sql(table_id: str, data_path: Path) -> str:
    """Rewrite the discovery path so its remote read_csv reads a local file instead."""
    path = _discovery_rows()[table_id][2]
    url = f"'{FILES[table_id]}'"
    assert url in path, table_id
    path = path.replace(url, f"'{data_path}'")
    assert "bundeswahlleiterin.de" not in path, (table_id, path)
    return path


def test_bundeswahlleiterin_rws_is_a_keyless_dl_de_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "DE"}]
    assert source["authority"].startswith("Die Bundeswahlleiterin (Federal Returning Officer of Germany)")
    assert "Wahlstatistikgesetz" in source["authority"]
    assert "sample" in source["authority"]
    # Same licence as bundeswahlleiterin.btw25, stated in each CSV preamble.
    assert source["license_url"] == "https://www.govdata.de/dl-de/by-2-0"
    assert source["attribution"].startswith("© Die Bundeswahlleiterin, Statistisches Bundesamt (Destatis), 2025")
    assert "Datenlizenz Deutschland – Namensnennung – Version 2.0" in source["attribution"]
    assert "btw_rws_wb-1953.csv" in source["attribution"]
    assert "btw_rws_zwst-1953.csv" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-url"
    assert source["release"]["latest"]["url"].startswith("https://www.bundeswahlleiterin.de/bundestagswahlen/2025/")
    assert ROW_DATE.fullmatch(source["release"]["latest"]["source_release"])
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(FILES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_bundeswahlleiterin_rws_does_not_collide_with_btw25() -> None:
    registry = load_registry(REGISTRY_PATH)
    siblings = [
        source for source in registry["sources"]
        if source["id"].startswith("bundeswahlleiterin.") and source["id"] != SOURCE_ID
    ]

    assert {source["id"] for source in siblings} >= {"bundeswahlleiterin.btw25"}
    own_refs = {table["ref"] for table in _tables().values()}
    for sibling in siblings:
        assert sibling["discovery"]["namespace"] != NAMESPACE
        assert not own_refs & {table["ref"] for table in sibling["tables"]}


def test_bundeswahlleiterin_rws_tables_are_table_first() -> None:
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == COLUMNS[table_id]
        assert table["rows_basis"] == "full"
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["rows_estimate"] > 0
        assert table["ask_for"]
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-26" in warnings
        assert "Reader:" in warnings
        assert "delim ';'" in warnings
        assert "chr(59)" in warnings
        assert "comment = '#'" in warnings
        assert "Overlap:" in warnings
        assert "bundeswahlleiterin.btw25" in warnings
        assert "1994 and 1998" in warnings
        assert "dam/jcr/<uuid>" in warnings
        assert "Three levels in one table" in warnings


def test_bundeswahlleiterin_rws_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        select, where, order_by, order_by_list, limit = VALIDATION_FILTERS[table_id]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert ROW_DATE.fullmatch(validation["source_release"])
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by_list
        assert validation["limit"] == limit
        assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;")
        assert f"'{FILES[table_id]}'" in validation["direct_sql"]
        assert "delim = ';', header = true, comment = '#', decimal_separator = ','" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert f"SELECT {select}" in sql
            assert where in sql
            assert order_by in sql
            assert f"LIMIT {limit}" in sql


def test_bundeswahlleiterin_rws_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert "';'" not in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(FILES)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"'{FILES[table_id]}'" in path
        assert "delim = chr(59), header = true, comment = '#', decimal_separator = ',', types = {" in path
        for header in SOURCE_HEADERS[table_id]:
            assert header in path, (table_id, header)
        for column in COLUMNS[table_id]:
            assert f" AS {column}" in path, (table_id, column)
        assert re.findall(r"read_csv\('([^']+)'", path) == [FILES[table_id]]
        # The discovery path must match the validation pair's inner SELECT except for the delimiter spelling.
        direct_sql = _tables()[table_id]["validations"][0]["direct_sql"]
        assert path.replace("chr(59)", "';'") in direct_sql


def test_bundeswahlleiterin_rws_turnout_facade_renames_and_maps_totals(tmp_path: Path) -> None:
    data = tmp_path / "btw_rws_wb-1953.csv"
    data.write_bytes(
        (
            TURNOUT_PREAMBLE
            + "1953;Summe;Summe;370600;;;319800;86,3\r\n"
            + "1953;m;21-24;13900;;;10800;77,7\r\n"
            + "2013;Summe;Summe;61946900;50601337;1,13E+07;44310929;71,5\r\n"
            + "2025;Summe;18-20;1447736;1115302;332434;1141347;78,8\r\n"
            + "2025;m|d|o;18-20;745796;592528;153268;575466;77,2\r\n"
            + "2025;w;>=70;8129216;5141757;2987459;6241685;76,8\r\n"
        ).encode("utf-8")
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('turnout_by_age_sex', data)}) ORDER BY election_year, sex, age_group"
    )

    assert [d[0] for d in result.description] == COLUMNS["turnout_by_age_sex"]
    assert [d[1] for d in result.description] == TYPES["turnout_by_age_sex"]
    assert result.fetchall() == [
        # 1953/1957 have no voting-certificate split: both columns stay NULL.
        (1953, "male", "21-24", 13900, None, None, 10800, 77.7),
        (1953, "total", "total", 370600, None, None, 319800, 86.3),
        # The one exponent-form cell in the file becomes an exact BIGINT.
        (2013, "total", "total", 61946900, 50601337, 11300000, 44310929, 71.5),
        (2025, "female", ">=70", 8129216, 5141757, 2987459, 6241685, 76.8),
        # From 2021 the source labels men 'm|d|o'; the facade keeps them under 'male'.
        (2025, "male", "18-20", 745796, 592528, 153268, 575466, 77.2),
        (2025, "total", "18-20", 1447736, 1115302, 332434, 1141347, 78.8),
    ]


def test_bundeswahlleiterin_rws_second_vote_facade_keeps_absent_parties_null(tmp_path: Path) -> None:
    data = tmp_path / "btw_rws_zwst-1953.csv"
    data.write_bytes(
        (
            SECOND_VOTE_PREAMBLE
            + "1953;Summe;Summe;29,9;43,3;;11,0;;;;15,8\r\n"
            + "1990;w;18-24;31,1;30,5;6,9;10,0;;6,4;3,2;11,9\r\n"
            + "2025;Summe;18-24;11,3;10,0;11,8;5,6;19,0;3,0;27,3;12,1\r\n"
            + "2025;w;18-24;11,4;8,0;12,5;3,8;12,6;2,4;37,1;12,3\r\n"
            + "2025;m|d|o;18-24;11,2;12,0;11,1;7,5;25,2;3,5;17,6;12,0\r\n"
        ).encode("utf-8")
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('second_vote_by_age_sex', data)}) ORDER BY election_year, sex"
    )

    assert [d[0] for d in result.description] == COLUMNS["second_vote_by_age_sex"]
    assert [d[1] for d in result.description] == TYPES["second_vote_by_age_sex"]
    rows = result.fetchall()
    assert rows == [
        # 1953: CSU folded into CDU, no GRÜNE / AfD / PDS yet -> NULL, not 0.
        (1953, "total", "total", 29.9, 43.3, None, 11.0, None, None, None, 15.8),
        (1990, "female", "18-24", 31.1, 30.5, 6.9, 10.0, None, 6.4, 3.2, 11.9),
        (2025, "female", "18-24", 11.4, 8.0, 12.5, 3.8, 12.6, 2.4, 37.1, 12.3),
        (2025, "male", "18-24", 11.2, 12.0, 11.1, 7.5, 25.2, 3.5, 17.6, 12.0),
        (2025, "total", "18-24", 11.3, 10.0, 11.8, 5.6, 19.0, 3.0, 27.3, 12.1),
    ]
    # Each row's party shares sum to about 100 (shares of valid second votes within the group).
    for row in rows:
        assert abs(sum(value for value in row[3:] if value is not None) - 100.0) < 0.3, row


def test_bundeswahlleiterin_rws_hints_explain_sample_bands_and_gaps() -> None:
    tables = _tables()

    turnout = tables["turnout_by_age_sex"]
    assert "No 1994 and 1998" in turnout["columns_hint"]["election_year"]
    assert "'m|d|o'" in turnout["columns_hint"]["sex"]
    assert "'18-20'" in turnout["columns_hint"]["age_group"]
    assert "'>=70'" in turnout["columns_hint"]["age_group"]
    assert "1,13E+07" in turnout["columns_hint"]["eligible_with_voting_cert"]
    assert "1957–1990" in turnout["columns_hint"]["voters"]
    turnout_warnings = "\n".join(turnout["warnings"])
    assert "Sample-based projections, not the official count" in turnout_warnings
    assert "Age bands change over time" in turnout_warnings
    assert "census.cps-voting" in turnout_warnings

    second = tables["second_vote_by_age_sex"]
    assert "NULL before 1980" in second["columns_hint"]["gruene_pct"]
    assert "NULL before 2013" in second["columns_hint"]["afd_pct"]
    assert "NULL before 1990" in second["columns_hint"]["linke_pct"]
    assert "1953 and 1957" in second["columns_hint"]["csu_pct"]
    assert "Sonstige" in second["columns_hint"]["other_pct"]
    second_warnings = "\n".join(second["warnings"])
    assert "Wide layout" in second_warnings
    assert "UNPIVOT" in second_warnings
    assert "'did not stand', not 0" in second_warnings
    assert "shares of valid second votes" in second_warnings
    assert "'>=60'" in second_warnings and "'60-69'" in second_warnings
