from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "unesco_uis.sdg"
NAMESPACE = "odd.unesco_uis.x202611"
ZIP_URL = "https://download.uis.unesco.org/bdds/202611/SDG.zip"
MEMBERS = {"sdg_data_national": "SDG_DATA_NATIONAL.csv", "sdg_label": "SDG_LABEL.csv"}
COLUMNS = {
    "sdg_data_national": {
        "INDICATOR_ID": "VARCHAR",
        "COUNTRY_ID": "VARCHAR",
        "YEAR": "BIGINT",
        "VALUE": "DOUBLE",
        "MAGNITUDE": "VARCHAR",
        "QUALIFIER": "VARCHAR",
    },
    "sdg_label": {"INDICATOR_ID": "VARCHAR", "INDICATOR_LABEL_EN": "VARCHAR"},
}
BLOCKED_TOKENS = {
    "alter", "attach", "call", "checkpoint", "copy", "create", "delete", "detach", "drop",
    "export", "import", "insert", "install", "load", "pragma", "reset", "set", "update", "vacuum",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovered() -> dict[str, tuple[str, str, dict]]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {name: (reader, path, json.loads(options)) for name, reader, path, _, options in rows}


def test_unesco_uis_declares_the_pinned_release() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["education"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["release"]["latest"]["url"] == ZIP_URL
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(MEMBERS)
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("education", "global")


@pytest.mark.parametrize("table_id", MEMBERS)
def test_unesco_uis_every_table_states_the_licence_conditions(table_id: str) -> None:
    licence = next(item for item in _tables()[table_id]["warnings"] if item.startswith("Licence:"))
    assert "CC BY-SA 4.0" in licence
    assert "CC BY-SA 3.0 IGO" in licence
    assert f'"Source: UNESCO Institute for Statistics (UIS), {ZIP_URL}, <date of extraction>"' in licence
    assert "a derived database that you publish must stay under the same licence" in licence


def test_unesco_uis_discovery_is_safe_and_reads_the_declared_members() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    discovered = _discovered()
    assert list(discovered) == list(MEMBERS)
    for table_id, (reader, path, options) in discovered.items():
        assert reader == "read_csv"
        assert path == f"zip://{ZIP_URL}/{MEMBERS[table_id]}"
        assert options["columns"] == COLUMNS[table_id]
        assert set(_tables()[table_id]["columns_hint"]) == set(COLUMNS[table_id])


def test_unesco_uis_reader_options_turn_quoted_blanks_into_null(tmp_path: Path) -> None:
    sample = tmp_path / "national.csv"
    sample.write_bytes(
        b"INDICATOR_ID,COUNTRY_ID,YEAR,VALUE,MAGNITUDE,QUALIFIER\r\n"
        b'"CR.1","KEN",2019,80.5,"",""\r\n'
        b'"CR.1","KEN",2020,0,"NA","NAT_EST"\r\n'
        b'"CR.1","KEN",2021,,"LOWREL",""\r\n'
    )
    options = _discovered()["sdg_data_national"][2]
    rows = duckdb.connect().read_csv(
        str(sample),
        header=options["header"],
        delimiter=options["delim"],
        quotechar=options["quote"],
        escapechar=options["escape"],
        columns=options["columns"],
    ).fetchall()
    assert rows == [
        ("CR.1", "KEN", 2019, 80.5, None, None),
        ("CR.1", "KEN", 2020, 0.0, "NA", "NAT_EST"),
        ("CR.1", "KEN", 2021, None, "LOWREL", None),
    ]


@pytest.mark.parametrize("table_id", MEMBERS)
def test_unesco_uis_validation_pair_compares_the_same_rows(table_id: str) -> None:
    table = _tables()[table_id]
    ref = f"{NAMESPACE}.{table_id}"
    assert table["ref"] == ref
    assert table["rows_estimate"] > 0
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["compare"] == "exact"
    assert validation["source_release"] == "202611"
    assert f"'zip://{ZIP_URL}/{MEMBERS[table_id]}'" in validation["direct_sql"]
    assert f"FROM {ref}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_unesco_uis_warns_about_false_zeros() -> None:
    warnings = " ".join(_tables()["sdg_data_national"]["warnings"])
    assert "MAGNITUDE IS DISTINCT FROM 'NA'" in warnings
    assert "Always filter INDICATOR_ID" in warnings
