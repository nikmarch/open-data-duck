from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "sdes.sitadel.housing"
NAMESPACE = "odd.sdes.latest"
API = "https://data.statistiques.developpement-durable.gouv.fr/dido/api/v1"
DATASET_URL = f"{API}/datasets/6513ee3a3b05e5cd969c270f"
DEPARTEMENT_RID = "a0ae7112-5184-4ad7-842d-87b09fd27df1"
COMMUNE_RID = "9c90a880-4ba0-49b4-b99d-d7dd6c810dd0"
CSV_OPTIONS = "withColumnName=true&withColumnDescription=false&withColumnUnit=false"
# table id -> (DiDo file, server-side filter of the facade)
TABLES = {
    "departement_annual": (DEPARTEMENT_RID, ""),
    "commune_annual_since_2020": (COMMUNE_RID, "&ANNEE=gte:2020"),
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _resolve(tmp_path: Path, files: dict[str, dict[str, str]]) -> list[tuple]:
    """Run resolve_sql against a local copy of the dataset JSON: file id -> {release: publication time}."""
    document = {
        "title": "Logements",
        "datafiles": [
            {"rid": rid, "millesimes": [{"millesime": m, "date_diffusion": at, "rows": 1} for m, at in releases.items()]}
            for rid, releases in files.items()
        ],
    }
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    sql = _source()["release"]["latest"]["resolve_sql"]
    assert DATASET_URL in sql
    return duckdb.connect().execute(sql.replace(DATASET_URL, str(path))).fetchall()


def test_sdes_sitadel_is_an_open_licence_source_read_whole() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence/"
    assert "Licence Ouverte" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # The dataset JSON has a view counter: its ETag changes on every request.
    assert source["discovery"]["force_download"] is True
    assert source["release"]["pinned"]["duckdb_setting"] == "sdes_sitadel_release"
    assert list(_tables()) == list(TABLES)


def test_sdes_sitadel_latest_skips_releases_that_are_not_public_yet(tmp_path: Path) -> None:
    past, future = "2026-11-27T07:45:00.000Z", "2999-12-30T07:45:00.000Z"
    releases = {"2999-12": future, "2026-11": past, "2026-10": past}
    assert _resolve(tmp_path, {DEPARTEMENT_RID: releases, COMMUNE_RID: releases}) == [("2026-11",)]


def test_sdes_sitadel_latest_needs_both_files(tmp_path: Path) -> None:
    past = "2026-10-27T07:45:00.000Z"
    files = {
        DEPARTEMENT_RID: {"2026-11": past, "2026-10": past},
        COMMUNE_RID: {"2026-10": past},
        "another-file": {"2026-11": past},
    }
    assert _resolve(tmp_path, files) == [("2026-10",)]


def test_sdes_sitadel_facades_read_the_resolved_release() -> None:
    sql = _source()["discovery"]["discover_sql"].replace("{release}", "2026-11")
    assert ";" not in sql.rstrip().rstrip(";")
    rows = duckdb.connect().execute(sql).fetchall()
    assert [name for name, _, _ in rows] == list(TABLES)
    for name, reader, path in rows:
        rid, row_filter = TABLES[name]
        assert reader == "sql"
        assert f"'{API}/datafiles/{rid}/csv?millesime=2026-11&{CSV_OPTIONS}{row_filter}'" in path
        columns = json.loads(path.split("columns = ", 1)[1].rstrip(")").replace("'", '"'))
        assert list(columns) == list(_tables()[name]["columns_hint"])
        text = {"DEPARTEMENT_CODE", "DEPARTEMENT_LIBELLE", "COMM", "TYPE_LGT"}
        assert {column for column, type_ in columns.items() if type_ == "VARCHAR"} == text & set(columns)


def test_sdes_sitadel_validations_do_not_pin_a_release() -> None:
    # SDES deletes old releases, so a fixed month would break the pair within weeks.
    for table_id, (rid, _) in TABLES.items():
        table = _tables()[table_id]
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        (validation,) = table["validations"]
        assert validation["source_release_floats"] is True
        assert "2026-" not in validation["direct_sql"] + validation["odd_sql"]
        assert f"/datafiles/{rid}/csv?millesime=' || max(m.millesime)" in validation["direct_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]


def test_sdes_sitadel_warnings_cover_the_pitfalls() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "'Tous Logements' is the total" in text
        assert "not estimates" in text
        assert "NULL for all rows of the newest year" in text
    assert "starts in 2020" in warnings["commune_annual_since_2020"]
    assert "Paris and Lyon are in the table twice" in warnings["commune_annual_since_2020"]
