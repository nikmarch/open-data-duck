from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "imos.nrmn.reef-life-survey"
FISH_REF = "odd.imos.latest.rls_fish_surveys"
SITES_REF = "odd.imos.latest.rls_sites"
FISH_HEADER = (
    "FID,survey_id,country,area,ecoregion,realm,location,site_code,site_name,latitude,longitude,survey_date,depth,"
    "program,visibility,hour,survey_latitude,survey_longitude,method,block,phylum,class,order,family,species_name,"
    "reporting_name,size_class,total,biomass"
)
SITES_HEADER = (
    "FID,country,area,location,site_code,site_name,old_site_codes,latitude,longitude,realm,province,ecoregion,"
    "lat_zone,programs,geom"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _urls(sql: str) -> list[str]:
    return re.findall(r"'(https://[^']+)'", sql)


def _fish_row(fid: str, survey_id: int, date: str) -> str:
    return (
        f"{fid},{survey_id},Australia,Tasmania,Cape Howe,Temperate Australasia,Kent Group,KG-S23,"
        f'"Hogan Island, North",-39.22,146.99,{date},5.1,ATRC,17,,,,1,1,Chordata,Actinopterygii,Perciformes,'
        "Labridae,Notolabrus tetricus,Notolabrus tetricus,20,1,244.5328"
    )


def _write_years(tmp_path: Path, rows: dict[int, list[str]]) -> str:
    """The fish facade with each year's URL replaced by a local file whose name keeps the year."""
    sql = _facades()["rls_fish_surveys"]
    for year, url in enumerate(_urls(sql), start=1992):
        fixture = tmp_path / f"{year}-12-31.csv"
        fixture.write_text("\r\n".join([FISH_HEADER, *rows.get(year, [])]) + "\r\n", encoding="utf-8")
        sql = sql.replace(f"'{url}'", f"'{fixture}'")
    assert "https://" not in sql
    return sql


def test_imos_reef_life_survey_is_a_no_key_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"][0] == "oceans-marine"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert "Attribution 4.0" in source["attribution"] and "NCRIS" in source["attribution"]
    assert [table["ref"] for table in source["tables"]] == [FISH_REF, SITES_REF]


def test_imos_fish_facade_sends_one_request_per_year() -> None:
    urls = _urls(_facades()["rls_fish_surveys"])

    assert len(urls) == dt.date.today().year - 1992 + 1
    assert urls[0].endswith("survey_date%20DURING%201991-12-31T23:59:59Z/1992-12-31T23:59:59Z")
    assert all("typeName=imos:ep_m1_public_data&" in url for url in urls)
    # The AODN firewall answers 403 to quoted dates joined with AND.
    assert not any("BETWEEN" in url or "%27" in url for url in urls)


def test_imos_fish_facade_keeps_each_day_once(tmp_path: Path) -> None:
    new_year_eve = _fish_row("a", 1, "2015-12-31")
    sql = _write_years(tmp_path, {2015: [new_year_eve], 2016: [new_year_eve, _fish_row("b", 2, "2016-01-01")]})

    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY survey_id")
    columns = [column[0] for column in result.description]
    rows = [dict(zip(columns, row, strict=True)) for row in result.fetchall()]

    assert columns == list(_source()["tables"][0]["columns_hint"])
    assert [(row["survey_year"], row["survey_id"], row["survey_date"]) for row in rows] == [
        (2015, 1, dt.date(2015, 12, 31)),
        (2016, 2, dt.date(2016, 1, 1)),
    ]
    assert rows[0]["site_name"] == "Hogan Island, North"
    assert rows[0]["hour"] is None
    assert (rows[0]["size_class"], rows[0]["total"], rows[0]["biomass"]) == (20.0, 1, 244.5328)


def test_imos_survey_year_filter_reads_one_file(tmp_path: Path) -> None:
    sql = _write_years(tmp_path, {2000: [_fish_row("a", 1, "2000-06-26")]})
    connection = duckdb.connect()

    query = f"SELECT count(*) FROM ({sql}) WHERE survey_year = 2000"
    assert connection.execute(query).fetchone() == (1,)
    # Any other file would fail to parse, so success proves the year filter skipped it.
    for fixture in tmp_path.glob("*.csv"):
        if fixture.name != "2000-12-31.csv":
            fixture.write_text(f"{FISH_HEADER}\r\nbroken\r\n", encoding="utf-8")
    assert connection.execute(query).fetchone() == (1,)


def test_imos_sites_facade_drops_server_columns(tmp_path: Path) -> None:
    sql = _facades()["rls_sites"]
    (url,) = _urls(sql)
    fixture = tmp_path / "sites.csv"
    fixture.write_text(
        f"{SITES_HEADER}\r\n"
        'x.1,Australia,Tasmania,Kent Group,KG-S23,Hogan Island,"KT22,NT7,",-39.22,146.99,Temperate Australasia,'
        'Southeast Australian Shelf,Cape Howe,Temperate,"ATRC, RLS",POINT (146.99 -39.22)\r\n',
        encoding="utf-8",
    )

    result = duckdb.connect().execute(sql.replace(url, str(fixture)))
    assert [column[0] for column in result.description] == list(_source()["tables"][1]["columns_hint"])
    (row,) = result.fetchall()
    assert row[3:8] == ("KG-S23", "Hogan Island", "KT22,NT7,", -39.22, 146.99)
    assert row[-1] == "ATRC, RLS"


def test_imos_validation_pairs_and_warnings() -> None:
    fish, sites = _source()["tables"]
    for table in (fish, sites):
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "survey_year = 2000" in fish["validations"][0]["odd_sql"]

    warnings = "\n".join(fish["warnings"])
    assert "Always filter survey_year" in warnings
    assert "no zero rows" in warnings
    assert "non-profit purposes" in warnings
