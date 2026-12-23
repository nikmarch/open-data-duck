from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "fhfa.uad.aggregate-statistics"
NAMESPACE = "odd.fhfa_uad.latest"
BASE_URL = "https://www.fhfa.gov/sites/default/files/2024-12/"
MEMBERS = {
    "enterprise_sf_national": f"zip://{BASE_URL}UADAggs_ent_sf_nat_v3_3.zip/UADAggs_ent_sf_nat_v3_3.csv",
    "enterprise_sf_state": f"zip://{BASE_URL}UADAggs_ent_sf_state_v3_3.zip/UADAggs_ent_sf_state_v3_3.csv",
}
# Published header of every UADAggs_*_v3_3.csv member (19 columns) in file order.
PUBLISHED_COLUMNS = [
    "SOURCE", "APPRAISALSOURCE", "SERIES", "SERIESID", "FREQUENCY", "GEOLEVEL", "GEONAME",
    "STATEPOSTAL", "STATEFIPS", "FIPS", "TRACT", "METRO", "PURPOSE", "YEAR", "QUARTER",
    "CHARACTERISTIC1", "CATEGORY1", "SUPPRESSED", "VALUE",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Two rows in the published layout; the second has a quoted category with commas,
# the shape that breaks the sampled CSV sniffer in the state file.
SAMPLE_CSV = (
    ",".join(PUBLISHED_COLUMNS) + "\n"
    "Enterprise,UAD,Median Appraised Value,MEDIAN,Quarterly,National,United States,,,,,,Both,2024,1,"
    "No Characteristic,All Appraisals,0,400000\n"
    "Enterprise,UAD,Median Appraised Value,MEDIAN,Quarterly,State,California,CA,06,,,,Both,2023,5,"
    "Condition Rating,\"C4, C5, or C6\",0,610000\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def test_fhfa_uad_is_a_public_domain_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["license_url"] == "https://www.fhfa.gov/about/fhfa-policies/website-privacy-policy"
    assert "neither endorsed nor certified by FHFA" in source["attribution"]
    assert "Federal Housing Finance Agency" in source["authority"]
    assert source["release"]["latest"]["source_release"] == "v3.3"
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(MEMBERS)
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_fhfa_uad_discovery_is_safe_and_parses_in_plain_duckdb() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    assert ";" not in discover_sql.rstrip().rstrip(";")

    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        (name, "read_csv", path, None) for name, path in MEMBERS.items()
    ]
    assert [json.loads(row[4]) for row in rows] == [{"quote": '"', "escape": '"'}] * 2


def test_fhfa_uad_reader_options_handle_quoted_commas(tmp_path: Path) -> None:
    sample = tmp_path / "UADAggs_sample.csv"
    sample.write_text(SAMPLE_CSV)
    rows = duckdb.connect().execute(
        "SELECT GEONAME, CATEGORY1, VALUE FROM read_csv(?, quote = '\"', escape = '\"') ORDER BY VALUE",
        [str(sample)],
    ).fetchall()
    assert rows == [("United States", "All Appraisals", 400000), ("California", "C4, C5, or C6", 610000)]


def test_fhfa_uad_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert set(table["columns_hint"]) <= set(PUBLISHED_COLUMNS)

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "v3.3"
        assert validation["compare"] == "exact"

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert "INSTALL zipfs FROM community; LOAD zipfs;" in direct_sql
        assert f"read_csv('{MEMBERS[table_id]}', quote = '\"', escape = '\"')" in direct_sql
        assert "zipfs" not in odd_sql
        assert odd_sql.startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {ref}\n" in odd_sql

        def tail(sql: str) -> str:
            select = sql[sql.index("SELECT") : sql.index("\n", sql.index("SELECT"))]
            return select + "\n" + sql[sql.index("WHERE") :]

        assert tail(direct_sql) == tail(odd_sql)
        assert "CHARACTERISTIC1 = 'No Characteristic'" in odd_sql
        assert f"LIMIT {validation['limit']};" in odd_sql


def test_fhfa_uad_warnings_cover_pitfalls() -> None:
    for table in _tables().values():
        warnings = "\n".join(table["warnings"])
        assert "No Characteristic" in warnings
        assert "QUARTER = 5" in warnings
        assert "v3.3" in warnings
        assert "neither endorsed nor certified by FHFA" in warnings
        for key in ("ask_for", "warnings"):
            assert all(isinstance(item, str) and len(item) > 10 for item in table[key]), (table["id"], key)
        assert all(isinstance(value, str) for value in table["columns_hint"].values())
    assert "81.6 MB" in "\n".join(_tables()["enterprise_sf_state"]["warnings"])


def test_fhfa_uad_is_classified_as_us_property_housing() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("property-housing", "us-national")
