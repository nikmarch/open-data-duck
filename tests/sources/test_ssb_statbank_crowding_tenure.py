from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.crowding-tenure"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
# table id -> (SSB table, SSB dimensions in the order of the key columns, SSB measures)
TABLES = {
    "crowding_by_area": ("14903", ["Region", "Trangboddhet", "Tid"], ["Husholdning", "HusholdningProsent"]),
    "crowding_by_household_type": ("14910", ["Region", "Trangboddhet", "HusholdType", "Tid"], ["Husholdning", "HusholdningProsent"]),
    "crowding_by_income": ("14912", ["Region", "Trangboddhet", "Inntektsgruppe", "Tid"], ["Husholdning", "HusholdningProsent"]),
    "crowding_by_immigrant_background": ("14906", ["Region", "Trangboddhet", "InnvandrLandbakgr", "Tid"], ["Personer", "PersonerProsent"]),
    "tenure_by_building_type": ("14897", ["Region", "EierStatus", "BygnType", "Tid"], ["Husholdning", "HusholdningProsent"]),
}
# Dimension sizes on 2027-01-02, to check that every table stays below SSB's cell cap in one request.
SIZES = {
    "crowding_by_area": [418, 4, 11],
    "crowding_by_household_type": [126, 4, 10, 11],
    "crowding_by_income": [126, 4, 11, 11],
    "crowding_by_immigrant_background": [126, 4, 4, 11],
    "tenure_by_building_type": [126, 4, 7, 11],
}
SSB_MAX_CELLS = 800_000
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
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    return {name: sql for name, _, sql in rows}


def _urls(sql: str) -> list[str]:
    return re.findall(r"'(https://[^']+)'", sql)


def _selection(url: str) -> dict[str, str]:
    query = parse_qs(urlsplit(url).query)
    return {key[len("valueCodes[") : -1]: value for key, [value] in query.items() if key.startswith("valueCodes[")}


def _run_offline(tmp_path: Path, table_id: str, labels: dict[str, dict[str, str]], rows: list[str]) -> list[dict]:
    """Run the real facade SQL on a local metadata file and a local CSV file."""
    sql = _facades()[table_id]
    metadata_url, data_url = _urls(sql)
    _, dimensions, measures = TABLES[table_id]
    metadata = tmp_path / f"{table_id}.json"
    dimension = {name: {"category": {"label": names}} for name, names in labels.items()}
    metadata.write_text(json.dumps({"dimension": dimension}, ensure_ascii=False), encoding="utf-8")
    header = ",".join(f'"{name}"' for name in [*dimensions, *measures])
    data = tmp_path / f"{table_id}.csv"
    data.write_bytes("\r\n".join([header, *rows, ""]).encode())
    sql = sql.replace(metadata_url, str(metadata)).replace(f"'{data_url}'", f"'{data}'")
    result = duckdb.connect().sql(f"SELECT * FROM ({sql}) ORDER BY ALL")
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_ssb_crowding_tenure_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["property-housing"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, _, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_ssb_crowding_tenure_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in load_registry(Path("registry/sources.yml"))["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_crowding_tenure_facades_request_the_whole_table_once() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, sql in _facades().items():
        ssb_table, dimensions, _ = TABLES[name]
        metadata_url, data_url = _urls(sql)
        assert metadata_url == f"{API}{ssb_table}/metadata?lang=en"
        assert data_url.startswith(f"{API}{ssb_table}/data?")
        # A literal * makes DuckDB treat the URL as a glob.
        assert not set(data_url) & set("*[]")
        # The CSV columns are renamed by position, so stub fixes their order.
        assert parse_qs(urlsplit(data_url).query)["stub"] == [",".join(dimensions)]
        assert _selection(data_url) == dict.fromkeys([*dimensions, "ContentsCode"], "*")


def test_ssb_crowding_tenure_rows_match_the_cubes_and_stay_below_the_cell_cap() -> None:
    for name, table in _tables().items():
        rows = 1
        for size in SIZES[name]:
            rows *= size
        assert table["rows_estimate"] == rows
        assert rows * 2 < SSB_MAX_CELLS


def test_ssb_crowding_by_area_facade_separates_four_area_levels_and_keeps_dots_null(tmp_path: Path) -> None:
    levels = {"0": "country", "03": "county", "0301": "municipality", "030101a": "urban_district", "110301": "urban_district"}
    labels = {
        "Region": {code: f"Area {code}" for code in levels},
        "Trangboddhet": {"_T": "Total", "1": "Live in crowded dwelling, few rooms and sq.m."},
    }
    rows = _run_offline(
        tmp_path,
        "crowding_by_area",
        labels,
        [*(f'"{code}","_T","2025",100,100.0' for code in levels), '"0","1","2025",7,6.6', '"0301","1","2025",.,.', '"99","1","2025",3,0.1'],
    )

    assert {row["region_code"]: row["area_level"] for row in rows if row["crowding_code"] == "_T"} == levels
    assert {row["crowding"] for row in rows} == {"Total", "Live in crowded dwelling, few rooms and sq.m."}
    crowded = {row["region_code"]: (row["region"], row["households"], row["percent"]) for row in rows if row["crowding_code"] == "1"}
    assert crowded == {
        ("0"): ("Area 0", 7, 6.6),
        # SSB prints a dot where the count is 0 or withheld.
        ("0301"): ("Area 0301", None, None),
        # A code that is missing in the metadata stays visible without a label.
        ("99"): (None, 3, 0.1),
    }


def test_ssb_crowding_breakdown_facades_label_the_group_column(tmp_path: Path) -> None:
    cases = {
        "crowding_by_household_type": ("HusholdType", "household_type_code", "household_type", "1-2", " Housholds total", "households"),
        "crowding_by_income": ("Inntektsgruppe", "income_group_code", "income_group", "0EU", "Low income, EU", "households"),
        "crowding_by_immigrant_background": ("InnvandrLandbakgr", "background_code", "background", "TO", "Total", "persons"),
    }
    for table_id, (dimension, code_column, label_column, code, label, count_column) in cases.items():
        labels = {
            "Region": {"0": "The whole country", "4601": "Bergen"},
            "Trangboddhet": {"2": "Live in spacious dwelling, many rooms and sq.m."},
            # SSB indents some labels with a space.
            dimension: {code: label},
        }
        rows = _run_offline(tmp_path, table_id, labels, [f'"0","2",\"{code}\","2015",2026370,87.8', f'"4601","2","{code}","2025",.,.'])

        assert [(row["region"], row["area_level"], row[code_column], row[label_column], row["year"], row[count_column], row["percent"]) for row in rows] == [
            ("The whole country", "country", code, label.strip(), 2015, 2026370, 87.8),
            ("Bergen", "municipality", code, label.strip(), 2025, None, None),
        ]


def test_ssb_tenure_facade_labels_tenure_and_building_type(tmp_path: Path) -> None:
    labels = {
        "Region": {"0301": "Oslo - Oslove"},
        "EierStatus": {"0": "Total", "2": "Part- / share holder"},
        "BygnType": {"1b": "Dwellings total", "14b": "Multi-dwelling building", "UOPP": "Unknown type of building"},
    }
    rows = _run_offline(
        tmp_path,
        "tenure_by_building_type",
        labels,
        ['"0301","0","1b","2025",355767,100.0', '"0301","2","14b","2025",104061,41.6', '"0301","2","UOPP","2025",.,.'],
    )

    assert [tuple(row.values()) for row in rows] == [
        ("0301", "Oslo - Oslove", "municipality", "0", "Total", "1b", "Dwellings total", 2025, 355767, 100.0),
        ("0301", "Oslo - Oslove", "municipality", "2", "Part- / share holder", "14b", "Multi-dwelling building", 2025, 104061, 41.6),
        ("0301", "Oslo - Oslove", "municipality", "2", "Part- / share holder", "UOPP", "Unknown type of building", 2025, None, None),
    ]


def test_ssb_crowding_tenure_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        ssb_table, dimensions, measures = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [url] = _urls(direct_sql)
        assert url.startswith(f"{API}{ssb_table}/data?")
        assert parse_qs(urlsplit(url).query)["stub"] == [",".join(dimensions)]
        selection = _selection(url)
        assert selection.pop("ContentsCode") == "*"
        assert list(selection) == dimensions
        rows = 1
        for dimension, column in zip(dimensions, validation["order_by"], strict=True):
            values = selection[dimension].split(",")
            assert "*" not in values
            rows *= len(values)
            assert f"{dimension} AS {column}" in direct_sql
            quoted = values if column == "year" else [f"'{value}'" for value in values]
            assert f"{column} IN ({', '.join(quoted)})" in odd_sql
        assert validation["limit"] == rows
        # The measures are the last two columns, renamed the same way on both sides.
        count_column = "persons" if measures[0] == "Personer" else "households"
        assert f"{measures[0]} AS {count_column}, {measures[1]} AS percent" in direct_sql
        assert f", {count_column}, percent\n" in odd_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ssb_crowding_tenure_warns_about_its_traps() -> None:
    traps = {
        "crowding_by_area": ("counted several times", "Eurostat", "Do not treat unknown as spacious", "no 0 values", "rounds small counts"),
        "crowding_by_household_type": ("Two totals are rows", "not the share of the type", "110 municipalities", "no 0 values"),
        "crowding_by_income": ("groups overlap", "Never sum across income_group_code", "110 municipalities", "no 0 values"),
        "crowding_by_immigrant_background": ("counts people, not households", "Two totals are rows", "110 municipalities"),
        "tenure_by_building_type": ("Two totals are rows", "add freeholders", "not the share of the building type", "110 municipalities", "no 0 values"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "30 requests per minute", "Smoke sample on"):
            assert trap in warnings, (name, trap)
