from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statistik_at.justice"
NAMESPACE = "odd.statistik_at_justice.latest"
DATA_BASE = "https://data.statistik.gv.at/data/"
# table id -> Statistik Austria dataset id (the data file; code lists share the prefix)
DATASETS = {
    "offences_by_court_district": "OGD_krimi001_KRIMI_1",
    "offences_by_law": "OGD_krimi001_KRIMI_2",
    "persons_convicted": "OGD_krimi003_KRIMI_VSP_1",
    "reconvictions": "OGD_krimi002_KRIMI_WVS_1",
}
CODE_LISTS = {
    "offences_by_court_district": "OGD_krimi001_KRIMI_1_C-KRIMEA9-0",
    "offences_by_law": "OGD_krimi001_KRIMI_2_C-KRIM10-0",
    "reconvictions": "OGD_krimi002_KRIMI_WVS_1_C-WV57-0",
}
COLUMNS = {
    "offences_by_court_district": [
        "year", "level", "court_district_code", "court_district", "court_district_en", "olg_code", "olg", "offences",
    ],
    "offences_by_law": ["year", "law_group_code", "law_group", "law_group_en", "offences"],
    "persons_convicted": ["year", "persons_convicted"],
    "reconvictions": ["year", "reconvictions", "reconvictions_label", "persons"],
}
# Statistik Austria source column codes as they appear in the raw CSV headers.
SOURCE_HEADERS = {
    "offences_by_court_district": ["C-A10-0", "C-KRIMEA9-0", "F-KRIM-1"],
    "offences_by_law": ["C-A10-0", "C-KRIM10-0", "F-KRIM-1"],
    "persons_convicted": ["C-A10-0", "F-KRIM-1"],
    "reconvictions": ["C-A10-0", "C-WV57-0", "F-KRIM-1"],
}
VALIDATION_FILTERS = {
    "offences_by_court_district": (
        "year, level, court_district_code, court_district, olg_code, offences",
        "WHERE year IN (2024, 2025) AND level = 'landesgericht' AND court_district_code IN ('1', '12', '15')",
        "ORDER BY year, court_district_code",
        ["year", "court_district_code"],
        10,
    ),
    "offences_by_law": (
        "year, law_group_code, law_group_en, offences",
        "WHERE year IN (2024, 2025)",
        "ORDER BY year, law_group_code",
        ["year", "law_group_code"],
        4,
    ),
    "persons_convicted": (
        "year, persons_convicted",
        "WHERE year IN (2012, 2020, 2024, 2025)",
        "ORDER BY year",
        ["year"],
        4,
    ),
    "reconvictions": (
        "year, reconvictions, reconvictions_label, persons",
        "WHERE year IN (2024, 2025) AND reconvictions <= 2",
        "ORDER BY year, reconvictions",
        ["year", "reconvictions"],
        6,
    ),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# The court-district code list has a populated FK column; the other lists leave the
# third header cell empty (DuckDB names it column2), hence all_varchar in the reader.
DISTRICT_LIST_HEADER = "code;name;FK;en_name;de_desc;de_link;en_desc;en_link;de_syn;en_syn\r\n"
PLAIN_LIST_HEADER = "code;name;;en_name;de_desc;de_link;en_desc;en_link;de_syn;en_syn\r\n"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _local_facade_sql(table_id: str, data_path: Path, code_list_path: Path | None = None) -> str:
    """Rewrite the discovery path so its remote read_csv calls read local files instead."""
    path = _discovery_rows()[table_id][2]
    url = f"'{DATA_BASE}{DATASETS[table_id]}.csv'"
    assert url in path, table_id
    path = path.replace(url, f"'{data_path}'")
    if table_id in CODE_LISTS:
        assert code_list_path is not None
        list_url = f"'{DATA_BASE}{CODE_LISTS[table_id]}.csv'"
        assert list_url in path, table_id
        path = path.replace(list_url, f"'{code_list_path}'")
    assert DATA_BASE not in path, (table_id, path)
    return path


def test_statistik_at_justice_is_a_keyless_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "AT"}]
    assert source["authority"].startswith("Statistik Austria (Bundesanstalt Statistik Österreich)")
    assert "data.statistik.gv.at" in source["authority"]
    assert "Strafregister" in source["authority"]
    # Same portal terms already accepted for statistik_at.prices / population / housing / trade.
    assert source["license_url"] == "https://data.statistik.gv.at/web/?page=terms"
    assert source["attribution"].startswith("Source: Statistik Austria — data.statistik.gv.at")
    assert "CC BY 4.0" in source["attribution"]
    assert "Datenquelle: Statistik Austria — data.statistik.gv.at" in source["attribution"]
    for dataset in DATASETS.values():
        assert dataset in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == f"{DATA_BASE}OGD_krimi001_KRIMI_1.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(DATASETS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_statistik_at_justice_does_not_collide_with_sibling_statistik_at_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    siblings = [source for source in registry["sources"] if source["id"].startswith("statistik_at.") and source["id"] != SOURCE_ID]

    assert {source["id"] for source in siblings} >= {"statistik_at.prices", "statistik_at.population", "statistik_at.housing", "statistik_at.trade"}
    own_refs = {table["ref"] for table in _tables().values()}
    for sibling in siblings:
        assert sibling["discovery"]["namespace"] != NAMESPACE
        assert not own_refs & {table["ref"] for table in sibling["tables"]}


def test_statistik_at_justice_tables_are_table_first() -> None:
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
        assert "Overlap:" in warnings
        assert "rewritten in place" in warnings


def test_statistik_at_justice_row_estimates_match_the_cube_shapes() -> None:
    tables = _tables()
    # 14 years 2012-2025 x 20 court areas / 2 law groups / 1 national row; 117 sparse cohort rows.
    assert tables["offences_by_court_district"]["rows_estimate"] == 14 * 20
    assert tables["offences_by_law"]["rows_estimate"] == 14 * 2
    assert tables["persons_convicted"]["rows_estimate"] == 14
    assert tables["reconvictions"]["rows_estimate"] == 117


def test_statistik_at_justice_validation_pairs_match() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        select, where, order_by, order_by_list, limit = VALIDATION_FILTERS[table_id]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by_list
        assert validation["limit"] == limit
        assert f"'{DATA_BASE}{DATASETS[table_id]}.csv'" in validation["direct_sql"]
        if table_id in CODE_LISTS:
            assert f"'{DATA_BASE}{CODE_LISTS[table_id]}.csv'" in validation["direct_sql"]
            assert "all_varchar = true" in validation["direct_sql"]
        assert "delim = ';', header = true" in validation["direct_sql"]
        assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;")
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert f"SELECT {select}" in sql
            assert where in sql
            assert order_by in sql
            assert f"LIMIT {limit}" in sql


def test_statistik_at_justice_direct_sql_types_codes_as_text_and_counts_as_bigint() -> None:
    tables = _tables()
    for table_id, headers in SOURCE_HEADERS.items():
        direct_sql = tables[table_id]["validations"][0]["direct_sql"]
        for header in headers:
            duck_type = "VARCHAR" if header.startswith("C-") else "BIGINT"
            assert f"'{header}': '{duck_type}'" in direct_sql, (table_id, header)
        assert "TRY_CAST(replace(d.\"C-A10-0\", 'A10-', '') AS INTEGER) AS year" in direct_sql


def test_statistik_at_justice_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql
    assert "';'" not in discover_sql

    rows = _discovery_rows()
    assert list(rows) == list(DATASETS)
    for table_id, (name, reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert f"'{DATA_BASE}{DATASETS[table_id]}.csv'" in path
        if table_id in CODE_LISTS:
            assert f"'{DATA_BASE}{CODE_LISTS[table_id]}.csv'" in path
        assert "delim = chr(59), header = true, columns = {" in path
        for column in COLUMNS[table_id]:
            assert f" AS {column}" in path, (table_id, column)
        # Every remote read is the portal's own https host.
        assert all(url.startswith(DATA_BASE) for url in re.findall(r"read_csv\('([^']+)'", path))


def test_statistik_at_court_district_facade_derives_level_and_parent_olg(tmp_path: Path) -> None:
    data = tmp_path / "OGD_krimi001_KRIMI_1.csv"
    data.write_bytes(
        (
            "C-A10-0;C-KRIMEA9-0;F-KRIM-1\r\n"
            "A10-2012;KRIMEA9-1;14383\r\n"
            "A10-2025;KRIMEA9-1;11736\r\n"
            "A10-2025;KRIMEA9-12;4893\r\n"
            "A10-2025;KRIMEA9-15;3626\r\n"
            "A10-2025;KRIMJ93-1;19184\r\n"
            "A10-2025;KRIMJ93-4;6686\r\n"
            "A10-2025;KRIMEA9-99;7\r\n"
        ).encode("utf-8")
    )
    code_list = tmp_path / "OGD_krimi001_KRIMI_1_C-KRIMEA9-0.csv"
    code_list.write_bytes(
        (
            DISTRICT_LIST_HEADER
            + "KRIMEA9-1;LG für Strafsachen Wien;KRIMJ93-1;Regional court district of Vienna;;;;;;\r\n"
            + "KRIMEA9-12;LG für Strafsachen Graz;KRIMJ93-3;Regional court district of Graz;;;;;;\r\n"
            + "KRIMEA9-15;LG Innsbruck;KRIMJ93-4;Regional court district of Innsbruck;;;;;;\r\n"
            + "KRIMEA9-0;Nicht klassifizierbar <0>;KRIMJ93-0;Not classifiable <0> ;;;;;;\r\n"
            + "KRIMJ93-1;OLG Wien;;Vienna;;;;;;\r\n"
            + "KRIMJ93-3;OLG Graz;;Graz;;;;;;\r\n"
            + "KRIMJ93-4;OLG Innsbruck;;Innsbruck;;;;;;\r\n"
        ).encode("utf-8")
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('offences_by_court_district', data, code_list)}) "
        "ORDER BY year, level, TRY_CAST(court_district_code AS INTEGER)"
    )

    assert [d[0] for d in result.description] == COLUMNS["offences_by_court_district"]
    assert [d[1] for d in result.description] == ["INTEGER"] + ["VARCHAR"] * 6 + ["BIGINT"]
    assert result.fetchall() == [
        (2012, "landesgericht", "1", "LG für Strafsachen Wien", "Regional court district of Vienna", "1", "OLG Wien", 14383),
        (2025, "landesgericht", "1", "LG für Strafsachen Wien", "Regional court district of Vienna", "1", "OLG Wien", 11736),
        (2025, "landesgericht", "12", "LG für Strafsachen Graz", "Regional court district of Graz", "3", "OLG Graz", 4893),
        (2025, "landesgericht", "15", "LG Innsbruck", "Regional court district of Innsbruck", "4", "OLG Innsbruck", 3626),
        # An unknown district code survives the LEFT JOIN with NULL labels and no parent.
        (2025, "landesgericht", "99", None, None, None, None, 7),
        # OLG rows are their own parent (the code list leaves FK empty for them).
        (2025, "oberlandesgericht", "1", "OLG Wien", "Vienna", "1", "OLG Wien", 19184),
        (2025, "oberlandesgericht", "4", "OLG Innsbruck", "Innsbruck", "4", "OLG Innsbruck", 6686),
    ]


def test_statistik_at_law_and_persons_facades_strip_prefixes(tmp_path: Path) -> None:
    law = tmp_path / "OGD_krimi001_KRIMI_2.csv"
    law.write_bytes(
        (
            "C-A10-0;C-KRIM10-0;F-KRIM-1\r\n"
            "A10-2012;KRIM10-1;44641\r\n"
            "A10-2012;KRIM10-2;8983\r\n"
            "A10-2025;KRIM10-1;37859\r\n"
            "A10-2025;KRIM10-2;7647\r\n"
        ).encode("utf-8")
    )
    law_list = tmp_path / "OGD_krimi001_KRIMI_2_C-KRIM10-0.csv"
    law_list.write_bytes(
        (
            PLAIN_LIST_HEADER
            + "KRIM10-1;Strafgesetzbuch;;Strafgesetzbuch (Criminal Code);;;;;;\r\n"
            + "KRIM10-2;Nebenstrafgesetze;;Nebenstrafgesetze (Supplementary criminal laws);;;;;;\r\n"
        ).encode("utf-8")
    )
    persons = tmp_path / "OGD_krimi003_KRIMI_VSP_1.csv"
    persons.write_bytes(
        (
            "C-A10-0;F-KRIM-1\r\n"
            "A10-2012;32285\r\n"
            "A10-2020;23716\r\n"
            "A10-2025;25195\r\n"
        ).encode("utf-8")
    )
    con = duckdb.connect()

    result = con.execute(f"SELECT * FROM ({_local_facade_sql('offences_by_law', law, law_list)}) ORDER BY year, law_group_code")
    assert [d[0] for d in result.description] == COLUMNS["offences_by_law"]
    assert [d[1] for d in result.description] == ["INTEGER", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT"]
    assert result.fetchall() == [
        (2012, "1", "Strafgesetzbuch", "Strafgesetzbuch (Criminal Code)", 44641),
        (2012, "2", "Nebenstrafgesetze", "Nebenstrafgesetze (Supplementary criminal laws)", 8983),
        (2025, "1", "Strafgesetzbuch", "Strafgesetzbuch (Criminal Code)", 37859),
        (2025, "2", "Nebenstrafgesetze", "Nebenstrafgesetze (Supplementary criminal laws)", 7647),
    ]

    result = con.execute(f"SELECT * FROM ({_local_facade_sql('persons_convicted', persons)}) ORDER BY year")
    assert [d[0] for d in result.description] == COLUMNS["persons_convicted"]
    assert [d[1] for d in result.description] == ["INTEGER", "BIGINT"]
    assert result.fetchall() == [(2012, 32285), (2020, 23716), (2025, 25195)]


def test_statistik_at_reconvictions_facade_counts_from_zero_and_keeps_sparse_rows(tmp_path: Path) -> None:
    data = tmp_path / "OGD_krimi002_KRIMI_WVS_1.csv"
    data.write_bytes(
        (
            "C-A10-0;C-WV57-0;F-KRIM-1\r\n"
            "A10-2025;WV57-1;15464\r\n"
            "A10-2025;WV57-2;4452\r\n"
            "A10-2025;WV57-3;1708\r\n"
            "A10-2025;WV57-8;1\r\n"
            "A10-2012;WV57-12;3\r\n"
        ).encode("utf-8")
    )
    code_list = tmp_path / "OGD_krimi002_KRIMI_WVS_1_C-WV57-0.csv"
    code_list.write_bytes(
        (
            PLAIN_LIST_HEADER
            + "WV57-1;Keine Wiederverurteilung;;No reconviction;;;;;;\r\n"
            + "WV57-2;1 Wiederverurteilung;;1 reconviction;;;;;;\r\n"
            + "WV57-3;2 Wiederverurteilungen;;2 reconvictions;;;;;;\r\n"
            + "WV57-8;7 Wiederverurteilungen;;7 reconvictions;;;;;;\r\n"
            + "WV57-12;11 und mehr Wiederverurteilungen;;11 plus reconvictions;;;;;;\r\n"
        ).encode("utf-8")
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql('reconvictions', data, code_list)}) ORDER BY year, reconvictions"
    )

    assert [d[0] for d in result.description] == COLUMNS["reconvictions"]
    assert [d[1] for d in result.description] == ["INTEGER", "INTEGER", "VARCHAR", "BIGINT"]
    rows = result.fetchall()
    assert rows == [
        (2012, 11, "11 plus reconvictions", 3),
        (2025, 0, "No reconviction", 15464),
        (2025, 1, "1 reconviction", 4452),
        (2025, 2, "2 reconvictions", 1708),
        (2025, 7, "7 reconvictions", 1),
    ]
    # The documented rate formula: reconvicted share of the 2025 cohort.
    cohort = [row for row in rows if row[0] == 2025]
    total = sum(row[3] for row in cohort)
    reconvicted = sum(row[3] for row in cohort if row[1] > 0)
    assert total == 21625 and reconvicted == 6161


def test_statistik_at_justice_hints_explain_units_levels_and_cohorts() -> None:
    tables = _tables()

    district = tables["offences_by_court_district"]
    assert "'landesgericht'" in district["columns_hint"]["level"]
    assert "'oberlandesgericht'" in district["columns_hint"]["level"]
    assert "(level, court_district_code)" in district["columns_hint"]["court_district_code"]
    for name in ("LG für Strafsachen Wien", "LG Feldkirch", "OLG Wien", "OLG Innsbruck"):
        assert name in district["columns_hint"]["court_district"]
    assert "FK" in district["columns_hint"]["olg_code"]
    district_warnings = "\n".join(district["warnings"])
    assert "double-counts" in district_warnings
    assert "offences" in district_warnings and "not convictions" in district_warnings
    assert "not Bundesländer" in district_warnings
    assert "eurostat.crime" in district_warnings
    assert "destatis.justice" in district_warnings

    law = tables["offences_by_law"]
    assert "'1' Strafgesetzbuch" in law["columns_hint"]["law_group_code"]
    assert "'2' Nebenstrafgesetze" in law["columns_hint"]["law_group_code"]
    law_warnings = "\n".join(law["warnings"])
    assert "Only two law groups" in law_warnings
    assert "STATcube" in law_warnings
    assert "column2" in law_warnings

    persons = tables["persons_convicted"]
    assert "counted once" in persons["columns_hint"]["persons_convicted"]
    persons_warnings = "\n".join(persons["warnings"])
    assert "Persons, not convictions or offences" in persons_warnings
    assert "statistik_at.population" in persons_warnings
    assert "2000" in persons_warnings and "diversion" in persons_warnings

    reconvictions = tables["reconvictions"]
    assert "0 = no reconviction" in reconvictions["columns_hint"]["reconvictions"]
    assert "11 = eleven or more" in reconvictions["columns_hint"]["reconvictions"]
    assert "four years earlier" in reconvictions["columns_hint"]["year"]
    reconvictions_warnings = "\n".join(reconvictions["warnings"])
    assert "Reconviction rate = sum(persons) FILTER (WHERE reconvictions > 0) / sum(persons)" in reconvictions_warnings
    assert "reporting year, not the base year" in reconvictions_warnings
    assert "missing rows, not zeros" in reconvictions_warnings
