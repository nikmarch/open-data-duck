from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.peacemakers-at-risk"
NAMESPACE = "odd.ucdp_par.x1_0"
CSV_URL = "https://ucdp.uu.se/downloads/par/par.csv"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    [row] = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def test_ucdp_par_is_a_pinned_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 1.0-2016" in source["attribution"]
    assert "10.1177/0022343317735882" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert source["discovery"]["namespace"] == NAMESPACE


def test_ucdp_par_validation_pair_reads_the_same_file_and_types_as_the_facade() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    name, reader, path, layer, reader_options = _discovery_row()
    columns = json.loads(reader_options)["columns"]

    assert (name, reader, path, layer) == ("events", "read_csv", CSV_URL, None)
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.events"
    assert validation["compare"] == "exact"
    assert f"'{CSV_URL}'" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert list(table["columns_hint"]) == list(columns)
    assert len(columns) == 41
    for column, column_type in columns.items():
        assert f"'{column}': '{column_type}'" in validation["direct_sql"]


def test_ucdp_par_reader_handles_multiline_sources_and_two_operations(tmp_path: Path) -> None:
    options = json.loads(_discovery_row()[4])
    columns = options.pop("columns")
    values = {
        "id": "1",
        "source_article": '"First report, 25 March 2008;\nSecond report ""a success"""',
        "side_b": "UNITAF; UNOSOM II",
        "side_b_pko_id": "400034; 400035",
        "date_start": "1993-05-04",
        "deaths_b": "2",
    }
    path = tmp_path / "par.csv"
    path.write_bytes((",".join(columns) + "\r\n" + ",".join(values.get(c, "") for c in columns) + "\r\n").encode())

    result = duckdb.connect().read_csv(
        str(path),
        header=options["header"],
        sep=options["delim"],
        quotechar=options["quote"],
        escapechar=options["escape"],
        columns=columns,
    )
    [row] = [dict(zip(result.columns, values)) for values in result.fetchall()]

    assert row["source_article"] == 'First report, 25 March 2008;\nSecond report "a success"'
    assert row["side_b_pko_id"] == "400034; 400035"
    assert row["date_start"].isoformat() == "1993-05-04"
    assert (row["deaths_b"], row["ged50_corresp_id"]) == (2, None)


def test_ucdp_par_warns_about_traps() -> None:
    [table] = _source()["tables"]
    warnings = "\n".join(table["warnings"])
    for trap in (
        "deaths_b + injury_non_lethal + kidnap_non_lethal > 0",
        "Use deaths_b for peacekeeper deaths",
        "0/1 flags",
        "code_status = 'Clear'",
        "ucdp.ged",
        "LIKE '%AMISOM%'",
        "id 673",
        "Sub-Saharan Africa only",
        "South Sudan",
        "where_prec above 3",
    ):
        assert trap in warnings
