from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "bea.nipa.flat-files"
NAMESPACE = "odd.bea_nipa.latest"
BASE_URL = "https://apps.bea.gov/national/Release/TXT/"
FILES = {
    "annual_series_observations": "NipaDataA.txt",
    "monthly_series_observations": "NipaDataM.txt",
    "quarterly_series_observations": "NipaDataQ.txt",
    "series_register": "SeriesRegister.txt",
    "tables_register": "TablesRegister.txt",
}
OBSERVATION_TABLES = [name for name in FILES if name.endswith("_series_observations")]
READER_OPTIONS = "header = true, all_varchar = true"
VALUE_CAST = "TRY_CAST(replace(Value, ',', '') AS DOUBLE) AS value"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Native reader-option allowlist for source-controlled reader SQL.
NATIVE_SAFE_READER_OPTIONS = {
    "all_varchar", "auto_detect", "columns", "compression", "dateformat", "delim", "encoding", "escape",
    "header", "ignore_errors", "max_line_size", "names", "new_line", "null_padding", "nullstr", "quote",
    "sample_size", "sep", "skip", "timestampformat",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered_paths() -> dict[str, str]:
    """Run discover_sql offline (it touches no network) and return the nested facade SQL per table."""
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [row[0] for row in rows] == sorted(FILES)
    for name, reader, path in rows:
        assert reader == "sql", name
        assert isinstance(path, str), name
    return {name: path for name, _, path in rows}


def test_bea_nipa_is_a_public_domain_keyless_csv_text_source() -> None:
    source = _source()
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            *(table["description"] for table in source["tables"]),
            *("\n".join(table["warnings"]) for table in source["tables"]),
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.bea.gov/help/guidelines-for-citing-bea"
    assert "public domain" in source["attribution"]
    assert "do not imply bea endorsement" in source["attribution"].casefold()
    assert "national income and product accounts" in source["attribution"].casefold()
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == BASE_URL

    tables = {table["id"]: table for table in source["tables"]}
    assert set(tables) == set(FILES)
    for table_id, table in tables.items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["ask_for"]
        assert any("Smoke sample:" in warning for warning in table["warnings"]), table_id

        assert len(table["validations"]) == 1
        validation = table["validations"][0]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        # BEA rewrites every file in place at each NIPA release, so no pinned source_release exists.
        assert validation["source_release_floats"] is True
        assert "source_release" not in validation
        assert validation["compare"] == "exact"
        assert "INSTALL httpfs;" in validation["direct_sql"]
        assert f"read_csv('{BASE_URL}{FILES[table_id]}', {READER_OPTIONS})" in validation["direct_sql"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert "ORDER BY" in validation["odd_sql"]
        assert "LIMIT" in validation["odd_sql"]

    for table_id in OBSERVATION_TABLES:
        table = tables[table_id]
        assert set(table["columns_hint"]) == {"series_code", "period", "value"}
        assert any("series_code" in warning and "filter" in warning.casefold() for warning in table["warnings"]), table_id
        assert any("in place" in warning for warning in table["warnings"]), table_id
        validation = table["validations"][0]
        assert VALUE_CAST in validation["direct_sql"]
        assert validation["order_by"] == ["series_code", "period"]
        assert "SELECT series_code, period, value" in validation["odd_sql"]

    assert set(tables["series_register"]["columns_hint"]) == {
        "series_code", "series_label", "metric_name", "calculation_type", "default_scale", "table_lines", "series_code_parents",
    }
    assert set(tables["tables_register"]["columns_hint"]) == {"table_id", "table_title"}

    for fragment in ["gross domestic product", "default_scale", "pipe-separated", "millions", "overwrites the file in place"]:
        assert fragment in rendered_metadata, fragment
    assert "A191RC" in tables["quarterly_series_observations"]["columns_hint"]["series_code"]


def test_bea_nipa_discover_sql_is_sandbox_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.casefold())) & BLOCKED_SOURCE_SQL_TOKENS

    for name, path in _discovered_paths().items():
        assert ";" not in path, name
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.casefold())) & BLOCKED_SOURCE_SQL_TOKENS, name
        assert f"read_csv('{BASE_URL}{FILES[name]}',\n" in path, name
        options = set(re.findall(r"\b([a-z_]+) = ", path.split("read_csv(", 1)[1]))
        assert options <= NATIVE_SAFE_READER_OPTIONS, (name, options - NATIVE_SAFE_READER_OPTIONS)
        assert '"%SeriesCode" AS series_code' in path or name == "tables_register", name


def test_bea_nipa_observation_facade_strips_thousands_separators_offline(tmp_path: Path) -> None:
    """Swap the remote NipaDataQ.txt for a tiny local file with BEA's real layout (CRLF, quoted comma values)."""
    csv_path = tmp_path / "NipaDataQ.txt"
    csv_path.write_bytes(
        b"%SeriesCode,Period,Value\r\n"
        b'A191RC,2026Q2,"32,563,030"\r\n'
        b'A191RC,2026Q3,"33,056,203"\r\n'
        b"A191RL,2026Q2,2.2\r\n"
        b"A191RL,2026Q3,4.3\r\n"
        b"B230RC,2026Q3,-0.5\r\n"
    )
    path = _discovered_paths()["quarterly_series_observations"]
    offline_sql = path.replace(f"{BASE_URL}{FILES['quarterly_series_observations']}", str(csv_path))
    assert offline_sql != path

    con = duckdb.connect()
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE {offline_sql}").fetchall()}
    assert types == {"series_code": "VARCHAR", "period": "VARCHAR", "value": "DOUBLE"}

    rows = con.execute(
        f"SELECT series_code, period, value FROM ({offline_sql}) "
        "WHERE series_code IN ('A191RC', 'A191RL') AND period BETWEEN '2026Q2' AND '2026Q3' "
        "ORDER BY series_code, period"
    ).fetchall()
    assert rows == [
        ("A191RC", "2026Q2", 32563030.0),
        ("A191RC", "2026Q3", 33056203.0),
        ("A191RL", "2026Q2", 2.2),
        ("A191RL", "2026Q3", 4.3),
    ]


def test_bea_nipa_series_register_facade_renames_bea_headers_offline(tmp_path: Path) -> None:
    csv_path = tmp_path / "SeriesRegister.txt"
    csv_path.write_bytes(
        b"%SeriesCode,SeriesLabel,MetricName,CalculationType,DefaultScale,TableId:LineNo,SeriesCodeParents\r\n"
        b'A191RC,"Gross domestic product","Current Dollars","Level",-6,T10105:1|T10205:1,A001RC|A712RC\r\n'
        b'A191RL,"Gross domestic product","Fisher Quantity Index","Percent change, annual rate",0,T10101:1,NONE\r\n'
    )
    path = _discovered_paths()["series_register"]
    offline_sql = path.replace(f"{BASE_URL}{FILES['series_register']}", str(csv_path))
    assert offline_sql != path

    con = duckdb.connect()
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE {offline_sql}").fetchall()}
    assert list(types) == [
        "series_code", "series_label", "metric_name", "calculation_type", "default_scale", "table_lines", "series_code_parents",
    ]
    assert types["default_scale"] == "INTEGER"

    rows = con.execute(
        f"SELECT series_code, metric_name, calculation_type, default_scale, "
        f"unnest(string_split(table_lines, '|')) AS table_line FROM ({offline_sql}) ORDER BY series_code, table_line"
    ).fetchall()
    assert rows == [
        ("A191RC", "Current Dollars", "Level", -6, "T10105:1"),
        ("A191RC", "Current Dollars", "Level", -6, "T10205:1"),
        ("A191RL", "Fisher Quantity Index", "Percent change, annual rate", 0, "T10101:1"),
    ]
