from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "scb.housing"
NAMESPACE = "odd.scb_housing.latest"
# table id -> (SCB table, data requests per read)
TABLES = {
    "rents_by_municipality": ("TAB4590", 1),
    "dwelling_stock": ("TAB824", 2),
    "completed_dwellings": ("TAB4193", 1),
}
SCB_MAX_CELLS = 150_000
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [reader for _, reader, _ in rows] == ["sql"] * len(TABLES)
    return {name: sql for name, _, sql in rows}


def _urls(sql: str) -> tuple[list[str], list[str]]:
    """The (data, area name) request URLs in the SQL."""
    urls = re.findall(r"'(https://[^']+)'", sql)
    names = [url for url in urls if "outputFormatParams=UseCodesAndTexts&" in url]
    return [url for url in urls if url not in names], names


def _run_offline(tmp_path: Path, table_id: str, data: list[str], names: str) -> list[dict]:
    """Run the real facade SQL with every request replaced by a local latin-1 file."""
    sql = _facades()[table_id]
    data_urls, name_urls = _urls(sql)
    for index, (url, text) in enumerate(zip([*data_urls, *name_urls], [*data, names], strict=True)):
        path = tmp_path / f"{table_id}_{index}.csv"
        path.write_bytes(text.replace("\n", "\r\n").encode("latin-1"))
        sql = sql.replace(f"'{url}'", f"'{path}'")
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY ALL")
    columns = [column[0] for column in result.description]
    assert columns == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(columns, row)) for row in result.fetchall()]


def test_scb_housing_is_a_cc0_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "SE"}]
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert all(scb_table in source["attribution"] for scb_table, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {table["id"]: table["ref"] for table in source["tables"]} == {
        table_id: f"{NAMESPACE}.{table_id}" for table_id in TABLES
    }


def test_scb_housing_facades_request_the_whole_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    facades = _facades()
    assert list(facades) == list(TABLES)
    for table_id, sql in facades.items():
        scb_table, requests = TABLES[table_id]
        data, names = _urls(sql)
        assert (len(data), len(names)) == (requests, 1)
        for url in [*data, *names]:
            assert f"/api/v2/tables/{scb_table}/data?" in url
            # A literal * makes DuckDB treat the URL as a glob.
            assert not set(url) & set("*[]")
        for url in data:
            query = parse_qs(urlsplit(url).query)
            narrowed = {key for key, value in query.items() if key.startswith("valueCodes[") and value != ["*"]}
            assert narrowed == ({"valueCodes[Tid]"} if table_id == "dwelling_stock" else set())


def test_scb_housing_splits_the_stock_below_the_cell_cap() -> None:
    data, _ = _urls(_facades()["dwelling_stock"])
    years = [parse_qs(urlsplit(url).query)["valueCodes[Tid]"] for url in data]

    assert years == [["to(2007)"], ["from(2008)"]]
    cells_per_year = 312 * 4 * 4
    assert cells_per_year * 36 > SCB_MAX_CELLS
    assert cells_per_year * (2007 - 1990 + 1) < SCB_MAX_CELLS
    # Room until 2037.
    assert cells_per_year * (2037 - 2008 + 1) < SCB_MAX_CELLS


def test_scb_housing_rents_facade_names_areas_and_keeps_gaps(tmp_path: Path) -> None:
    rows = _run_offline(
        tmp_path,
        "rents_by_municipality",
        [
            '"Region","Hyresuppg","Tid","000000J4","000000J3","000000RZ","000000MQ"\n'
            '"00","Ah_kvm","2026",1483,7,1540,5\n'
            '"01","Mh_kvm","2026",140,1,145,1\n'
            '"0117","Ah_kvm","2016",..,..,1100,40\n'
        ],
        '"Region - region","Hyresuppg - rental data","Tid - year","000000J4 - Median rent in rented dwellings"\n'
        '"00 - 00 Sweden","Ah_kvm - Annual rent per square metre","2026 - 2026",1483\n'
        '"01 - 01 Stockholm county","Ah_kvm - Annual rent per square metre","2026 - 2026",1700\n'
        '"0117 - 0117 Österåker","Ah_kvm - Annual rent per square metre","2026 - 2026",..\n',
    )

    assert [tuple(row.values()) for row in rows] == [
        ("00", "Sweden", "country", "Ah_kvm", "2026", 1483, 7, 1540, 5),
        ("01", "Stockholm county", "county", "Mh_kvm", "2026", 140, 1, 145, 1),
        ("0117", "Österåker", "municipality", "Ah_kvm", "2016", None, None, 1100, 40),
    ]


def test_scb_housing_building_types_match_between_tables(tmp_path: Path) -> None:
    header = '"Region","Hustyp","Upplatelseform","Tid","N"\n'
    names = (
        '"Region - region","Hustyp - type of building","Upplatelseform - tenure","Tid - year","N - Number"\n'
        '"00 - 00 Sweden","X - x","1 - rented dwellings","2025 - 2025",1\n'
    )
    stock = _run_offline(
        tmp_path,
        "dwelling_stock",
        [
            header + '"00","SMÅHUS","3","2007",10\n"00","FLERBOST","1","2007",20\n',
            header + '"00","ÖVRHUS","ÖVRIGT","2008",0\n"00","SPEC","2","2008",30\n',
        ],
        names,
    )
    completed = _run_offline(
        tmp_path, "completed_dwellings", [header + '"00","SMÅHUS","3","2025",4\n"00","FLERBO","1","2025",5\n'], names
    )

    def labels(rows: list[dict]) -> set[tuple]:
        keys = ("building_type_code", "building_type", "tenure_code", "tenure", "year", "dwellings")
        return {tuple(row[key] for key in keys) for row in rows}

    assert labels(stock) == {
        ("SMÅHUS", "one- or two-dwelling buildings", "3", "owner-occupied", "2007", 10),
        ("FLERBOST", "multi-dwelling buildings", "1", "rented", "2007", 20),
        ("ÖVRHUS", "other buildings", "ÖVRIGT", "data missing", "2008", 0),
        ("SPEC", "special housing", "2", "tenant-owned", "2008", 30),
    }
    assert labels(completed) == {
        ("SMÅHUS", "one- or two-dwelling buildings", "3", "owner-occupied", "2025", 4),
        ("FLERBO", "multi-dwelling buildings", "1", "rented", "2025", 5),
    }


def test_scb_housing_validation_pairs_select_the_same_slice() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql
        [url], names = _urls(direct_sql)
        assert names == []
        assert f"/{TABLES[table_id][0]}/data?" in url
        for key, [codes] in parse_qs(urlsplit(url).query).items():
            if key.startswith("valueCodes[") and key != "valueCodes[ContentsCode]" and codes != "*":
                assert all(f"'{code}'" in odd_sql for code in codes.split(","))
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_scb_housing_warns_about_units_levels_and_breaks() -> None:
    traps = {
        "rents_by_municipality": ("Always filter rent_type", "new monthly rent", "margin of error", "heating and water"),
        "dwelling_stock": ("Break in 2013", "counted three times", "not on the code", "150,000 cells"),
        "completed_dwellings": ("New buildings only", "counted three times", "not on the code", "8 percent"),
    }
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        assert table["rows_estimate"] > 0
        for trap in traps[table_id]:
            assert trap in warnings
