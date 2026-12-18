from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "moi_lvr.sales"
NAMESPACE = "odd.moi_lvr.latest"
TABLE_REF = f"{NAMESPACE}.sales"
SEASON_URL = "https://plvr.land.moi.gov.tw/DownloadSeason?season=115S3&type=zip&fileName=lvr_landcsv.zip"
ZIP_GLOB = f"zip://{SEASON_URL}/*_lvr_land_a.csv"
EXPECTED_COLUMNS = {
    "city_code", "district", "transaction_target", "address", "land_area_m2", "urban_zoning",
    "non_urban_zoning", "non_urban_land_use", "transaction_date", "transaction_date_roc",
    "parcel_building_parking_counts", "floors_transferred", "total_floors", "building_type", "main_use",
    "main_building_material", "completion_date", "completion_date_roc", "building_area_m2", "rooms",
    "living_rooms", "bathrooms", "has_partitions", "has_management_organization", "total_price_twd",
    "unit_price_twd_per_m2", "parking_type", "parking_area_m2", "parking_price_twd", "remark", "serial_no",
    "main_building_area_m2", "auxiliary_building_area_m2", "balcony_area_m2", "elevator", "transfer_no",
}
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}
# Header row, English translation row, then two data rows, as in the upstream per-city CSVs.
SAMPLE_CSV = (
    "\ufeff鄉鎮市區,交易標的,土地位置建物門牌,土地移轉總面積平方公尺,都市土地使用分區,非都市土地使用分區,"
    "非都市土地使用編定,交易年月日,交易筆棟數,移轉層次,總樓層數,建物型態,主要用途,主要建材,建築完成年月,"
    "建物移轉總面積平方公尺,建物現況格局-房,建物現況格局-廳,建物現況格局-衛,建物現況格局-隔間,有無管理組織,"
    "總價元,單價元平方公尺,車位類別,車位移轉總面積平方公尺,車位總價元,備註,編號,主建物面積,附屬建物面積,"
    "陽台面積,電梯,移轉編號\n"
    "The villages and towns urban district,transaction sign,x,x,x,x,x,transaction year month and day,x,x,x,x,x,x,"
    "x,x,x,x,x,x,x,total price NTD,x,x,x,x,the note,serial number,x,x,x,elevator,transaction number\n"
    "大安區,房地(土地+建物),臺北市大安區某路１號,20.5,住,,,1150507,土地1建物1車位0,四層,五層,"
    "公寓(5樓含以下無電梯),住家用,鋼筋混凝土造,0650600,101.59,3,2,1,有,無,17500000,172261,,0.0,0,,"
    "RPOOMLKKOHLGFFA67DA,80.1,5.2,6.3,無,\n"
    "北投區,土地,北投區某段１地號,99.0,住,,,0110704,土地1建物0車位0,,,其他,,,,0.0,0,0,0,無,無,"
    "1000000,,,0.0,0,,RPXXXXX,0.0,0.0,0.0,,\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_path() -> str:
    con = duckdb.connect()
    [(name, reader, path)] = con.execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("sales", "sql")
    return path


def test_moi_lvr_is_an_ogdl_taiwan_zipfs_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://data.gov.tw/license"
    assert "內政部地政司" in source["authority"]
    assert "Open Government Data License, version 1.0" in source["attribution"]
    assert "115S3" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["latest"]["url"] == SEASON_URL
    assert [table["id"] for table in source["tables"]] == ["sales"]


def test_moi_lvr_discovery_is_safe_source_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert "'sales' AS name" in discover_sql
    assert "'sql' AS reader" in discover_sql
    # The native source-SQL validator rejects semicolons, even inside string literals.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")
    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS

    path = _facade_path()
    assert f"read_csv('{ZIP_GLOB}', header = true, all_varchar = true, filename = true)" in path
    assert "\"編號\" <> 'serial number'" in path
    duckdb.connect().extract_statements(path)


def test_moi_lvr_facade_maps_a_local_season_csv(tmp_path: Path) -> None:
    csv_path = tmp_path / "a_lvr_land_a.csv"
    csv_path.write_text(SAMPLE_CSV, encoding="utf-8")
    path = _facade_path().replace(f"'{ZIP_GLOB}'", f"'{tmp_path.as_posix()}/*_lvr_land_a.csv'")

    con = duckdb.connect()
    con.execute(f"CREATE TABLE sales AS {path}")
    columns = {row[0]: row[1] for row in con.execute("DESCRIBE sales").fetchall()}
    assert set(columns) == EXPECTED_COLUMNS
    assert columns["transaction_date"] == "DATE"
    assert columns["total_price_twd"] == "BIGINT"
    assert columns["building_area_m2"] == "DOUBLE"
    assert columns["rooms"] == "INTEGER"

    rows = con.execute(
        "SELECT city_code, district, transaction_date::VARCHAR, completion_date, total_price_twd, "
        "unit_price_twd_per_m2, rooms, serial_no FROM sales ORDER BY serial_no"
    ).fetchall()
    # The English translation row is dropped; ROC 1150507 is 2026-05-07 and 0110704 is 1922-07-04.
    # A completion date with day 00 (0650600) stays NULL rather than failing the scan.
    assert rows == [
        ("a", "大安區", "2026-05-07", None, 17500000, 172261, 3, "RPOOMLKKOHLGFFA67DA"),
        ("a", "北投區", "1922-07-04", None, 1000000, None, 0, "RPXXXXX"),
    ]


def test_moi_lvr_validation_pair_is_pinned_to_one_season() -> None:
    [table] = _source()["tables"]
    assert table["ref"] == TABLE_REF
    assert table["rows_basis"] == "full"
    assert set(table["columns_hint"]) == EXPECTED_COLUMNS
    [validation] = table["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["source_release"] == "115S3"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["serial_no"]
    assert validation["limit"] == 5
    assert f"'{ZIP_GLOB}'" in validation["direct_sql"]
    assert "INSTALL zipfs FROM community" in validation["direct_sql"]
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "ORDER BY serial_no" in sql
        assert "LIMIT 5" in sql


def test_moi_lvr_warnings_cover_season_and_mixed_rows() -> None:
    [table] = _source()["tables"]
    warnings = "\n".join(table["warnings"])
    assert "registration date, not transaction date" in warnings
    assert "115S4" in warnings
    assert "441-byte" in warnings
    assert "特殊關係" in warnings
    assert "serial number" in warnings
    assert all(isinstance(item, str) for item in table["warnings"] + table["ask_for"])
