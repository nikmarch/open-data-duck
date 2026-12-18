from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "tulli.uljas"
NAMESPACE = "odd.tulli_uljas.latest"
BLOB_BASE = "https://stttcglb01uljas001.blob.core.windows.net/uljas/"
CN_BASE = BLOB_BASE + "Database/01%20Ulkomaankauppatilastot/01%20CN/"
CODESET_BASE = BLOB_BASE + "KOODISTOT/"
TRADE_COLUMNS = {
    "period": "VARCHAR",
    "flow": "VARCHAR",
    "cn": "VARCHAR",
    "country": "VARCHAR",
    "value_eur": "VARCHAR",
    "quantity": "VARCHAR",
    "supp_quantity": "VARCHAR",
    "cum_value_eur": "VARCHAR",
    "cum_quantity": "VARCHAR",
    "cum_supp_quantity": "VARCHAR",
    "quantity_unit_code": "VARCHAR",
    "supp_unit_code": "VARCHAR",
}
LABEL_COLUMNS = {
    "cn": "VARCHAR",
    "level": "VARCHAR",
    "valid_from": "VARCHAR",
    "valid_to": "VARCHAR",
    "name_fi": "VARCHAR",
    "name_sv": "VARCHAR",
    "name_en": "VARCHAR",
}
UNIT_NAMES = ["unit", "name_fi", "name_sv", "name_en", "unit_code"]
TRADE_TABLES = {
    "cn_monthly_2022": ("ULJASCN2022.csv", "2212"),
    "cn_monthly_2023": ("ULJASCN2023.csv", "2312"),
    "cn_monthly_2024": ("ULJASCN2024.csv", "2412"),
    "cn_monthly_2025": ("ULJASCN2025.csv", "2512"),
    # The open year carries an MDE infix and its last month moves, so pin January.
    "cn_monthly_2026": ("ULJASCNMDE2026.csv", "2601"),
}
ALL_TABLES = [*TRADE_TABLES, "cn_labels", "quantity_units"]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_tulli_uljas_is_a_keyless_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Finnish Customs" in source["authority"]
    assert "Uljas" in source["authority"]
    assert source["attribution"] == "Source: Finnish Customs (Tulli), Uljas international trade statistics, CC BY 4.0"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CN_BASE + "ULJASCN2025.csv"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ALL_TABLES
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_tulli_uljas_urls_keep_percent_encoded_spaces() -> None:
    source = _source()
    for table in source["tables"]:
        [validation] = table["validations"]
        match = re.search(r"'(https://[^']+)'", validation["direct_sql"])
        assert match is not None
        url = match.group(1)
        assert " " not in url
        assert url.startswith(BLOB_BASE)
        if table["id"].startswith("cn_monthly_"):
            assert url.startswith(CN_BASE)
            assert "01%20Ulkomaankauppatilastot/01%20CN" in url
    assert "01%20Ulkomaankauppatilastot/01%20CN" in source["discovery"]["discover_sql"]


def test_tulli_uljas_trade_validation_pairs_match() -> None:
    for table_id, (filename, period) in TRADE_TABLES.items():
        table = _table(table_id)
        [validation] = table["validations"]
        expected_where = (
            f"WHERE period = '{period}' AND cn = '00 - 99' AND country IN ('DE', 'SE') AND flow IN ('1', '2')"
        )

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["country", "flow"]
        assert validation["limit"] == 4
        assert f"'{CN_BASE}{filename}'" in validation["direct_sql"]
        assert "delim = ';', header = false" in validation["direct_sql"]
        for column, duck_type in TRADE_COLUMNS.items():
            assert f"'{column}': '{duck_type}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        for sql_field in ("direct_sql", "odd_sql"):
            sql = validation[sql_field]
            assert "TRY_CAST(value_eur AS BIGINT) AS value_eur" in sql
            assert expected_where in sql
            assert "ORDER BY country, flow" in sql
            assert "LIMIT 4" in sql


def test_tulli_uljas_codeset_validation_pairs_match() -> None:
    labels = _table("cn_labels")
    [validation] = labels["validations"]
    assert labels["ref"] == f"{NAMESPACE}.cn_labels"
    assert validation["id"] == labels["ref"]
    assert f"'{CODESET_BASE}CNnimike.csv'" in validation["direct_sql"]
    assert "delim = '£'" in validation["direct_sql"]
    for column, duck_type in LABEL_COLUMNS.items():
        assert f"'{column}': '{duck_type}'" in validation["direct_sql"]
    assert validation["order_by"] == ["cn"] and validation["limit"] == 3
    for sql_field in ("direct_sql", "odd_sql"):
        assert "WHERE cn IN ('00 - 99', '87', '8703')" in validation[sql_field]
    assert f"FROM {labels['ref']}" in validation["odd_sql"]

    units = _table("quantity_units")
    [validation] = units["validations"]
    assert units["ref"] == f"{NAMESPACE}.quantity_units"
    assert validation["id"] == units["ref"]
    assert f"'{CODESET_BASE}CNyksikot_nimi_jarj.csv'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert f"names = {UNIT_NAMES!r}".replace('"', "'") in validation["direct_sql"]
    assert validation["order_by"] == ["unit_code"] and validation["limit"] == 3
    for sql_field in ("direct_sql", "odd_sql"):
        assert "WHERE unit_code IN ('1', '26', '33')" in validation[sql_field]
    assert f"FROM {units['ref']}" in validation["odd_sql"]


def test_tulli_uljas_discovery_rows_are_safe_and_typed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    # Native validation rejects any semicolon, so the CSV delimiter is chr(59).
    assert discover_sql.count(";") == 1
    assert "chr(59)" in discover_sql

    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert [row[0] for row in rows] == ALL_TABLES
    by_name = {row[0]: row for row in rows}
    for table_id, (filename, _) in TRADE_TABLES.items():
        name, reader, path, layer, reader_options = by_name[table_id]
        assert (reader, path, layer) == ("read_csv", CN_BASE + filename, None)
        assert json.loads(reader_options) == {"delim": ";", "header": False, "columns": TRADE_COLUMNS}
    name, reader, path, layer, reader_options = by_name["cn_labels"]
    assert (reader, path, layer) == ("read_csv", CODESET_BASE + "CNnimike.csv", None)
    assert json.loads(reader_options) == {"delim": "£", "header": False, "columns": LABEL_COLUMNS}
    name, reader, path, layer, reader_options = by_name["quantity_units"]
    assert (reader, path, layer) == ("read_csv", CODESET_BASE + "CNyksikot_nimi_jarj.csv", None)
    assert json.loads(reader_options) == {"delim": ";", "header": False, "all_varchar": True, "names": UNIT_NAMES}


def test_tulli_uljas_trade_reader_options_keep_codes_and_placeholders_as_text(tmp_path: Path) -> None:
    # Headerless semicolon CSV with CRLF endings; '-' = no trade, '...' = confidential,
    # leading zeros in CN codes and the '00 - 99' total must all survive as text.
    csv_path = tmp_path / "ULJASCN2025.csv"
    csv_path.write_bytes(
        (
            "2512;1;00 - 99;AA;6392591875;-;-;75805583529;-;-;-;-\r\n"
            "2512;1;87032110;CZ;1634255;125530;102;20001463;1546545;1258;1;33\r\n"
            "2512;2;87032110;CZ;-;-;-;65525;2085;2;1;33\r\n"
            "2501;1;08051022;ES;1825643;2009617;-;1825643;2009617;-;1;-\r\n"
            "2503;3;01012100;XX;...;...;...;...;...;...;1;33\r\n"
        ).encode()
    )
    rows = duckdb.connect().execute(
        """
        SELECT period, flow, cn, country, value_eur, TRY_CAST(value_eur AS BIGINT), quantity_unit_code, supp_unit_code
        FROM read_csv(?, delim = ';', header = false, columns = ?)
        ORDER BY period, flow, cn
        """,
        [str(csv_path), TRADE_COLUMNS],
    ).fetchall()
    assert rows == [
        ("2501", "1", "08051022", "ES", "1825643", 1825643, "1", "-"),
        ("2503", "3", "01012100", "XX", "...", None, "1", "33"),
        ("2512", "1", "00 - 99", "AA", "6392591875", 6392591875, "-", "-"),
        ("2512", "1", "87032110", "CZ", "1634255", 1634255, "1", "33"),
        ("2512", "2", "87032110", "CZ", "-", None, "1", "33"),
    ]


def test_tulli_uljas_label_reader_options_split_on_pound_sign(tmp_path: Path) -> None:
    csv_path = tmp_path / "CNnimike.csv"
    csv_path.write_bytes(
        (
            "\ufeff00 - 99£9£20020101£20231231£KAIKKI RYHMÄT£ALLA GRUPPER£ALL GROUPS\r\n"
            "01£2£20020101£.£ELÄVÄT ELÄIMET£LEVANDE DJUR£LIVE ANIMALS\r\n"
            "01011010£8£20020101£20111231£Puhdasrotuiset siitoshevoset£Hästar, renrasiga avelsdjur£Pure-bred breeding horses\r\n"
        ).encode("utf-8")
    )
    rows = duckdb.connect().execute(
        "SELECT cn, level, valid_from, valid_to, name_en FROM read_csv(?, delim = '£', header = false, columns = ?) ORDER BY cn",
        [str(csv_path), LABEL_COLUMNS],
    ).fetchall()
    assert rows == [
        ("00 - 99", "9", "20020101", "20231231", "ALL GROUPS"),
        ("01", "2", "20020101", ".", "LIVE ANIMALS"),
        ("01011010", "8", "20020101", "20111231", "Pure-bred breeding horses"),
    ]


def test_tulli_uljas_unit_reader_options_keep_literal_null_text(tmp_path: Path) -> None:
    csv_path = tmp_path / "CNyksikot_nimi_jarj.csv"
    csv_path.write_bytes("NULL;n.a.;n.a.;n.a.;0\r\nKGM;kg;kg;kg;1\r\nNAR;kpl;p/st;p/st;33\r\n".encode())
    rows = duckdb.connect().execute(
        "SELECT unit, name_en, unit_code FROM read_csv(?, delim = ';', header = false, all_varchar = true, names = ?) ORDER BY unit",
        [str(csv_path), UNIT_NAMES],
    ).fetchall()
    assert rows == [("KGM", "kg", "1"), ("NAR", "p/st", "33"), ("NULL", "n.a.", "0")]


def test_tulli_uljas_columns_hint_and_warnings() -> None:
    for table_id in TRADE_TABLES:
        table = _table(table_id)
        assert set(table["columns_hint"]) == set(TRADE_COLUMNS)
        warnings = "\n".join(table["warnings"]).casefold()
        assert "double counts" in warnings
        assert "try_cast" in warnings
        assert "'...'" in warnings
        assert "scans the whole" in warnings
        assert "%20" in warnings
        assert "never sum" in table["columns_hint"]["flow"].casefold()
        assert "leading zeros" in table["columns_hint"]["cn"].casefold()
        assert "confidential" in table["columns_hint"]["value_eur"].casefold()

    current = _table("cn_monthly_2026")
    current_warnings = "\n".join(current["warnings"]).casefold()
    assert "uljascnmde2026.csv" in current_warnings
    assert "twice a month" in current_warnings
    assert "uljascn2026.csv" in current_warnings

    first = _table("cn_monthly_2022")
    assert "eurostat.comext.ds-045409" in "\n".join(first["warnings"])

    labels = _table("cn_labels")
    assert set(labels["columns_hint"]) == set(LABEL_COLUMNS)
    assert "pound sign" in "\n".join(labels["warnings"]).casefold()

    units = _table("quantity_units")
    assert set(units["columns_hint"]) == set(UNIT_NAMES)
    assert "unit_code" in "\n".join(units["warnings"])
