from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cbs.detainees"
NAMESPACE = "odd.cbs.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata/85841NED"
SEXES = ("T001038", "   3000", "   4000", "   9000")
AGES = ("10000  ", "53103  ", "A052643", "53715  ", "80200  ", "99998  ")
DIMENSIONS = ("Misdrijven", "Geslacht", "Leeftijd", "Verblijfstitel", "Strafduur")
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _fact_url(sex: str, age: str) -> str:
    # Codes are space-padded upstream; an unpadded literal matches nothing.
    query = f"$filter=Geslacht eq '{sex}' and Leeftijd eq '{age}'".replace(" ", "%20").replace("'", "%27")
    return f"{BASE_URL}/TypedDataSet?$format=json&{query}"


FACT_URLS = [_fact_url(sex, age) for sex in SEXES for age in AGES]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _records(sql: str) -> list[dict]:
    relation = duckdb.connect().execute(sql)
    columns = [column[0] for column in relation.description]
    return [dict(zip(columns, row)) for row in relation.fetchall()]


def test_cbs_detainees_is_a_cc_by_get_only_odata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY 4.0" in source["attribution"]
    assert "85841NED" in source["attribution"]
    assert "creativecommons.org/licenses/by/4.0" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == ["detainees_30_september", "detainees_codes"]


def test_cbs_detainees_refs_are_unique_in_the_shared_cbs_namespace() -> None:
    refs = [
        table["ref"]
        for source in load_registry(REGISTRY_PATH)["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_cbs_detainees_validation_pairs_use_facades() -> None:
    for table in _tables().values():
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"read_json_auto('{BASE_URL}/" in validation["direct_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "force_download" not in validation["odd_sql"]


def test_cbs_detainees_discovery_is_safe_and_covers_every_sex_and_age() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    paths = _discovery_paths()
    assert list(paths) == ["detainees_30_september", "detainees_codes"]
    # A missing slice would silently drop people; an unfiltered read is HTTP 500.
    assert re.findall(r"'(https://[^']+)'", paths["detainees_30_september"]) == FACT_URLS
    assert re.findall(r"'(https://[^']+)'", paths["detainees_codes"]) == [
        f"{BASE_URL}/{dimension}?$format=json" for dimension in DIMENSIONS
    ]


def test_cbs_detainees_fact_path_flattens_and_trims_fixture(tmp_path: Path) -> None:
    sql = _discovery_paths()["detainees_30_september"]
    for index, url in enumerate(FACT_URLS):
        fixture = tmp_path / f"fact_{index}.json"
        row = {
            "ID": index, "Misdrijven": "A042011", "Geslacht": SEXES[index // len(AGES)],
            "Leeftijd": AGES[index % len(AGES)], "Verblijfstitel": "T001557", "Strafduur": "T001556",
            "Perioden": "2025JJ00" if index == 0 else "2024JJ00",
            "GedetineerdenOp30September_1": None if index == 0 else 1830,
        }
        fixture.write_text(json.dumps({"odata.metadata": "x", "value": [row]}), encoding="utf-8")
        sql = sql.replace(f"'{url}'", f"'{fixture}'")

    records = _records(sql)
    assert len(records) == len(FACT_URLS)
    assert set(records[0]) == set(_tables()["detainees_30_september"]["columns_hint"])
    assert {(r["geslacht"], r["leeftijd"]) for r in records} == {(s.strip(), a.strip()) for s in SEXES for a in AGES}
    # The withheld 2025 offence breakdown stays NULL, not zero.
    assert [(r["misdrijven"], r["gedetineerden"]) for r in records if r["year"] == 2025] == [("A042011", None)]
    assert {r["gedetineerden"] for r in records if r["year"] == 2024} == {1830}


def test_cbs_detainees_codes_path_labels_each_dimension(tmp_path: Path) -> None:
    sql = _discovery_paths()["detainees_codes"]
    for dimension in DIMENSIONS:
        fixture = tmp_path / f"{dimension}.json"
        row = {"Key": "10000  ", "Title": f"{dimension} label", "Description": "", "CategoryGroupID": None}
        fixture.write_text(json.dumps({"odata.metadata": "x", "value": [row]}), encoding="utf-8")
        sql = sql.replace(f"{BASE_URL}/{dimension}?$format=json", str(fixture))

    records = _records(sql)
    assert set(records[0]) == set(_tables()["detainees_codes"]["columns_hint"])
    assert {(r["dimension"], r["code"], r["title"]) for r in records} == {
        (dimension.lower(), "10000", f"{dimension} label") for dimension in DIMENSIONS
    }


def test_cbs_detainees_warnings_cover_pitfalls() -> None:
    warnings = "\n".join(_tables()["detainees_30_september"]["warnings"]).casefold()

    for total_code in ("t001312", "t001038", "'10000'", "t001557", "t001556"):
        assert total_code in warnings
    assert "2025 offence breakdown is null" in warnings
    assert "rounded to tens" in warnings
    assert "stock on one day" in warnings
    assert "immigration detention is excluded" in warnings
    assert "10,000 records" in warnings
