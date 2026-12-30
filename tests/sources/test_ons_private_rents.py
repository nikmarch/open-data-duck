from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "ons.private-rents"
TABLE_REF = "odd.ons_private_rents.latest.private_rents"
DATASET = "/economy/inflationandpriceindices/datasets/priceindexofprivaterentsukmonthlypricestatistics"
PAGE_URL = f"https://www.ons.gov.uk{DATASET}"
CATEGORIES = {
    "": "",
    " one bed": "_one_bed",
    " two bed": "_two_bed",
    " three bed": "_three_bed",
    " four or more bed": "_four_plus_bed",
    " detached": "_detached",
    " semidetached": "_semidetached",
    " terraced": "_terraced",
    " flat maisonette": "_flat",
}
MEASURES = {
    "Index": "rent_index",
    "Monthly change": "monthly_change_pct",
    "Annual change": "annual_change_pct",
    "Rental price": "average_rent_gbp",
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _path(tmp_path: Path, file_name: str = "rents10.xlsx") -> str:
    fixture = tmp_path / "edition.json"
    fixture.write_text(json.dumps({"downloads": [{"file": file_name}], "type": "dataset"}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"].replace("{release}", "18november2026")
    url = f"{PAGE_URL}/18november2026/data"
    assert sql.count(url) == 1
    [(name, reader, path)] = duckdb.connect().execute(sql.replace(url, str(fixture))).fetchall()
    assert (name, reader) == ("private_rents", "sql")
    return path


def _upstream(code: str, name: str, region: str, **figures: str) -> dict[str, str]:
    """One sheet row as text. Each figure is its column number unless the test gives another value."""
    row = {"Time period": "46327", "Area code": code, "Area name": name, "Region or country name": region}
    columns = [f"{measure}{category}" for category in CATEGORIES for measure in MEASURES]
    row.update({column: str(number) for number, column in enumerate(columns, start=5)})
    return {**row, **figures}


def _read(tmp_path: Path, upstream: dict[str, str]) -> dict:
    """Run the facade SQL on one upstream row plus an empty sheet row, as text like read_xlsx returns it."""
    connection = duckdb.connect()
    columns = ", ".join(f'"{name}" VARCHAR' for name in upstream)
    connection.execute(f"CREATE TABLE sheet ({columns})")
    marks = ", ".join("?" * len(upstream))
    connection.execute(f"INSERT INTO sheet VALUES ({marks})", list(upstream.values()))
    connection.execute(f"INSERT INTO sheet VALUES ({marks})", [None] * len(upstream))
    sql, count = re.subn(r"read_xlsx\([^)]*\)", "sheet", _path(tmp_path))
    assert count == 1
    result = connection.execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_table()["columns_hint"])
    [row] = result.fetchall()
    return dict(zip(names, row))


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    for part in ("Office for National Statistics", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["force_download"] is True


def test_validation_pair_uses_the_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["ref"] == validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    # The file URL changes every month, so the control looks it up too.
    assert f"{PAGE_URL}/data" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_xlsx" not in validation["odd_sql"]


def test_release_is_the_newest_edition_by_date(tmp_path: Path) -> None:
    # In text order 21october2026 is the last of these. The list order must not matter.
    folders = ["18november2026", "21october2026", "16december2026", "17december2025", "historicalseries"]
    fixture = tmp_path / "data.json"
    fixture.write_text(json.dumps({"datasets": [{"uri": f"{DATASET}/{folder}"} for folder in folders]}), encoding="utf-8")
    sql = _source()["release"]["latest"]["resolve_sql"]
    assert sql.count(f"{PAGE_URL}/data") == 1
    assert duckdb.connect().execute(sql.replace(f"{PAGE_URL}/data", str(fixture))).fetchall() == [("16december2026",)]


def test_discovery_takes_the_file_name_from_the_edition(tmp_path: Path) -> None:
    path = _path(tmp_path)
    assert (
        f"read_xlsx('https://www.ons.gov.uk/file?uri={DATASET}/18november2026/rents10.xlsx', "
        "sheet = 'Table 1', range = 'A3:AN1048576', header = true, all_varchar = true)"
    ) in path
    for sql in (_source()["discovery"]["discover_sql"], _source()["release"]["latest"]["resolve_sql"], path):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_every_figure_lands_in_its_own_column(tmp_path: Path) -> None:
    upstream = _upstream("E08000003", "Manchester", "North West")
    row = _read(tmp_path, upstream)
    assert row["month"] == datetime.date(2026, 11, 1)
    assert (row["area_code"], row["area_name"], row["region_or_country"]) == ("E08000003", "Manchester", "North West")
    for category, suffix in CATEGORIES.items():
        for measure, column in MEASURES.items():
            assert row[f"{column}{suffix}"] == float(upstream[f"{measure}{category}"])
    assert isinstance(row["average_rent_gbp"], int)


@pytest.mark.parametrize(
    ("code", "region", "area_type"),
    [
        ("K02000001", "[z]", "uk"),
        ("K03000001", "[z]", "great britain"),
        ("E92000001", "[z]", "country"),
        ("N92000002", "[z]", "country"),
        ("E12000007", "[z]", "region"),
        ("E06000001", "North East", "local authority"),
        ("E09000002", "London", "local authority"),
        ("W06000015", "Wales", "local authority"),
        ("S33000009", "Scotland", "rental market area"),
        ("[z]", "Northern Ireland", "rental market area"),
        ("X99000001", "[z]", None),
    ],
)
def test_area_type_and_missing_area_labels(tmp_path: Path, code: str, region: str, area_type: str | None) -> None:
    row = _read(tmp_path, _upstream(code, "Somewhere", region))
    assert row["area_type"] == area_type
    assert row["area_code"] == (None if code == "[z]" else code)
    assert row["region_or_country"] == (None if region == "[z]" else region)


def test_not_available_marker_is_null_and_other_text_fails(tmp_path: Path) -> None:
    missing = {"Rental price": "[x]", "Annual change flat maisonette": "[x]"}
    row = _read(tmp_path, _upstream("N92000002", "Northern Ireland", "[z]", **missing))
    assert row["average_rent_gbp"] is None
    assert row["annual_change_pct_flat"] is None
    assert row["rent_index"] is not None
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, _upstream("N92000002", "Northern Ireland", "[z]", **{"Rental price": "[c]"}))


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_table()["warnings"])
    for part in (
        "do not add or average across them",
        "not the asking rents",
        "no figures for the latest two months",
        "not its 32 councils",
        "official statistics in development",
    ):
        assert part in warnings
