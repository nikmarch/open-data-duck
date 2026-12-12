from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry

REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "noaa.gml.mauna-loa-co2"
TABLE_REF = "odd.noaa_gml.latest.co2_monthly_mlo"
CSV_URL = "https://gml.noaa.gov/webdata/ccgg/trends/co2/co2_mm_mlo.csv"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_noaa_gml_mauna_loa_co2_declares_sql_facade_over_comment_header_csv() -> None:
    source = _source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("NOAA Global Monitoring Laboratory")
    assert source["license_url"] == "https://gml.noaa.gov/ccgg/trends/data.html"
    assert "Lan, X., Tans, P. and K.W. Thoning" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == CSV_URL
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == "odd.noaa_gml.latest"

    assert table["id"] == "co2_monthly_mlo"
    assert table["ref"] == TABLE_REF
    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["year", "month"]
    assert validation["limit"] == 5
    assert validation["direct_sql"].lstrip().startswith("INSTALL httpfs;\nLOAD httpfs;")
    assert f"read_csv_auto('{CSV_URL}', comment = '#')" in validation["direct_sql"]
    assert '"decimal date" AS decimal_date' in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "SELECT year, month, decimal_date, average, deseasonalized" in validation["odd_sql"]
    assert '"decimal date"' not in validation["odd_sql"]
    assert "ORDER BY year DESC, month DESC" in validation["direct_sql"]
    assert "ORDER BY year DESC, month DESC" in validation["odd_sql"]


def test_noaa_gml_mauna_loa_co2_discovery_renames_decimal_date_inside_sql_reader() -> None:
    """The published header has a column named "decimal date" (with a space).
    The facade uses a `reader: sql` wrapper so users get `decimal_date`
    without quoting, and the comment = '#' header option is carried inside
    the wrapped read_csv_auto call with doubled single quotes."""
    source = _source()
    discover_sql = source["discovery"]["discover_sql"]

    assert "'sql' AS reader" in discover_sql
    assert "'co2_monthly_mlo' AS name" in discover_sql
    assert '"decimal date" AS decimal_date' in discover_sql
    assert f"read_csv_auto(''{CSV_URL}'', comment = ''#'')" in discover_sql
    # Outer discovery query must be a single statement; the nested SQL string
    # must not carry its own statement terminator.
    assert discover_sql.strip().count(";") == 1
    assert discover_sql.strip().endswith("AS path;")


def test_noaa_gml_mauna_loa_co2_columns_hint_matches_facade_schema() -> None:
    """The source-contract canary compares columns_hint keys against the live
    facade schema, so hints must use the facade's renamed column names."""
    source = _source()
    table = source["tables"][0]
    hints = table["columns_hint"]

    assert list(hints) == [
        "year",
        "month",
        "decimal_date",
        "average",
        "deseasonalized",
        "ndays",
        "sdev",
        "unc",
    ]
    assert "decimal date" not in hints

    warnings = "\n".join(table["warnings"]).casefold()
    assert "comment = '#'" in warnings
    assert "decimal_date" in warnings
    assert "-9.99" in warnings
    assert "preliminary" in warnings
    assert "824 rows" in warnings

    ask_for = "\n".join(table["ask_for"]).casefold()
    assert "deseasonalized" in ask_for
    assert "sentinel" in ask_for
