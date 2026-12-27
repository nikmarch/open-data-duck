from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_geography, load_plan


SOURCE_ID = "geoboundaries.gbopen"
NAMESPACE = "odd.geoboundaries.latest"
INDEX_URL = "https://www.geoboundaries.org/api/gb80/gbOpen/ALL/ALL/"
ODBL = "Open Data Commons Open Database License 1.0"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facade_sql(name: str) -> str:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", "gb80")
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(table, reader) for table, reader, _ in rows] == [("boundary_index", "sql"), ("adm1_uzb", "sql")]
    return next(sql for table, _, sql in rows if table == name)


def test_geoboundaries_applies_the_licence_decision() -> None:
    """Licences vary by boundary, so the column is exposed and ODbL share-alike is a warning."""
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "boundaryLicense" in table["columns_hint"]
        assert "boundaryLicense" in warnings
        assert "ODbL" in warnings
        assert "share-alike on derived databases" in warnings

    index_warnings = "\n".join(_tables()["boundary_index"]["warnings"])
    assert "Check boundaryLicense before you redistribute" in index_warnings
    assert "Attribution-ShareAlike" in index_warnings
    assert "Other - Direct Permission" in index_warnings

    attribution = _source()["attribution"]
    assert "geoBoundaries (https://www.geoboundaries.org/)" in attribution
    assert "OpenStreetMap contributors" in attribution


def test_geoboundaries_is_classified_for_coverage() -> None:
    source = _source()

    assert source["categories"] == ["boundaries-places"]
    assert source["geography"] == [{"level": "global"}]
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_geography(SOURCE_ID, plan.classify) == "global"


def test_geoboundaries_discovery_sql_passes_the_native_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS


def test_geoboundaries_index_facade_types_values_and_missing_text(tmp_path: Path) -> None:
    """Run the real facade SQL on a small file shaped like the API response."""
    columns = list(_tables()["boundary_index"]["columns_hint"])
    numbers = {name for name in columns if re.match(r"(min|mean|max)[A-Z]|admUnitCount", name)}
    record = {name: "12" if name in numbers else name for name in columns} | {
        "boundaryID": "A",
        "boundaryLicense": ODBL,
        "boundaryCanonical": "",
        "licenseDetail": "nan",
        "sourceDataUpdateDate": "Thu Jan 19 07:31:04 2023",
        "buildDate": "Nov 02, 2026",
    }
    with_offset = record | {
        "boundaryID": "B",
        "boundaryCanonical": "Province",
        "licenseDetail": "Digitized",
        "sourceDataUpdateDate": "Sat Jul 6 13:11:20 2024 +0200",
    }
    response = tmp_path / "index.json"
    response.write_text(json.dumps([record, with_offset]))
    sql = _facade_sql("boundary_index")
    assert sql.count(INDEX_URL) == 1

    result = duckdb.connect().execute(f"SELECT * FROM ({sql.replace(INDEX_URL, str(response))}) ORDER BY boundaryID")

    assert [column[0] for column in result.description] == columns
    first, second = (dict(zip(columns, row, strict=True)) for row in result.fetchall())
    assert (first["boundaryLicense"], first["admUnitCount"], first["meanVertices"]) == (ODBL, 12, 12.0)
    assert (first["boundaryCanonical"], first["licenseDetail"]) == (None, None)
    assert (second["boundaryCanonical"], second["licenseDetail"]) == ("Province", "Digitized")
    assert first["buildDate"] == dt.date(2026, 11, 2)
    assert first["sourceDataUpdateDate"] == dt.datetime(2023, 1, 19, 7, 31, 4)
    assert second["sourceDataUpdateDate"] == dt.datetime(2024, 7, 6, 13, 11, 20)


def test_geoboundaries_polygon_facade_reads_licence_and_file_from_one_release() -> None:
    sql = _facade_sql("adm1_uzb")

    assert "https://www.geoboundaries.org/data/gb80/gbOpen/UZB/ADM1/geoBoundaries-UZB-ADM1.geojson" in sql
    assert "https://www.geoboundaries.org/api/gb80/gbOpen/UZB/ADM1/" in sql
    assert "m.boundaryLicense AS boundaryLicense" in sql


def test_geoboundaries_validation_pairs_pin_a_numbered_release() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["source_release"] == "gb80"
        assert "/gb80/gbOpen/" in direct_sql
        assert "SET VARIABLE geoboundaries_release = 'gb80';" in odd_sql
        assert f"FROM {table['ref']}\n" in odd_sql
        assert "LOAD spatial" not in odd_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]
