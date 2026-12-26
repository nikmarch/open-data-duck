from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "cbs.landbouw.agriculture-by-region"
NAMESPACE = "odd.cbs.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata/80780ned"
TABLES = ["agriculture_by_region", "agriculture_topics", "agriculture_regions"]
REGIONS = (
    ["NL01"]
    + [f"LD{number:02}" for number in range(1, 5)]
    + [f"PV{number}" for number in range(20, 32)]
    + [f"LG{number:02}" for number in range(1, 15)]
)
SLICES = ("NL0", "LD0", "PV2", "PV3", "LG0", "LG1")
FACT_URLS = [
    f"{BASE_URL}/TypedDataSet?$format=json&$filter=substring(RegioS,0,3)%20eq%20%27{prefix}%27" for prefix in SLICES
]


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


def _write(path: Path, rows: list[dict]) -> None:
    path.write_text(json.dumps({"odata.metadata": "x", "value": rows}), encoding="utf-8")


def test_cbs_landbouw_is_a_cc_by_get_only_odata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["agriculture-food"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "CC BY 4.0" in source["attribution"]
    assert "80780ned" in source["attribution"]
    assert "creativecommons.org/licenses/by/4.0" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == TABLES


def test_cbs_landbouw_refs_are_unique_in_the_shared_cbs_namespace() -> None:
    refs = [
        table["ref"]
        for source in load_registry(REGISTRY_PATH)["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_cbs_landbouw_validation_pairs_use_facades() -> None:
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


def test_cbs_landbouw_slices_cover_every_region_once() -> None:
    paths = _discovery_paths()

    assert list(paths) == TABLES
    assert re.findall(r"'(https://[^']+)'", paths["agriculture_by_region"]) == FACT_URLS
    # A region outside the slices would silently disappear; one in two slices would double.
    for region in REGIONS:
        assert sum(region.startswith(prefix) for prefix in SLICES) == 1, region


def test_cbs_landbouw_fact_path_flattens_and_trims_fixture(tmp_path: Path) -> None:
    sql = _discovery_paths()["agriculture_by_region"]
    measures = [name for name in _tables()["agriculture_by_region"]["columns_hint"] if re.search(r"_\d+$", name)]
    for prefix, url in zip(SLICES, FACT_URLS):
        fixture = tmp_path / f"{prefix}.json"
        _write(
            fixture,
            [
                {"ID": 1, "RegioS": f"{region}  ", "Perioden": "2025JJ00"} | dict.fromkeys(measures, 7)
                for region in REGIONS
                if region.startswith(prefix)
            ],
        )
        sql = sql.replace(f"'{url}'", f"'{fixture}'")

    records = _records(sql)
    assert sorted(record["RegioS"] for record in records) == sorted(REGIONS)
    assert {(record["year"], record["Perioden"]) for record in records} == {(2025, "2025JJ00")}
    # The upstream row counter (ID) is dropped; every other column passes through.
    assert set(records[0]) == {"year", "RegioS", "Perioden", *measures}
    assert set(records[0]) == set(_tables()["agriculture_by_region"]["columns_hint"])
    assert {record["TarweWinter_63"] for record in records} == {7}


def test_cbs_landbouw_topics_path_builds_the_topic_tree(tmp_path: Path) -> None:
    def item(number: int, parent: int | None, kind: str, key: str, title: str, unit: str | None = None) -> dict:
        return {
            "odata.type": "x", "ID": number, "ParentID": parent, "Type": kind, "Key": key,
            "Title": title, "Description": "", "Unit": unit,
        }

    fixture = tmp_path / "properties.json"
    _write(
        fixture,
        [
            item(0, None, "GeoDimension", "RegioS", "Regio's"),
            item(2, None, "Topic", "AantalLandbouwbedrijvenTotaal_1", "Aantal landbouwbedrijven, totaal", "aantal"),
            item(3, None, "TopicGroup", "", "Akkerbouw"),
            item(4, 3, "TopicGroup", "", "Oppervlakte"),
            item(5, 4, "TopicGroup", "", "Granen"),
            item(6, 5, "Topic", "TarweWinter_63", "Tarwe, winter ", "are"),
            item(7, 4, "Topic", "Rammen_554", "Rammen", ""),
        ],
    )
    sql = _discovery_paths()["agriculture_topics"].replace(f"{BASE_URL}/DataProperties?$format=json", str(fixture))

    records = {record["topic"]: record for record in _records(sql)}
    assert set(records) == {"AantalLandbouwbedrijvenTotaal_1", "TarweWinter_63", "Rammen_554"}
    assert set(records["TarweWinter_63"]) == set(_tables()["agriculture_topics"]["columns_hint"])
    assert records["AantalLandbouwbedrijvenTotaal_1"]["topic_group"] is None
    assert records["TarweWinter_63"]["topic_group"] == "Akkerbouw > Oppervlakte > Granen"
    assert records["TarweWinter_63"]["title"] == "Tarwe, winter"
    assert records["Rammen_554"]["unit"] is None
    assert records["Rammen_554"]["description"] is None


def test_cbs_landbouw_regions_path_labels_every_level(tmp_path: Path) -> None:
    fixture = tmp_path / "regions.json"
    _write(fixture, [{"Key": f"{region}  ", "Title": region, "Description": ""} for region in REGIONS])
    sql = _discovery_paths()["agriculture_regions"].replace(f"{BASE_URL}/RegioS?$format=json", str(fixture))

    records = _records(sql)
    assert set(records[0]) == set(_tables()["agriculture_regions"]["columns_hint"])
    levels = {"NL": "country", "LD": "landsdeel", "PV": "province", "LG": "agricultural_region"}
    assert {record["region"]: record["region_type"] for record in records} == {
        region: levels[region[:2]] for region in REGIONS
    }


def test_cbs_landbouw_warnings_cover_pitfalls() -> None:
    warnings = "\n".join(_tables()["agriculture_by_region"]["warnings"]).casefold()

    assert "divide by 100 for hectares" in warnings
    assert "are in m2" in warnings
    assert "number of farms" in warnings
    assert "before summing" in warnings
    assert "main address" in warnings
    assert "provisional" in warnings
    assert "not zero" in warnings
    assert "downloads the whole table" in warnings
