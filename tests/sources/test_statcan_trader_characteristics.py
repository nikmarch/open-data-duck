from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "statcan.trader-characteristics"
NAMESPACE = "odd.statcan_trader_characteristics.latest"
ZIP_BASE = "https://www150.statcan.gc.ca/n1/tbl/csv/"
PRODUCT_IDS = {
    "exporters_by_country": "12100104",
    "importers_by_country": "12100114",
    "exporters_by_metro": "12100137",
    "exporters_by_size_industry": "12100094",
    "exporters_by_related_party": "12100158",
}
# Publisher dimension headers between "Estimates" and "UOM", and the facade names.
DIMENSIONS = {
    "exporters_by_country": {"Country of destination": "destination"},
    "importers_by_country": {"Country": "origin"},
    "exporters_by_metro": {"Partner countries": "partner_countries"},
    "exporters_by_size_industry": {
        "Enterprise employment size": "employment_size",
        "North American Industry Classification System (NAICS)": "industry",
    },
    "exporters_by_related_party": {"Country of destination": "destination", "Related party status": "related_party"},
}
TYPES = {"year": "INTEGER", "value": "BIGINT"}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _member(table_id: str) -> str:
    pid = PRODUCT_IDS[table_id]
    return f"zip://{ZIP_BASE}{pid}-eng.zip/{pid}.csv"


def _facade_over(table_id: str, tmp_path: Path, *rows: str) -> duckdb.DuckDBPyRelation:
    """Run the facade SQL over a local CSV laid out like the publisher's file."""
    dimensions = "".join(f'"{header}",' for header in DIMENSIONS[table_id])
    header = (
        f'"REF_DATE","GEO","DGUID","Estimates",{dimensions}"UOM","UOM_ID","SCALAR_FACTOR","SCALAR_ID",'
        '"VECTOR","COORDINATE","VALUE","STATUS","SYMBOL","TERMINATED","DECIMALS"'
    )
    fixture = tmp_path / "table.csv"
    fixture.write_text("\ufeff" + "\n".join([header, *rows]) + "\n", encoding="utf-8")
    sql = _paths()[table_id]
    assert sql.count(_member(table_id)) == 1
    return duckdb.connect().sql(sql.replace(_member(table_id), str(fixture)))


def _row(table_id: str, value: str, status: str = "", measure: str = "Value of exports") -> str:
    members = ",".join('"Member"' for _ in DIMENSIONS[table_id])
    scale = "units" if measure.startswith("Number") else "thousands"
    return (
        f'"2025","Canada","2021A000011124","{measure}",{members},"Dollars","81","{scale}","3",'
        f'"v1","1.1.1","{value}","{status}","","","0"'
    )


def test_source_is_open_government_licence_with_one_zip_per_table() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"][0] == "trade"
    assert [area["code"] for area in source["geography"]] == ["CA"]
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    for part in (
        "12-10-0094-01", "12-10-0104-01", "12-10-0114-01", "12-10-0137-01", "12-10-0158-01",
        "Open Government Licence – Canada", "Changes:",
    ):  # fmt: skip
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE

    assert list(_tables()) == list(PRODUCT_IDS) == list(_paths())
    for table_id, table in _tables().items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert _member(table_id) in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]


def test_source_sql_is_allowed() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    for sql in (discover_sql, *_paths().values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_facade_columns_and_types(table_id: str, tmp_path: Path) -> None:
    result = _facade_over(table_id, tmp_path, _row(table_id, "12"))
    expected = ["year", "geography", "dguid", "measure", *DIMENSIONS[table_id].values(), "value", "scale", "status", "vector"]
    assert result.columns == expected == list(_tables()[table_id]["columns_hint"])
    for column, column_type in zip(result.columns, map(str, result.types)):
        assert column_type == TYPES.get(column, "VARCHAR")


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_missing_values_are_null_with_a_status_and_zero_stays_zero(table_id: str, tmp_path: Path) -> None:
    result = _facade_over(
        table_id,
        tmp_path,
        _row(table_id, "0"),
        _row(table_id, "", "F", "Number of exporting establishments"),
        _row(table_id, "", ".."),
        _row(table_id, "", "0s"),
    )
    assert result.project("value, scale, status").fetchall() == [
        (0, "thousands", None),
        (None, "units", "F"),
        (None, "thousands", ".."),
        (None, "thousands", "0s"),
    ]


@pytest.mark.parametrize("table_id", PRODUCT_IDS)
def test_a_text_marker_in_value_fails_instead_of_becoming_null(table_id: str, tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _facade_over(table_id, tmp_path, _row(table_id, "F")).fetchall()


def test_warnings_cover_the_easy_misreadings() -> None:
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    for text in warnings.values():
        assert "Always filter measure" in text
        assert "community zipfs" in text
        assert "linked to a business in the Business Register" in text
    for table_id in ("exporters_by_country", "importers_by_country", "exporters_by_related_party"):
        assert "Never add business counts across" in warnings[table_id]
        assert "Do not compare the two counts" in warnings[table_id] or "Do not read NULL as zero" in warnings[table_id]
    assert "stops at 2023" in warnings["importers_by_country"]
    assert "'Canada' is a real origin" in warnings["importers_by_country"]
    assert "counted once, in its own area" in warnings["exporters_by_metro"]
    assert "Do not sum all employment sizes or all industries" in warnings["exporters_by_size_industry"]
    assert "Before 2021 the related-party split exists only for the United States" in warnings["exporters_by_related_party"]
    # Establishment and enterprise counts are different things in different tables.
    for table_id in ("exporters_by_country", "exporters_by_metro"):
        assert "counts establishments" in warnings[table_id]
    for table_id in ("exporters_by_size_industry", "exporters_by_related_party"):
        assert "counts enterprises" in warnings[table_id]
