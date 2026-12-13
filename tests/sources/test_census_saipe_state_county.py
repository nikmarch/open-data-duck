from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "census.saipe-state-county"
TABLE_REF = "odd.census_saipe.latest.state_county_estimates"
FILE_URL_2025 = "https://www2.census.gov/programs-surveys/saipe/datasets/2025/2025-state-and-county/est25all.txt"
SELECTED_COLUMNS = "state_fips, county_fips, name, state_abbr, poverty_all_ages, poverty_pct_all_ages, median_household_income"
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Two real 2025 records (US row and an Alaska county) plus Kalawao County, HI,
# which publishes '.' for every measure. Lines are copied byte-for-byte from est25all.txt.
FIXTURE_LINES = [
    "00   0 39264183 38986818 39541548 11.8 11.7 11.9 10484141 10331459 10636823 14.8 14.6 15.0  7448175  7334286  7562064 14.2 14.0 14.4  84780  84565  84995 2768264 2713283 2823245 15.5 15.2 15.8 United States                                 US est25all.txt 20NOV2026",
    "02  13      690      453      927 19.8 13.0 26.6       35       19       51 15.6  8.4 22.8       26       13       39 15.3  7.8 22.8  83295  71918  94672                                        Aleutians East Borough                        AK est25all.txt 20NOV2026",
    "15   5        .        .        .   .    .    .         .        .        .   .    .    .         .        .        .   .    .    .       .      .      .                                        Kalawao County                                HI est25all.txt 20NOV2026",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovered_path(release: str = "2025") -> str:
    """Run discover_sql offline (it touches no network) and return the nested facade SQL."""
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.replace("{release}", release)).fetchall()
    assert len(rows) == 1
    name, reader, path, layer, reader_options = rows[0]
    assert name == "state_county_estimates"
    assert reader == "sql"
    assert layer is None
    assert reader_options is None
    return path


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.casefold()))


def test_saipe_declares_dynamic_year_fixed_width_sql_facade() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert "model-based estimates, not survey tabulations" in source["attribution"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source

    assert source["release"]["latest"]["url"] == "https://www2.census.gov/programs-surveys/saipe/datasets/"
    assert source["release"]["pinned"] == {"duckdb_setting": "census_saipe_year", "example": "2025"}
    assert source["discovery"]["namespace"] == "odd.census_saipe.latest"

    assert [t["id"] for t in source["tables"]] == ["state_county_estimates"]
    assert table["ref"] == TABLE_REF
    assert any("census_saipe_year" in item for item in table["ask_for"])
    for fragment in ["fixed-width", "double counts", "null on county rows", "confidence interval", "nominal", "3,196 rows"]:
        assert fragment in metadata, fragment
    assert "census.cartographic.county-boundaries" in metadata

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2025"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["county_fips"]
    assert validation["limit"] == 5
    assert f"read_csv('{FILE_URL_2025}'" in validation["direct_sql"]
    assert "delim = chr(1), quote = ''" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "ORDER BY county_fips" in sql
        assert "LIMIT 5" in sql
    assert SELECTED_COLUMNS in validation["odd_sql"]


def test_saipe_source_sql_is_sandbox_safe_and_resolves_year_urls() -> None:
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]
    resolve_sql = source["release"]["latest"]["resolve_sql"]

    assert "{release}" in discover_sql
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert ";" not in resolve_sql.rstrip().rstrip(";")
    assert not _tokens(discover_sql) & BLOCKED_SOURCE_SQL_TOKENS
    assert not _tokens(resolve_sql) & BLOCKED_SOURCE_SQL_TOKENS

    path = _discovered_path("2025")
    assert ";" not in path
    assert not _tokens(path) & BLOCKED_SOURCE_SQL_TOKENS
    assert f"read_csv('{FILE_URL_2025}'" in path
    assert "delim = chr(1), quote = '', columns = {'line': 'VARCHAR'}" in path
    older = _discovered_path("2010")
    assert "datasets/2010/2010-state-and-county/est10all.txt" in older
    assert "'2010' AS estimate_year" in older


def test_saipe_resolve_sql_picks_max_year_directory() -> None:
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    listing = '<a href="1989/">1989/</a> <a href="2024/">2024/</a> <a href="2025/">2025/</a> <a href="time-series/">x</a>'
    con = duckdb.connect()
    con.execute("CREATE TABLE listing AS SELECT ? AS content", [listing])
    offline = resolve_sql.replace(
        "read_text('https://www2.census.gov/programs-surveys/saipe/datasets/')", "listing"
    )
    assert offline != resolve_sql
    assert con.execute(offline).fetchall() == [("2025",)]


def test_saipe_facade_parses_documented_fixed_width_positions(tmp_path: Path) -> None:
    fixture = tmp_path / "est25all.txt"
    fixture.write_text("\n".join(FIXTURE_LINES) + "\n", encoding="ascii")
    path = _discovered_path("2025").replace(FILE_URL_2025, str(fixture))
    con = duckdb.connect()

    columns = [row[0] for row in con.execute(f"DESCRIBE ({path})").fetchall()]
    for hinted in _source()["tables"][0]["columns_hint"]:
        assert hinted in columns, hinted
    assert len(columns) == len(set(columns)) == 35

    rows = {
        row["geoid"]: row
        for row in (
            dict(zip(columns, values)) for values in con.execute(f"SELECT * FROM ({path})").fetchall()
        )
    }
    assert set(rows) == {"00000", "02013", "15005"}

    us = rows["00000"]
    assert us["geography_level"] == "us"
    assert us["name"] == "United States" and us["state_abbr"] == "US"
    assert (us["poverty_all_ages"], us["poverty_all_ages_ci_lower"], us["poverty_all_ages_ci_upper"]) == (39264183, 38986818, 39541548)
    assert us["poverty_pct_age_0_17"] == 14.8
    assert us["poverty_related_5_17"] == 7448175
    assert (us["median_household_income"], us["median_household_income_ci_upper"]) == (84780, 84995)
    assert (us["poverty_under_5"], us["poverty_pct_under_5_ci_upper"]) == (2768264, 15.8)
    assert us["file_tag"] == "est25all.txt 20NOV2026"

    county = rows["02013"]
    assert (county["state_fips"], county["county_fips"], county["geography_level"]) == ("02", "013", "county")
    assert county["name"] == "Aleutians East Borough"
    assert (county["poverty_all_ages"], county["poverty_pct_all_ages"], county["median_household_income"]) == (690, 19.8, 83295)
    assert (county["poverty_pct_related_5_17_ci_lower"], county["poverty_pct_related_5_17_ci_upper"]) == (7.8, 22.8)
    assert county["poverty_under_5"] is None

    kalawao = rows["15005"]
    assert kalawao["name"] == "Kalawao County"
    assert kalawao["poverty_all_ages"] is None
    assert kalawao["median_household_income"] is None
