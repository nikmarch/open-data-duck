from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.seafood-exports"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
# table id -> (SSB table, stub dimensions in CSV order, SSB measures in CSV order, labelled dimensions)
TABLES = {
    "salmon_exports_weekly": ("03024", ["VareGrupper2", "Tid"], ["Vekt", "Kilopris"], ["VareGrupper2"]),
    "seafood_exports_yearly": ("09283", ["VareGrupper1", "Land", "Tid"], ["Verdi", "Mengde1"], ["VareGrupper1", "Land"]),
    "seafood_exports_monthly": ("14720", ["VareGrupper1", "Land", "Tid"], ["Verdi", "Mengde1"], ["VareGrupper1", "Land"]),
}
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
    _, stub, measures, _ = TABLES[table_id]
    metadata = tmp_path / f"{table_id}.json"
    dimensions = {dimension: {"category": {"label": codes}} for dimension, codes in labels.items()}
    metadata.write_text(json.dumps({"dimension": dimensions}, ensure_ascii=False), encoding="utf-8")
    data = tmp_path / f"{table_id}.csv"
    header = ",".join(f'"{name}"' for name in [*stub, *measures])
    data.write_bytes("\r\n".join([header, *rows, ""]).encode())
    sql = sql.replace(metadata_url, str(metadata)).replace(f"'{data_url}'", f"'{data}'")
    result = duckdb.connect().sql(f"SELECT * FROM ({sql}) ORDER BY ALL")
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_ssb_seafood_exports_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["trade", "agriculture-food"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, *_ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_ssb_seafood_exports_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in load_registry(Path("registry/sources.yml"))["sources"]
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_seafood_exports_facades_request_the_whole_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, sql in _facades().items():
        ssb_table, stub, _, labelled = TABLES[name]
        metadata_url, data_url = _urls(sql)
        assert metadata_url == f"{API}{ssb_table}/metadata?lang=en"
        assert data_url.startswith(f"{API}{ssb_table}/data?")
        # A literal * makes DuckDB treat the URL as a glob.
        assert not set(data_url) & set("*[]")
        # The CSV columns are renamed by position, so stub fixes their order.
        assert parse_qs(urlsplit(data_url).query)["stub"] == [",".join(stub)]
        assert _selection(data_url) == dict.fromkeys([*stub, "ContentsCode"], "*")
        for dimension in labelled:
            assert f"$.dimension.{dimension}.category.label" in sql


def test_ssb_salmon_exports_weekly_facade_splits_the_week_code(tmp_path: Path) -> None:
    rows = _run_offline(
        tmp_path,
        "salmon_exports_weekly",
        {"VareGrupper2": {"01": "Fresh or chilled fish-farm bred salmon", "02": "Frozen fish-farm bred salmon"}},
        [
            '"01","2000U01",3728,30.98',
            '"01","2020U53",13597,54.01',
            '"02","2026U52",308,82.62',
            # A code that is missing in the metadata stays visible without a label.
            '"03","2026U52",1,..',
        ],
    )

    assert {(row["product_code"], row["product"]) for row in rows} == {
        ("01", "Fresh or chilled fish-farm bred salmon"),
        ("02", "Frozen fish-farm bred salmon"),
        ("03", None),
    }
    assert {row["week"]: (row["year"], row["week_number"]) for row in rows} == {
        "2000U01": (2000, 1), "2020U53": (2020, 53), "2026U52": (2026, 52),
    }  # fmt: skip
    by_key = {(row["product_code"], row["week"]): (row["tonnes"], row["nok_per_kg"]) for row in rows}
    assert by_key[("01", "2000U01")] == (3728, 30.98)
    assert by_key[("02", "2026U52")] == (308, 82.62)
    assert by_key[("03", "2026U52")] == (1, None)


def test_ssb_seafood_exports_yearly_facade_reads_nil_as_zero_and_hidden_as_null(tmp_path: Path) -> None:
    rows = _run_offline(
        tmp_path,
        "seafood_exports_yearly",
        {
            "VareGrupper1": {"000": "Total fish, crustaceans, molluscs and preparations thereof", "110": "Salmon", "310": "Shrimps"},
            "Land": {"00": "All countries", "03": "EU", "05": "Previously Comecon (-2011)", "PL": "Poland", "CS_": "Czechoslovakia (-1992)", "AF": "Afghanistan"},
        },
        [
            '"110","00","2025",124315,1413572',
            '"110","PL","2025",16460,211289',
            '"000","03","2025",95895,1284310',
            '"000","05","2012",.,.',
            '"310","00","2013",:,:',
            '"000","AF","2007",-,-',
            '"000","CS_","2007",0,0',
            # Rounded down to 0 million with a real weight.
            '"000","DZ","2010",0,1',
        ],
    )

    assert {row["partner_code"]: row["partner_level"] for row in rows} == {
        "00": "world", "03": "group", "05": "group", "PL": "country", "CS_": "country", "AF": "country", "DZ": "country",
    }  # fmt: skip
    by_key = {(row["species_code"], row["partner_code"], row["year"]): row for row in rows}
    assert (by_key[("110", "00", 2025)]["species"], by_key[("110", "00", 2025)]["partner"]) == ("Salmon", "All countries")
    assert (by_key[("110", "PL", 2025)]["value_nok_million"], by_key[("110", "PL", 2025)]["tonnes"]) == (16460, 211289)
    assert (by_key[("000", "05", 2012)]["value_nok_million"], by_key[("000", "05", 2012)]["tonnes"]) == (None, None)
    assert (by_key[("310", "00", 2013)]["value_nok_million"], by_key[("310", "00", 2013)]["tonnes"]) == (None, None)
    assert (by_key[("000", "AF", 2007)]["value_nok_million"], by_key[("000", "AF", 2007)]["tonnes"]) == (0, 0)
    assert (by_key[("000", "DZ", 2010)]["partner"], by_key[("000", "DZ", 2010)]["value_nok_million"], by_key[("000", "DZ", 2010)]["tonnes"]) == (None, 0, 1)


def test_ssb_seafood_exports_monthly_facade_splits_the_month_code(tmp_path: Path) -> None:
    rows = _run_offline(
        tmp_path,
        "seafood_exports_monthly",
        {
            "VareGrupper1": {"000": "Total fish, crustaceans, molluscs and preparations thereof", "110": "Salmon", "310": "Shrimps"},
            "Land": {"00": "All countries", "16": "EU exclusive United Kingdom", "PL": "Poland"},
        },
        [
            '"000","00","2026M01",14134,181439',
            '"110","PL","2026M11",1776,23536',
            '"000","16","2026M01",.,.',
            '"310","00","2026M11",:,:',
            '"110","00","2026M12",0,0',
            '"310","PL","2026M12",-,-',
        ],
    )

    assert {row["month"]: (row["year"], row["month_number"]) for row in rows} == {
        "2026M01": (2026, 1), "2026M11": (2026, 11), "2026M12": (2026, 12),
    }  # fmt: skip
    assert {row["partner_code"]: row["partner_level"] for row in rows} == {"00": "world", "16": "group", "PL": "country"}
    by_key = {(row["species_code"], row["partner_code"], row["month"]): row for row in rows}
    assert (by_key[("000", "00", "2026M01")]["value_nok_million"], by_key[("000", "00", "2026M01")]["tonnes"]) == (14134, 181439)
    assert by_key[("110", "PL", "2026M11")]["partner"] == "Poland"
    assert (by_key[("000", "16", "2026M01")]["value_nok_million"], by_key[("000", "16", "2026M01")]["tonnes"]) == (None, None)
    assert (by_key[("310", "00", "2026M11")]["species"], by_key[("310", "00", "2026M11")]["value_nok_million"]) == ("Shrimps", None)
    assert (by_key[("110", "00", "2026M12")]["value_nok_million"], by_key[("110", "00", "2026M12")]["tonnes"]) == (0, 0)
    assert (by_key[("310", "PL", "2026M12")]["value_nok_million"], by_key[("310", "PL", "2026M12")]["tonnes"]) == (0, 0)


def test_ssb_seafood_exports_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        ssb_table, stub, _, _ = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [url] = _urls(direct_sql)
        assert url.startswith(f"{API}{ssb_table}/data?")
        selection = _selection(url)
        assert selection.pop("ContentsCode") == "*"
        assert list(selection) == stub
        rows = 1
        for dimension, column in zip(stub, validation["order_by"], strict=True):
            values = selection[dimension].split(",")
            rows *= len(values)
            assert f"{dimension} AS {column}" in direct_sql
            quoted = values if column == "year" else [f"'{value}'" for value in values]
            assert f"{column} IN ({', '.join(quoted)})" in odd_sql
        assert validation["limit"] == rows
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ssb_seafood_exports_warns_about_its_traps() -> None:
    traps = {
        "salmon_exports_weekly": ("moves with the exchange rate", "cannot be summed", "week 53", "fillets, smoked salmon"),
        "seafood_exports_yearly": ("Filter partner_level", "regions overlap", "'000' is the total", "Shrimps ('310') are confidential", "NULL is not zero", "preliminary until"),
        "seafood_exports_monthly": ("holds 2026 only", "preliminary", "Filter partner_level", "'000' is the total", "no '-' here"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "30 requests per minute"):
            assert trap in warnings
