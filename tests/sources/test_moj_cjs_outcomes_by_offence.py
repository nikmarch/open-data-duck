from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "moj.cjs.outcomes_by_offence"
NAMESPACE = "odd.moj_cjs.latest"
ZIP_URL = "https://assets.publishing.service.gov.uk/media/6acdf3acec9d3aba1e013c9f/outcomes-by-offence-csvs.zip"
ARCHIVE = f"zip://{ZIP_URL}/"
LICENSE_URL = "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
DIMENSIONS = {
    "year_ending_june": "VARCHAR",
    "quarter": "VARCHAR",
    "month": "VARCHAR",
    "defendant_type": "VARCHAR",
    "sex": "VARCHAR",
    "age_group": "VARCHAR",
    "age_range": "VARCHAR",
    "ethnicity": "VARCHAR",
    "detailed_ethnicity": "VARCHAR",
    "police_force_area": "VARCHAR",
    "offence_type": "VARCHAR",
    "offence_group": "VARCHAR",
    "offence": "VARCHAR",
    "ho_offence_code": "VARCHAR",
}
TABLES = {
    "prosecutions_convictions": {
        "member": "pros_conv_sent_obo_new.csv",
        "columns": {
            **DIMENSIONS,
            "motoring_offence_flag": "VARCHAR",
            "proceeded_against": "BIGINT",
            "convicted": "BIGINT",
            "sentenced": "BIGINT",
        },
        "rows": 4167436,
        "order_by": ["year_ending_june", "police_force_area", "offence_group"],
    },
    "sentence_outcomes": {
        "member": "sentence_outcomes_obo_new.csv",
        "columns": {
            **DIMENSIONS,
            "sentence_outcome": "VARCHAR",
            "detailed_sentence_outcome": "VARCHAR",
            "custodial_sentence_length": "VARCHAR",
            "fine_amount": "VARCHAR",
            "driving_disposal_type": "VARCHAR",
            "period_of_driving_disqualification": "VARCHAR",
            "motoring_offence_flag": "VARCHAR",
            "sentenced": "BIGINT",
            "custody_rate_filter": "BIGINT",
            "acsl_filter": "BIGINT",
            "acsl_months": "DOUBLE",
            "avg_fine_filter_persons": "BIGINT",
            "avg_fine_filter_companies": "BIGINT",
            "fine_amount_persons": "DOUBLE",
            "fine_amount_companies": "DOUBLE",
        },
        "rows": 5431118,
        "order_by": ["year_ending_june", "police_force_area", "sentence_outcome"],
    },
}
# Upstream header of pros_conv_sent_obo_new.csv as published by MoJ (18 columns).
PCS_HEADER = (
    '"Year ending June","Quarter","Month","Defendant Type","Sex","Age Group","Age Range","Ethnicity","Detailed Ethnicity",'
    '"Police Force Area","Offence Type","Offence Group","Offence","HO Offence Code","Motoring Offence Flag",'
    '"Proceeded against","Convicted","Sentenced"\n'
)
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


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def test_moj_cjs_is_a_keyless_ogl_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Ministry of Justice (UK Government), Criminal Justice System Statistics Quarterly")
    # Same OGL v3 terms already accepted for homeoffice.crime_outcomes and police_uk.street_crimes.
    assert source["license_url"] == LICENSE_URL
    assert source["attribution"].startswith("Source: Ministry of Justice, Criminal Justice System Statistics Quarterly: June 2026")
    assert "Open Government Licence v3.0" in source["attribution"]
    assert "criminal-justice-statistics-quarterly-june-2026" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]}
    assert "auth" not in source
    assert source["release"]["latest"] == {"method": "static-zip-member", "url": ZIP_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(TABLES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_moj_cjs_does_not_collide_with_other_england_and_wales_crime_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    by_id = {source["id"]: source for source in registry["sources"]}

    assert {"homeoffice.crime_outcomes", "police_uk.street_crimes"} <= set(by_id)
    assert not [source_id for source_id in by_id if source_id.startswith("moj.") and source_id != SOURCE_ID]
    refs = {table["ref"] for table in _tables().values()}
    for source_id, sibling in by_id.items():
        if source_id == SOURCE_ID:
            continue
        assert sibling.get("discovery", {}).get("namespace") != NAMESPACE, source_id
        assert not refs & {table.get("ref") for table in sibling["tables"]}, source_id
    # The court stage points users back to the police stage on the same HO offence codes.
    assert "odd.homeoffice_crime_outcomes.latest.outcomes" in "\n".join(_tables()["prosecutions_convictions"]["warnings"])


def test_moj_cjs_tables_are_table_first() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert list(table["columns_hint"]) == list(expected["columns"])
        assert table["rows_estimate"] == expected["rows"]
        assert table["rows_basis"] == "full"
        assert table["rows_as_of"] == "2026-12-23"
        assert expected["member"] in table["description"]
        assert "One row is" in table["description"]
        assert table["ask_for"]
        warnings = "\n".join(table["warnings"])
        assert "Smoke sample on 2026-12-23" in warnings
        assert f"Reader: read_csv over {ARCHIVE}{expected['member']}" in warnings
        assert "years ending June" in warnings
        assert "pinned to the June 2026 release" in warnings
        assert "zipfs availability" in warnings


def test_moj_cjs_warns_about_scan_size_quoting_and_averages() -> None:
    tables = _tables()
    prosecutions = "\n".join(tables["prosecutions_convictions"]["warnings"])
    assert "1.61 GB" in prosecutions
    assert "doubled double-quotes" in prosecutions
    assert "line 11,277" in prosecutions
    assert "not a conviction rate" in prosecutions
    assert "principal-offence basis" in prosecutions
    assert "Outcomes_by_Offence_2010_2016.zip" in prosecutions
    assert "compensation_obo_new.csv" in prosecutions
    assert "'01: Violence against the person'" in tables["prosecutions_convictions"]["columns_hint"]["offence_group"]
    assert "'Metropolitan'" in tables["prosecutions_convictions"]["columns_hint"]["police_force_area"]

    sentences = "\n".join(tables["sentence_outcomes"]["warnings"])
    assert "3.07 GB" in sentences
    assert "ACSL = sum(acsl_months) / sum(acsl_filter)" in sentences
    assert "custody rate = sum(custody_rate_filter) / sum(sentenced)" in sentences
    assert "average fine = sum(fine_amount_persons) / sum(avg_fine_filter_persons)" in sentences
    assert "Never average acsl_months" in sentences
    assert "'N/A' or 'Not applicable' text, not NULL" in sentences
    hints = tables["sentence_outcomes"]["columns_hint"]
    assert "'06: Immediate Custody'" in hints["sentence_outcome"]
    assert "'24: Custody - Life'" in hints["custodial_sentence_length"]
    assert "two spaces after the colon" in hints["fine_amount"]
    assert "row-level sum, not an average" in hints["acsl_months"]


def test_moj_cjs_validation_pairs_match_their_tables() -> None:
    for table_id, table in _tables().items():
        expected = TABLES[table_id]
        [validation] = table["validations"]

        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release"] == "June 2026"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected["order_by"]
        assert validation["limit"] == 10
        direct_sql = validation["direct_sql"]
        assert direct_sql.startswith("INSTALL httpfs; LOAD httpfs;\nINSTALL zipfs FROM community; LOAD zipfs;")
        assert f"read_csv('{ARCHIVE}{expected['member']}'" in direct_sql
        assert "header = true, quote = '\"', escape = '\"'" in direct_sql
        for column, column_type in expected["columns"].items():
            assert f"'{column}': '{column_type}'" in direct_sql, (table_id, column)
        odd_sql = validation["odd_sql"]
        assert f"FROM {table['ref']}" in odd_sql
        assert "read_csv" not in odd_sql
        assert "zipfs" not in odd_sql
        assert "httpfs" not in odd_sql
        for sql in (direct_sql, odd_sql):
            assert "police_force_area = 'Cheshire'" in sql
            assert "'Year ending June 2026'" in sql
            assert f"ORDER BY {', '.join(expected['order_by'])}" in sql
            assert sql.rstrip().endswith("LIMIT 10;")


def test_moj_cjs_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    assert discover_sql.count("AS path") == len(TABLES)

    rows = _discovery_rows()
    assert list(rows) == list(TABLES)
    for table_id, expected in TABLES.items():
        name, reader, path, layer, reader_options = rows[table_id]
        assert reader == "read_csv"
        assert path == f"{ARCHIVE}{expected['member']}"
        assert layer is None
        options = json.loads(reader_options)
        assert options["header"] is True
        # Doubled double-quotes in offence titles break the sniffer's empty auto-detected escape.
        assert options["quote"] == '"'
        assert options["escape"] == '"'
        assert options["columns"] == expected["columns"]


def _facade_options(table_id: str) -> str:
    options = json.loads(_discovery_rows()[table_id][4])
    columns = ", ".join(f"'{column}': '{column_type}'" for column, column_type in options["columns"].items())
    return f"header = {str(options['header']).lower()}, quote = '{options['quote']}', escape = '{options['escape']}', columns = {{{columns}}}"


def test_moj_cjs_prosecutions_reader_options_survive_doubled_quotes_in_offence_titles(tmp_path: Path) -> None:
    csv_path = tmp_path / "pros_conv_sent_obo_new.csv"
    csv_path.write_text(
        PCS_HEADER
        + '"Year ending June 2026","04: Apr-Jun","12: June","01: Person","02: Male","03: Adults","08: 30 to 39 (2017 onwards)","04: White","13: White British",'
        '"Cheshire","02: Triable either way","01: Violence against the person","8F Wound / inflict grievous bodily harm without intent",'
        '"00801 - Wound / inflict grievous bodily harm without intent","Non-motoring Offence","3","2","2"\n'
        '"Year ending June 2017","03: Jan-Mar","07: January","01: Person","02: Male","03: Adults","10: 50 to 59 (2017 onwards)","06: Unknown","19: Unknown",'
        '"Metropolitan","03: Summary non-motoring","11: Summary non-motoring","195 Town & Country Planning Act 1990 - Summary offences",'
        '"19573 - Failure to comply with ""breach of condition"" notice","Non-motoring Offence","1","1","1"\n',
        encoding="utf-8",
    )

    result = duckdb.connect().execute(
        f"SELECT * FROM read_csv('{csv_path.as_posix()}', {_facade_options('prosecutions_convictions')}) ORDER BY year_ending_june"
    )

    assert [d[0] for d in result.description] == list(TABLES["prosecutions_convictions"]["columns"])
    assert [d[1] for d in result.description] == list(TABLES["prosecutions_convictions"]["columns"].values())
    rows = result.fetchall()
    assert len(rows) == 2
    assert rows[0][13] == '19573 - Failure to comply with "breach of condition" notice'
    assert rows[0][15:] == (1, 1, 1)
    assert rows[1][9] == "Cheshire"
    assert rows[1][15:] == (3, 2, 2)
