from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "gdacs.events"
NAMESPACE = "odd.gdacs.x2025"
TABLE_REF = f"{NAMESPACE}.events"
# Semicolons inside eventlist/alertlevel are percent-encoded because the
# native source-SQL validator rejects any literal ';' in discover_sql.
API_BASE = (
    "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
    "?eventlist=EQ%3BTC%3BFL%3BVO%3BDR%3BWF&fromDate=2025-01-01&toDate=2025-12-31&alertlevel=orange%3Bred"
)
PAGE_URLS = (f"{API_BASE}&pagenumber=1", f"{API_BASE}&pagenumber=2")
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
FACADE_COLUMNS = [
    "eventtype", "eventid", "episodeid", "eventname", "name", "glide", "alertlevel", "alertscore",
    "episodealertlevel", "episodealertscore", "iso3", "country", "countryonland", "affectedcountries",
    "fromdate", "todate", "datemodified", "severity", "severitytext", "severityunit", "source", "sourceid",
    "istemporary", "iscurrent", "report_url", "details_url", "geometry_url", "longitude", "latitude",
]
# A GeoJSON FeatureCollection shaped like the live API answer (two features,
# one Red cyclone and one Orange earthquake) for the offline facade-SQL test.
SAMPLE_GEOJSON = """{
  "type": "FeatureCollection",
  "features": [
    {
      "type": "Feature",
      "bbox": [32.8, -25.1, 40.7, -11.9],
      "geometry": {"type": "Point", "coordinates": [36.8, -17.9]},
      "properties": {
        "eventtype": "TC", "eventid": 1001154, "episodeid": 34, "eventname": "JUDE-25",
        "glide": "TC-2025-000027-MOZ", "name": "Tropical Cyclone JUDE-25",
        "description": "Tropical Cyclone JUDE-25", "htmldescription": "", "icon": "", "iconoverall": "",
        "url": {"geometry": "https://www.gdacs.org/gdacsapi/api/polygons/getgeometry?eventtype=TC&eventid=1001154&episodeid=34",
                "report": "https://www.gdacs.org/report.aspx?eventid=1001154&episodeid=34&eventtype=TC",
                "details": "https://www.gdacs.org/gdacsapi/api/events/geteventdata?eventtype=TC&eventid=1001154"},
        "alertlevel": "Red", "alertscore": 3, "episodealertlevel": "Green", "episodealertscore": 1.0,
        "istemporary": "false", "iscurrent": "false", "country": "Mozambique, Madagascar",
        "fromdate": "2025-03-08T18:00:00", "todate": "2025-03-16T00:00:00",
        "datemodified": "2026-02-11T15:18:59.037", "iso3": "MOZ", "source": "RSMC", "sourceid": "",
        "polygonlabel": "", "Class": "Point_Centroid",
        "affectedcountries": [{"iso2": "MZ", "iso3": "MOZ", "countryname": "Mozambique"},
                              {"iso2": "MG", "iso3": "MDG", "countryname": "Madagascar"}],
        "severitydata": {"severity": 147.776832, "severitytext": "Post-tropical Depression (maximum wind speed of 148 km/h)", "severityunit": "km/h"},
        "countryonland": "Mozambique"
      }
    },
    {
      "type": "Feature",
      "bbox": [95.9, 22.0, 95.9, 22.0],
      "geometry": {"type": "Point", "coordinates": [95.9216, 22.0128]},
      "properties": {
        "eventtype": "EQ", "eventid": 1474477, "episodeid": 1540977, "eventname": "",
        "glide": "", "name": "Earthquake in Myanmar",
        "description": "Red earthquake alert", "htmldescription": "", "icon": "", "iconoverall": "",
        "url": {"geometry": "", "report": "https://www.gdacs.org/report.aspx?eventid=1474477&episodeid=1540977&eventtype=EQ", "details": ""},
        "alertlevel": "Red", "alertscore": 3, "episodealertlevel": "Red", "episodealertscore": 3.0,
        "istemporary": "false", "iscurrent": "false", "country": "Myanmar",
        "fromdate": "2025-03-28T06:20:52", "todate": "2025-03-28T06:20:52",
        "datemodified": "2025-04-02T08:11:00", "iso3": "MMR", "source": "NEIC", "sourceid": "us7000pn9s",
        "polygonlabel": "", "Class": "Point_Centroid",
        "affectedcountries": [{"iso2": "MM", "iso3": "MMR", "countryname": "Myanmar"}],
        "severitydata": {"severity": 7.7, "severitytext": "Magnitude 7.7M, Depth:10km", "severityunit": "M"},
        "countryonland": "Myanmar"
      }
    }
  ]
}
"""


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> list[tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    return duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()


def test_gdacs_events_is_a_keyless_cc_by_geojson_api_sample() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("GDACS")
    assert "Joint Research Centre" in source["authority"]
    assert source["license_url"] == "https://www.gdacs.org/About/termofuse.aspx"
    assert "CC BY 4.0" in source["attribution"]
    assert "not official warnings" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-gdacs-api-sample"
    assert source["release"]["latest"]["url"] == PAGE_URLS[0]
    assert source["release"]["latest"]["source_release"] == "2025"
    assert "resolve_sql" not in source["release"]["latest"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["events"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_gdacs_events_validation_pair_reads_the_same_two_pages_as_the_facade() -> None:
    source = _source()
    [table] = source["tables"]
    [validation] = table["validations"]
    discover_sql = source["discovery"]["discover_sql"]

    assert table["ref"] == TABLE_REF
    assert table["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_basis"] == "sample"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["eventid"]
    assert validation["limit"] == 10

    assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;\n")
    assert "unnest(features).properties AS p" in validation["direct_sql"]
    for url in PAGE_URLS:
        assert f"'{url}'" in validation["direct_sql"]
        assert f"''{url}''" in discover_sql
    assert "pagenumber=3" not in validation["direct_sql"]
    assert "pagenumber=3" not in discover_sql

    assert validation["odd_sql"].startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_json" not in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "eventtype = 'TC'" in sql
        assert "alertlevel = 'Red'" in sql
        assert "LIMIT 10;" in sql
    assert "ORDER BY p.eventid" in validation["direct_sql"]
    assert "ORDER BY eventid" in validation["odd_sql"]


def test_gdacs_events_discovery_row_is_a_single_safe_sql_facade() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # Native ValidateSourceControlledSql rejects any literal ';' (even inside
    # string literals), so the API's eventlist/alertlevel separators must stay
    # percent-encoded and the whole discover_sql must be one statement.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")
    assert "%3B" in discover_sql

    [(name, reader, path)] = _discovery_rows()
    assert (name, reader) == ("events", "sql")
    assert ";" not in path
    assert path.lstrip().upper().startswith("SELECT ")
    assert "unnest(features) AS f" in path
    assert "f.geometry.coordinates[1] AS longitude" in path
    assert "f.geometry.coordinates[2] AS latitude" in path
    assert "TRY_CAST(f.properties.datemodified AS TIMESTAMP) AS datemodified" in path
    for url in PAGE_URLS:
        assert f"'{url}'" in path
    # The nested path SQL is itself source-controlled: it must parse as a
    # single SELECT with the exact flattened column list, in order.
    projected = re.findall(r"\sAS\s+([a-z][a-z0-9_]*)\b", path.split("FROM (")[0])
    assert projected == FACADE_COLUMNS


def test_gdacs_events_facade_sql_flattens_a_geojson_feature_collection(tmp_path: Path) -> None:
    """The discovery SELECT, pointed at a local GeoJSON file shaped like the API, yields the documented columns."""
    sample = tmp_path / "gdacs_page.json"
    sample.write_text(SAMPLE_GEOJSON, encoding="utf-8")
    [(_, _, path)] = _discovery_rows()
    local_sql = path
    for url in PAGE_URLS:
        local_sql = local_sql.replace(f"'{url}'", f"'{sample.as_posix()}'")

    con = duckdb.connect()
    columns = [row[0] for row in con.execute(f"DESCRIBE {local_sql}").fetchall()]
    assert columns == FACADE_COLUMNS

    rows = con.execute(
        f"SELECT eventtype, eventid, iso3, country, alertlevel, episodealertlevel, glide, "
        f"CAST(fromdate AS DATE)::VARCHAR, datemodified::VARCHAR, severity, severityunit, "
        f"len(affectedcountries), affectedcountries[2].iso3, istemporary, iscurrent, longitude, latitude "
        f"FROM ({local_sql}) ORDER BY eventid"
    ).fetchall()
    # The same file is listed twice (both page URLs point at it), so every
    # feature appears twice; the real pages are disjoint.
    assert len(rows) == 4
    assert rows[0] == (
        "TC", 1001154, "MOZ", "Mozambique, Madagascar", "Red", "Green", "TC-2025-000027-MOZ",
        "2025-03-08", "2026-02-11 15:18:59.037", 147.776832, "km/h", 2, "MDG", False, False, 36.8, -17.9,
    )
    assert rows[2] == (
        "EQ", 1474477, "MMR", "Myanmar", "Red", "Red", "",
        "2025-03-28", "2025-04-02 08:11:00", 7.7, "M", 1, None, False, False, 95.9216, 22.0128,
    )
    types = dict(
        (row[0], row[1]) for row in con.execute(f"DESCRIBE {local_sql}").fetchall()
    )
    assert types["eventid"] == "BIGINT"
    assert types["fromdate"] == "TIMESTAMP"
    assert types["datemodified"] == "TIMESTAMP"
    assert types["istemporary"] == "BOOLEAN"
    assert types["affectedcountries"].startswith("STRUCT(iso2 VARCHAR, iso3 VARCHAR, countryname VARCHAR)[]")


def test_gdacs_events_columns_hint_matches_the_facade_and_warns_about_model_alerts() -> None:
    [table] = _source()["tables"]

    assert list(table["columns_hint"]) == FACADE_COLUMNS
    assert "Green, Orange or Red" in table["columns_hint"]["alertlevel"]
    assert "(eventtype, eventid)" in table["columns_hint"]["eventid"]
    assert "unnest()" in table["columns_hint"]["affectedcountries"]
    assert "2022" in table["columns_hint"]["fromdate"]
    warnings = "\n".join(table["warnings"]).casefold()
    assert "automatic model output" in warnings
    assert "not damage, casualties or an official warning" in warnings
    assert "fixed bounded sample" in warnings and "110 events" in warnings
    assert "green" in warnings and "direct read_json_auto" in warnings
    assert "100 features" in warnings and "204" in warnings
    assert "latest episode" in warnings and "episodealertlevel" in warnings
    assert "affectedcountries" in warnings
    assert "head with http 405" in warnings
    assert "smoke sample" in warnings and "110 distinct" in warnings
    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "hazard type" in ask_for
    assert "alert level" in ask_for
    assert "2025" in ask_for
    assert "affectedcountries" in ask_for


def test_gdacs_events_list_items_are_strings() -> None:
    [table] = _source()["tables"]
    for key in ("ask_for", "warnings"):
        items = table[key]
        assert isinstance(items, list) and items
        assert all(isinstance(item, str) and item.strip() for item in items), key
