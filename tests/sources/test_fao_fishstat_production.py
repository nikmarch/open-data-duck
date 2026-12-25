from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fao_fishstat.production"
NAMESPACE = "odd.fao_fishstat.latest"
RELEASE = "2026.1.0"
BASE_URL = "zip://https://www.fao.org/fishery/static/Data/"
MEMBERS = {
    "capture_quantity": "Capture_{release}.zip/Capture_Quantity.csv",
    "aquaculture_quantity": "Aquaculture_{release}.zip/Aquaculture_Quantity.csv",
    "species": "Capture_{release}.zip/CL_FI_SPECIES_GROUPS.csv",
    "countries": "Capture_{release}.zip/CL_FI_COUNTRY_GROUPS.csv",
}
CITATIONS = {
    "capture_quantity": ("Global capture production 1950-2024", "capture"),
    "aquaculture_quantity": ("Global aquaculture production 1950-2024", "aquaculture"),
    "species": ("Global capture production 1950-2024", "capture"),
    "countries": ("Global capture production 1950-2024", "capture"),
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


def _discovered() -> dict[str, tuple[str, str]]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def test_fao_fishstat_declares_a_static_latest_release_that_can_be_pinned() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["oceans-marine", "agriculture-food"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(MEMBERS)

    latest = source["release"]["latest"]
    assert latest["source_release"] == RELEASE
    assert f"_{RELEASE}.zip" in latest["url"]
    assert duckdb.connect().execute(latest["resolve_sql"]).fetchall() == [(RELEASE,)]
    assert source["release"]["pinned"]["duckdb_setting"] == "fao_fishstat_release"

    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("oceans-marine", "global")


@pytest.mark.parametrize("table_id", MEMBERS)
def test_fao_fishstat_every_table_states_the_licence_conditions(table_id: str) -> None:
    warnings = _tables()[table_id]["warnings"]
    licence = next(item for item in warnings if item.startswith("Licence:"))
    assert "CC BY 4.0" in licence
    assert "https://www.fao.org/contact-us/terms/db-terms-of-use/en" in licence
    assert "No commercial promotion:" in licence
    assert "No endorsement:" in licence

    dataset, page = CITATIONS[table_id]
    citation = next(item for item in warnings if item.startswith("Required citation"))
    assert (
        f'"FAO. 2026. FishStat: {dataset}. Accessed on [DD Month YYYY]. '
        f'https://www.fao.org/fishery/en/collection/{page}. Licence: CC-BY-4.0."'
    ) in citation


def test_fao_fishstat_discovery_is_safe_and_reads_the_declared_members() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    discovered = _discovered()
    assert list(discovered) == list(MEMBERS)
    for table_id, (reader, path) in discovered.items():
        assert reader == "sql"
        assert f"FROM read_csv('{BASE_URL}{MEMBERS[table_id]}', header = true, all_varchar = true," in path
        assert re.findall(r" AS ([a-z0-9_]+)(?:,| FROM)", path) == list(_tables()[table_id]["columns_hint"])


def test_fao_fishstat_facade_renames_dotted_columns_and_keeps_code_zeros(tmp_path: Path) -> None:
    sample = tmp_path / "capture.csv"
    sample.write_bytes(
        b'"COUNTRY.UN_CODE","SPECIES.ALPHA_3_CODE","AREA.CODE","MEASURE","PERIOD","VALUE","STATUS"\r\n'
        b'"004","FRF","04","Q_tlw",1950,100,"A"\r\n'
        b'"578","COD","21","Q_tlw",2023,850.649,"A"\r\n'
    )
    path = _discovered()["capture_quantity"][1].replace(BASE_URL + MEMBERS["capture_quantity"], str(sample))
    con = duckdb.connect()
    rows = con.execute(path).fetchall()
    assert [column[0] for column in con.description] == list(_tables()["capture_quantity"]["columns_hint"])
    assert rows == [
        ("004", "FRF", "04", "Q_tlw", 1950, 100.0, "A"),
        ("578", "COD", "21", "Q_tlw", 2023, 850.649, "A"),
    ]


@pytest.mark.parametrize("table_id", MEMBERS)
def test_fao_fishstat_validation_pair_compares_the_same_rows(table_id: str) -> None:
    table = _tables()[table_id]
    ref = f"{NAMESPACE}.{table_id}"
    assert table["ref"] == ref
    assert table["rows_estimate"] > 0
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["compare"] == "exact"
    assert validation["source_release"] == RELEASE
    # The direct query is the facade SQL with the release filled in.
    facade_sql = _discovered()[table_id][1].replace("{release}", RELEASE)
    assert facade_sql in " ".join(validation["direct_sql"].split())
    assert f"FROM {ref}\n" in validation["odd_sql"]
    assert validation["direct_sql"].split("WHERE")[1] == validation["odd_sql"].split("WHERE")[1]


def test_fao_fishstat_warns_about_mixed_units_and_yearbook_totals() -> None:
    warnings = " ".join(_tables()["capture_quantity"]["warnings"])
    assert "Always filter or group by measure" in warnings
    assert "yearbook_group_en = 'Aquatic animals (Fish, crustaceans and molluscs, etc.)'" in warnings
