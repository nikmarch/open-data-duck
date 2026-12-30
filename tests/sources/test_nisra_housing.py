from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry


CUBE_URL = "https://ws-data.nisra.gov.uk/public/api.restful/PxStat.Data.Cube_API.ReadDataset/{}/CSV/1.0/en"
CUBES = {
    "house_price_index": "LPSHPI01",
    "house_price_statistics": "NIDHPSSTLGD",
    "housing_stock": "NIHSLGD",
}
# Published rows; the files have a UTF-8 BOM, CRLF line ends and quote every cell.
SAMPLES = {
    "house_price_index": (
        '"STATISTIC","Statistic Label","TLIST(Q1)","Quarter","LGD2014","Local Government District","UNIT","VALUE"\r\n'
        '"SP","Standardised Price","2005Q1","2005Q1","N09000002","Armagh City, Banbridge and Craigavon","Pounds Sterling (£)","99340.28563"\r\n'
    ),
    "house_price_statistics": (
        '"STATISTIC","Statistic Label","TLIST(A1)","Year","LGD2014","Local Government District","SALETYPE","Sale type","UNIT","VALUE"\r\n'
        '"VS","Verified sales","2005","2005","N09000001","Antrim and Newtownabbey","1","Existing dwelling","Number","2210"\r\n'
    ),
    "housing_stock": (
        '"STATISTIC","Statistic Label","TLIST(A1)","Year","LGD2014","Local Government District","ACCTYPE","Accommodation type","UNIT","VALUE"\r\n'
        '"HSNGSTCK","Housing stock","2008","2008","N09000001","Antrim and Newtownabbey","1","Apartment","Number","5442"\r\n'
    ),
}
EXPECTED = {
    "house_price_index": (
        "SP",
        "Standardised Price",
        "2005Q1",
        "N09000002",
        "Armagh City, Banbridge and Craigavon",
        "Pounds Sterling (£)",
        99340.28563,
    ),
    "house_price_statistics": (
        "VS",
        "Verified sales",
        2005,
        "N09000001",
        "Antrim and Newtownabbey",
        "1",
        "Existing dwelling",
        "Number",
        2210,
    ),
    "housing_stock": (
        "HSNGSTCK",
        "Housing stock",
        2008,
        "N09000001",
        "Antrim and Newtownabbey",
        "1",
        "Apartment",
        "Number",
        5442,
    ),
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "nisra.housing")


def test_source_is_ogl_and_skips_the_empty_head_response() -> None:
    source = _source()
    assert source["license_url"] == "https://www.nisra.gov.uk/crown-copyright"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert source["discovery"]["force_download"] is True
    assert [table["id"] for table in source["tables"]] == list(CUBES)


def test_readers_rename_and_type_every_column(tmp_path: Path) -> None:
    source = _source()
    tables = {table["id"]: table for table in source["tables"]}
    con = duckdb.connect()
    rows = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert [row[0] for row in rows] == list(CUBES)

    for name, reader, sql, _layer, _options in rows:
        assert reader == "sql"
        url = CUBE_URL.format(CUBES[name])
        assert url in sql
        sample = tmp_path / f"{name}.csv"
        sample.write_bytes(SAMPLES[name].encode("utf-8-sig"))
        result = con.execute(sql.replace(url, str(sample)))
        assert [column[0] for column in result.description] == list(tables[name]["columns_hint"])
        assert result.fetchall() == [EXPECTED[name]]


def test_tables_warn_about_mixed_units_and_totals() -> None:
    warnings = {table["id"]: " ".join(table["warnings"]) for table in _source()["tables"]}
    assert "Always filter statistic" in warnings["house_price_index"]
    assert "no Northern Ireland row" in warnings["house_price_statistics"]
    assert "All is the total" in warnings["housing_stock"]
