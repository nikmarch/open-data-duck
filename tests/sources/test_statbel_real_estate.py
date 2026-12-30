from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "statbel.real-estate"
NAMESPACE = "odd.statbel.latest"
FILES = "zip://https://statbel.fgov.be/sites/default/files/files/opendata/"
URLS = {
    "sales_by_municipality": FILES + "immo/vastgoed_2010_9999.zip/vastgoed_2010_9999.txt",
    "sales_by_statistical_sector": FILES + "Immo%20sector/TF_IMMO_SECTOR.zip/immo_open_data_stat_sector.txt",
}
# Header and rows as published, including the accented French labels.
SAMPLES = {
    "sales_by_municipality": (
        "CD_YEAR|CD_TYPE_NL|CD_TYPE_FR|CD_REFNIS|CD_REFNIS_NL|CD_REFNIS_FR|CD_PERIOD|CD_CLASS_SURFACE"
        "|MS_TOTAL_TRANSACTIONS|MS_P_25|MS_P_50_median|MS_P_75|CD_niveau_refnis\n"
        "2010|Huizen met 4 of meer gevels (open bebouwing)|Maisons avec 4 ou plus de façades (type ouvert)"
        "|01000|BELGIE|BELGIQUE|Q1|totaal / total|13078|110000|156000|210000|1\n"
        "2024|Appartementen|Appartements|11001|AARTSELAAR|AARTSELAAR|Y|totaal / total|||||5\n"
    ),
    "sales_by_statistical_sector": (
        "CD_STAT_SECTOR;CD_YEAR;CD_TYPE;CD_TYPE_NL;CD_TYPE_FR;MS_TRANSACTIONS"
        ";MS_P25;MS_P50 (MEDIAN_PRICE);MS_P75;MS_P10;MS_P90\n"
        "11001A00-;2013;B002;Huizen met 4 of meer gevels (open bebouwing)"
        ";Maisons avec 4 ou plus de façades (type ouvert);17;190000;266000;320000;160000;350000\n"
        "11001A00-;2013;B015;Appartementen;Appartements;12;;;;;\n"
    ),
}
EXPECTED = {
    "sales_by_municipality": [
        (2010, "Q1", "01000", 1, "BELGIE", "BELGIQUE", "Huizen met 4 of meer gevels (open bebouwing)",
         "Maisons avec 4 ou plus de façades (type ouvert)", "totaal / total", 13078, 110000, 156000, 210000),
        (2024, "Y", "11001", 5, "AARTSELAAR", "AARTSELAAR", "Appartementen", "Appartements",
         "totaal / total", None, None, None, None),
    ],
    "sales_by_statistical_sector": [
        ("11001A00-", 2013, "B002", "Huizen met 4 of meer gevels (open bebouwing)",
         "Maisons avec 4 ou plus de façades (type ouvert)", 17, 160000, 190000, 266000, 320000, 350000),
        ("11001A00-", 2013, "B015", "Appartementen", "Appartements", 12, None, None, None, None, None),
    ],
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_paths() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def test_statbel_is_a_cc_by_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://statbel.fgov.be/en/cc-40"
    assert source["attribution"].startswith("Source: Statbel")
    assert "CC BY 4.0" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["geography"] == [{"level": "country", "code": "BE"}]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(URLS)


def test_statbel_readers_type_latin1_files(tmp_path: Path) -> None:
    paths = _discovery_paths()
    assert list(paths) == list(URLS)
    con = duckdb.connect()

    for table_id, url in URLS.items():
        local = tmp_path / f"{table_id}.txt"
        local.write_bytes(SAMPLES[table_id].encode("latin-1"))
        assert paths[table_id].count(url) == 1
        # Read a local plain file through the same reader; zipfs is not needed offline.
        result = con.execute(paths[table_id].replace(url, str(local)))

        columns = [column[0] for column in result.description]
        assert columns == list(_tables()[table_id]["columns_hint"])
        assert result.fetchall() == EXPECTED[table_id]


def test_statbel_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert f"FROM {ref}\n" in validation["odd_sql"]
        assert URLS[table_id] in validation["direct_sql"]


def test_statbel_warnings_cover_overlapping_rows_and_suppression() -> None:
    municipality = "\n".join(_tables()["sales_by_municipality"]["warnings"])
    assert "Always filter period" in municipality
    assert "Always filter area_level or refnis" in municipality
    assert "Prices are NULL below 16 sales" in municipality

    sector = "\n".join(_tables()["sales_by_statistical_sector"]["warnings"])
    assert "from 16 sales" in sector
    assert "left(stat_sector, 5)" in sector
