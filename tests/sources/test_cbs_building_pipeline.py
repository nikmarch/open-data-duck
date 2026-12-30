from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "cbs.building-pipeline"
NAMESPACE = "odd.cbs_building_pipeline.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata/82211NED/"
USES = ["T001419", "A045364", "A045365"]
DWELLING_TYPES = ["T001100", "ZW10290", "ZW10340", "ZW25809"]
LISTS = {
    "region_code": "RegioS",
    "use_code": "Gebruiksfunctie",
    "dwelling_type_code": "Woningtype",
    "period_code": "Perioden",
}
MEASURES = [
    "VerblijfsobjectenInDePijplijnTotaal_1", "BouwGestartPijplijn_2", "Vergunningspijplijn_3",
    "TotaalInDePijplijn2Jaar_4", "BouwGestartPijplijn2Jaar_5", "Vergunningspijplijn2Jaar_6",
    "TotaalInDePijplijn5Jaar_7", "BouwGestartPijplijn5Jaar_8", "Vergunningspijplijn5Jaar_9",
]  # fmt: skip
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _slice(period: str, use: str, dwelling_type: str) -> str:
    condition = (
        f"substring(Perioden,0,6) eq '{period}' and Gebruiksfunctie eq '{use}' and Woningtype eq '{dwelling_type}'"
    )
    return f"{BASE_URL}TypedDataSet?$format=json&$filter={condition.replace(' ', '%20').replace(chr(39), '%27')}"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"].rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _urls(sql: str) -> list[str]:
    return re.findall(r"'(https://[^']+)'", sql)


def _rows(table_id: str, sql: str, where: str = "true") -> list[dict]:
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) WHERE {where}")
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(names, row)) for row in result.fetchall()]


def _local_pipeline(tmp_path: Path, answers: dict[str, list[dict]]) -> str:
    """The facade SQL over local files that keep the URL's query string as file name.

    Slices without an answer have no file, so reading one fails.
    """
    for url, rows in answers.items():
        fixture = tmp_path / url.removeprefix(BASE_URL).replace("?", "_")
        fixture.write_text(json.dumps({"odata.metadata": "x", "value": rows}), encoding="utf-8")
    sql = _paths()["building_pipeline"]
    for url in _urls(sql):
        if url not in answers:
            sql = sql.replace(f"'{url}', ", "").replace(f", '{url}'", "")
    return sql.replace(f"{BASE_URL}TypedDataSet?", f"{tmp_path}/TypedDataSet_")


def _fact(period: str, region: str, values: list[int | None]) -> dict:
    return {"ID": 1, "RegioS": region, "Perioden": period, **dict(zip(MEASURES, values))}


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # The host answers 404 to HEAD.
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == ["building_pipeline", "building_pipeline_codes"]


def test_validation_pairs_use_facades() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert BASE_URL in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]


def test_discovery_is_safe_and_reads_every_slice() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    paths = _paths()
    for sql in (discover_sql, *paths.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS

    # A missing slice would silently drop homes.
    urls = _urls(paths["building_pipeline"])
    last_year = max(int(re.search(r"%27(\d{4})(?:JJ|KW|MM)%27", url).group(1)) for url in urls)
    assert last_year >= 2026
    assert len(urls) == len(set(urls))
    assert set(urls) == {
        _slice(f"{year}{frequency}", use, dwelling_type)
        for year in range(2015, last_year + 1)
        for frequency in ("JJ", "KW", "MM")
        for use in USES
        for dwelling_type in DWELLING_TYPES
    }
    assert set(_urls(paths["building_pipeline_codes"])) == {f"{BASE_URL}{name}?$format=json" for name in LISTS.values()}


def test_pipeline_maps_periods_regions_and_measures(tmp_path: Path) -> None:
    values = list(range(1, 10))
    sql = _local_pipeline(
        tmp_path,
        {
            _slice("2025JJ", "A045364", "T001100"): [_fact("2025JJ00", "NL01  ", values)],
            _slice("2025KW", "A045365", "ZW10290"): [_fact("2025KW02", "LD01  ", values)],
            _slice("2024MM", "T001419", "ZW10340"): [
                _fact("2024MM02", "PV27  ", values),
                _fact("2024MM12", "CR23  ", values),
                # A municipality that does not exist in the period stays NULL, not zero.
                _fact("2024MM02", "GM0457", [None] * 9),
            ],
            # A year without data yet.
            _slice("2026MM", "A045364", "T001100"): [],
        },
    )
    rows = {row["region_code"]: list(row.values()) for row in _rows("building_pipeline", sql)}
    assert rows == {
        "NL01": [2025, "year", "2025JJ00", dt.date(2025, 12, 31), "country", "NL01", "A045364", "T001100", *values],
        "LD01": [2025, "quarter", "2025KW02", dt.date(2025, 6, 30), "part_of_country", "LD01", "A045365", "ZW10290", *values],
        "PV27": [2024, "month", "2024MM02", dt.date(2024, 2, 29), "province", "PV27", "T001419", "ZW10340", *values],
        "CR23": [2024, "month", "2024MM12", dt.date(2024, 12, 31), "corop", "CR23", "T001419", "ZW10340", *values],
        "GM0457": [2024, "month", "2024MM02", dt.date(2024, 2, 29), "municipality", "GM0457", "T001419", "ZW10340", *[None] * 9],
    }  # fmt: skip


def test_slice_filters_prune_requests(tmp_path: Path) -> None:
    wanted = _slice("2025JJ", "A045364", "T001100")
    others = [
        _slice("2024JJ", "A045364", "T001100"),
        _slice("2025MM", "A045364", "T001100"),
        _slice("2025JJ", "A045365", "T001100"),
        _slice("2025JJ", "A045364", "ZW10290"),
    ]
    sql = _local_pipeline(
        tmp_path, {url: [_fact("2025JJ00", "NL01  ", list(range(1, 10)))] for url in (wanted, *others)}
    )
    # Broken files prove that the pruned slices are never read.
    for url in others:
        (tmp_path / url.removeprefix(BASE_URL).replace("?", "_")).write_text("{broken", encoding="utf-8")
    where = "year = 2025 AND frequency = 'year' AND use_code = 'A045364' AND dwelling_type_code = 'T001100'"
    [row] = _rows("building_pipeline", sql, where)
    assert row["in_pipeline"] == 1


def test_codes_are_trimmed_and_labelled(tmp_path: Path) -> None:
    sql = _paths()["building_pipeline_codes"]
    for name in LISTS.values():
        row = {"Key": "X  ", "Title": f"{name} ", "Description": "Voorlopige cijfers" if name == "Perioden" else ""}
        if name == "Perioden":
            row["Status"] = "Voorlopig"
        else:
            row["CategoryGroupID"] = None
        fixture = tmp_path / f"{name}.json"
        fixture.write_text(json.dumps({"odata.metadata": "x", "value": [row]}), encoding="utf-8")
        sql = sql.replace(f"'{BASE_URL}{name}?$format=json'", f"'{fixture}'")
    rows = _rows("building_pipeline_codes", sql)
    assert {tuple(row.values()) for row in rows} == {
        (dimension, "X", name, "Voorlopige cijfers" if name == "Perioden" else None)
        for dimension, name in LISTS.items()
    }


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_tables()["building_pipeline"]["warnings"])
    assert "Do not add periods together" in warnings
    assert "Filter year, frequency, use_code and dwelling_type_code" in warnings
    assert "started building less than 2 years ago" in warnings
    assert "provisional" in warnings
    assert "NULL counts in the years it did not exist" in warnings
