from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "emsc.seismicportal.events"
NAMESPACE = "odd.emsc.x2025"
TABLE_REF = f"{NAMESPACE}.events"
URL = (
    "https://www.seismicportal.eu/fdsnws/event/1/query"
    "?start=2025-01-01&end=2025-12-31T23:59:59&minmag=6&format=text&limit=1000"
)
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
FACADE_COLUMNS = [
    "event_id", "time", "latitude", "longitude", "depth_km", "author", "catalog", "contributor",
    "contributor_id", "mag_type", "magnitude", "mag_author", "location_name",
]
# The first lines of the live format=text answer on 2026-12-26 (header plus two events).
SAMPLE_TEXT = (
    "#EventID|Time|Latitude|Longitude|Depth/km|Author|Catalog|Contributor|ContributorID|MagType|Magnitude|MagAuthor|EventLocationName\n"
    "20251231_0000197|2025-12-31T14:26:58.52Z|40.2046|142.8058|30.0|EMSC|EMSC-RTS|EMSC|1923133|mw|6.0|EMSC|NEAR EAST COAST OF HONSHU, JAPAN\n"
    "20250729_0000311|2025-07-29T23:24:51.44Z|52.605|160.0725|20.0|EMSC|EMSC-RTS|EMSC|1838723|mw|8.8|EMSC|OFF EAST COAST OF KAMCHATKA\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_row() -> tuple[str, str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    [(name, reader, path)] = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return name, reader, path


def test_emsc_events_is_a_keyless_cc_by_fdsn_text_sample() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["weather-climate-hazards"]
    assert source["geography"] == [{"level": "global"}]
    assert source["authority"].startswith("European-Mediterranean Seismological Centre (EMSC")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert source["attribution"].startswith("Earthquake parameters from the EMSC SeismicPortal FDSN-event service")
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {"method": "static-api-sample", "url": URL, "source_release": "2025"}
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    # Rotating weak ETag plus HEAD 405: ODD must read the answer whole, without a SET from the caller.
    assert source["discovery"]["force_download"] is True
    assert [table["id"] for table in source["tables"]] == ["events"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_emsc_events_discovery_row_is_a_single_safe_sql_facade() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    name, reader, path = _discovery_row()
    assert (name, reader) == ("events", "sql")
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert len(duckdb.connect().extract_statements(path)) == 1
    assert f"read_csv('{URL}', delim = '|', header = true)" in path
    projected = re.findall(r"\sAS\s+([a-z][a-z0-9_]*)\b", path.split("FROM read_csv")[0])
    assert projected == FACADE_COLUMNS


def test_emsc_events_facade_sql_renames_the_fdsn_text_columns(tmp_path: Path) -> None:
    """The discovery SELECT, pointed at a local copy of the pipe-delimited answer, yields the documented columns."""
    sample = tmp_path / "emsc_2025_m6.txt"
    sample.write_text(SAMPLE_TEXT, encoding="utf-8")
    _, _, path = _discovery_row()
    local_sql = path.replace(f"'{URL}'", f"'{sample.as_posix()}'")

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {local_sql}").fetchall()
    assert [row[0] for row in described] == FACADE_COLUMNS
    types = {row[0]: row[1] for row in described}
    assert types["time"] == "TIMESTAMP", "UTC TIMESTAMP, not TIMESTAMPTZ, so the facade needs no icu"
    assert types["magnitude"] == "DOUBLE"
    assert types["depth_km"] == "DOUBLE"
    assert types["contributor_id"] == "BIGINT"

    rows = con.execute(f"SELECT * FROM ({local_sql}) ORDER BY magnitude DESC").fetchall()
    assert rows == [
        ("20250729_0000311", datetime(2025, 7, 29, 23, 24, 51, 440000), 52.605, 160.0725, 20.0,
         "EMSC", "EMSC-RTS", "EMSC", 1838723, "mw", 8.8, "EMSC", "OFF EAST COAST OF KAMCHATKA"),
        ("20251231_0000197", datetime(2025, 12, 31, 14, 26, 58, 520000), 40.2046, 142.8058, 30.0,
         "EMSC", "EMSC-RTS", "EMSC", 1923133, "mw", 6.0, "EMSC", "NEAR EAST COAST OF HONSHU, JAPAN"),
    ]


def test_emsc_events_validation_pair_reads_the_same_window_as_the_facade() -> None:
    table = _table()
    (validation,) = table["validations"]

    assert table["ref"] == TABLE_REF
    assert table["rows_estimate"] > 0
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert table["rows_basis"] == "full"
    assert list(table["columns_hint"]) == FACADE_COLUMNS
    assert set(table["key_columns"]) <= set(FACADE_COLUMNS)

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "x2025"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["event_id"]
    assert validation["limit"] == 10

    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert direct_sql.startswith("INSTALL httpfs;\nLOAD httpfs;\nSET force_download = true;\n")
    assert f"read_csv('{URL}', delim = '|', header = true)" in direct_sql
    assert '"#EventID" AS event_id' in direct_sql
    assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
    assert f"FROM {TABLE_REF}\n" in odd_sql
    assert "read_csv" not in odd_sql
    assert "force_download" not in odd_sql, "the facade owns force_download"
    assert "WHERE Magnitude >= 7.5" in direct_sql
    assert "WHERE magnitude >= 7.5" in odd_sql
    for sql in (direct_sql, odd_sql):
        assert "ORDER BY event_id\nLIMIT 10;" in sql


def test_emsc_events_hints_warn_about_the_window_the_etag_and_revisions() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])
    assert "fixed bounded window" in warnings and "152 rows" in warnings
    assert "1.6M events" in warnings
    assert "weak ETag" in warnings and "downloads each answer whole" in warnings
    assert "force_download" not in warnings, "the engine owns force_download; warnings must not tell the user to SET it"
    assert "HEAD answers 405" in warnings
    assert "revised for hours to days" in warnings
    assert "mag_type varies" in warnings
    assert "Smoke sample on 2026-12-26" in warnings and "8.8 OFF EAST COAST OF KAMCHATKA" in warnings
    assert "Overlap: usgs.earthquake.realtime-geojson" in warnings and "jma.bosai.earthquake-list" in warnings
    ask_for = "\n".join(table["ask_for"])
    assert "time window" in ask_for
    assert "minimum magnitude" in ask_for
    assert "bounding box" in ask_for
    assert "#EventID" in table["columns_hint"]["event_id"]
    assert "Depth/km" in table["columns_hint"]["depth_km"]
    assert "Flinn-Engdahl" in table["columns_hint"]["location_name"]
    for key in ("ask_for", "warnings"):
        items = table[key]
        assert isinstance(items, list) and items
        assert all(isinstance(item, str) and item.strip() for item in items), key
