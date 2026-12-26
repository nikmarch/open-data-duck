from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "hrsa.hpsa"
NAMESPACE = "odd.hrsa.latest"
TABLE_FILES = {
    "primary_care_hpsa": "PC",
    "dental_health_hpsa": "DH",
    "mental_health_hpsa": "MH",
}
DD_FILES = "https://data.hrsa.gov/DataDownload/DD_Files/BCD_HPSA_FCT_DET_"
READER_OPTIONS = "delim = ',', quote = '\"', header = true, null_padding = true, strict_mode = false"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered() -> dict[str, tuple]:
    """Run discover_sql offline (it touches no network) and key rows by table name."""
    with duckdb.connect() as connection:
        rows = connection.execute(_source()["discovery"]["discover_sql"]).fetchall()
    return {row[0]: row for row in rows}


def test_hrsa_hpsa_declares_three_discipline_facades_with_validations() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(TABLE_FILES)

    for table in source["tables"]:
        ref = f"{NAMESPACE}.{table['id']}"
        assert table["ref"] == ref
        [validation] = table["validations"]
        assert validation["id"] == ref
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["hpsa_id"]
        assert f"FROM {ref}" in validation["odd_sql"]
        assert f"read_csv('{DD_FILES}{TABLE_FILES[table['id']]}.csv'" in validation["direct_sql"]
        assert READER_OPTIONS in validation["direct_sql"]
        assert f"LIMIT {validation['limit']};" in validation["direct_sql"]
        assert f"LIMIT {validation['limit']};" in validation["odd_sql"]


def test_hrsa_hpsa_validations_avoid_daily_drifting_columns() -> None:
    """Files are rebuilt daily; pairs must compare stable identity columns only."""
    for table in _source()["tables"]:
        validation = table["validations"][0]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            lowered = sql.lower()
            for drifting in ("score", "fte", "population", "shortage", "ratio"):
                assert drifting not in lowered, (table["id"], drifting)


def test_hrsa_hpsa_validation_pairs_download_whole_files_without_a_user_set() -> None:
    """data.hrsa.gov backends return different ETags, so ranged reads fail. The direct control
    sets force_download; the facade gets it from discovery.force_download (#1434)."""
    assert _source()["discovery"]["force_download"] is True
    for table in _source()["tables"]:
        validation = table["validations"][0]
        assert "INSTALL httpfs;" in validation["direct_sql"]
        assert "SET force_download = true;" in validation["direct_sql"]
        assert "force_download" not in validation["odd_sql"]
        warnings = "\n".join(table["warnings"])
        assert "force_download" not in warnings
        assert "ETag" in warnings
        assert "count(DISTINCT hpsa_id)" in warnings
        assert "'Designated', 'Proposed For Withdrawal'" in warnings


def test_hrsa_hpsa_discovery_reads_each_discipline_file() -> None:
    discovered = _discovered()

    assert sorted(discovered) == sorted(TABLE_FILES)
    for name, code in TABLE_FILES.items():
        _, reader, path, layer, reader_options = discovered[name]
        assert reader == "sql"
        assert layer is None
        assert reader_options is None
        assert path.lstrip().startswith("SELECT ")
        assert f"read_csv('{DD_FILES}{code}.csv'" in path
        assert "null_padding = true" in path
        assert "normalize_names = true" in path
        assert "all_varchar = true" in path
    assert "pc_mcta_score" in discovered["primary_care_hpsa"][2]
    assert "pc_mcta_score" not in discovered["dental_health_hpsa"][2]
    assert "pc_mcta_score" not in discovered["mental_health_hpsa"][2]


def test_hrsa_hpsa_discovered_sql_parses_and_binds_on_local_fixture(tmp_path: Path) -> None:
    """Bind each facade SELECT against a local CSV with the upstream quirks:
    a trailing comma in the header and MM/DD/YYYY dates."""
    header = (
        '"HPSA Name","HPSA ID","Designation Type","HPSA Discipline Class","HPSA Score","PC MCTA Score",'
        '"Primary State Abbreviation","HPSA Status","HPSA Designation Date","HPSA Designation Last Update Date",'
        '"Metropolitan Indicator","HPSA Geography Identification Number","HPSA Degree of Shortage","Withdrawn Date",'
        '"HPSA FTE","HPSA Designation Population","% of Population Below 100% Poverty","HPSA Formal Ratio",'
        '"HPSA Population Type","Rural Status","Longitude","Latitude","BHCMIS Organization Identification Number",'
        '"Common County Name","Common Region Name","Common State Abbreviation","Common State County FIPS Code",'
        '"Common State FIPS Code","HPSA Address","HPSA City","HPSA Component Name",'
        '"HPSA Component Source Identification Number","HPSA Component Type Description",'
        '"HPSA Designation Population Type Description","HPSA Estimated Served Population",'
        '"HPSA Estimated Underserved Population","HPSA Postal Code","HPSA Provider Ratio Goal","HPSA Shortage",'
        '"HPSA Status Code","HPSA Type Code","U.S. - Mexico Border 100 Kilometer Indicator",'
        '"U.S. - Mexico Border County Indicator","Data Warehouse Record Create Date",'
    )
    row = (
        '"Kobuk Village Clinic","1021038044","Indian Health Service, Tribal Health, and Urban Indian Health '
        'Organizations","Primary Care","17"," 0","AK","Designated","08/18/2019","09/09/2021","Rural","POINT",'
        '"","","0.5","300.0","20.0","600:1","","Rural","-157.0","66.9","","Northwest Arctic Borough, AK",'
        '"Region 10","AK","02188","02","","Kobuk","Kobuk Village Clinic","1021038044","Unknown",'
        '"Indian Health Service","","","99751","3500:1","0.1","D","ITU","N","N","12/13/2026"'
    )
    fixture = tmp_path / "BCD_HPSA_FCT_DET_PC.csv"
    fixture.write_text(f"{header}\n{row}\n")

    with duckdb.connect() as connection:
        for name, _, path, _, _ in _discovered().values():
            assert ";" not in path, name
            connection.extract_statements(path)
        local_path = _discovered()["primary_care_hpsa"][2].replace(f"{DD_FILES}PC.csv", str(fixture))
        result = connection.execute(
            f"SELECT hpsa_id, hpsa_score, pc_mcta_score, designation_date, withdrawn_date, county_fips, "
            f"hpsa_fte FROM ({local_path})"
        ).fetchall()
    assert [tuple(str(value) for value in row) for row in result] == [
        ("1021038044", "17", "0", "2019-08-18", "None", "02188", "0.5")
    ]


def test_hrsa_hpsa_source_controlled_sql_avoids_native_blocked_tokens() -> None:
    """The native validator tokenizes source SQL on non-alphanumerics and rejects
    blocked tokens even inside string literals (HPSA headers contain Update/Create)."""
    source = _source()
    for sql in [source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]]:
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
        assert ";" not in sql.strip().rstrip(";")
    for name, _, path, _, _ in _discovered().values():
        tokens = set(re.findall(r"[A-Za-z0-9_]+", path.lower()))
        assert not tokens & BLOCKED_SOURCE_SQL_TOKENS, name


def test_hrsa_hpsa_latest_release_is_daily_snapshot() -> None:
    latest = _source()["release"]["latest"]
    assert latest["url"] == f"{DD_FILES}PC.csv"
    with duckdb.connect() as connection:
        assert connection.execute(latest["resolve_sql"]).fetchone() == ("daily",)


def test_hrsa_hpsa_columns_hint_matches_facade_select_list() -> None:
    """The source-contract canary compares columns_hint keys against the live
    schema, so every hinted column must be a column the facade SQL emits."""
    discovered = _discovered()
    for table in _source()["tables"]:
        path = discovered[table["id"]][2]
        for column in table["columns_hint"]:
            assert re.search(rf"\b{column}\b", path), (table["id"], column)
