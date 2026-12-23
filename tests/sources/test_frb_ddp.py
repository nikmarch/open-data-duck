from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "frb.ddp"
NAMESPACE = "odd.frb.latest"
BASE_URL = "https://www.federalreserve.gov/datadownload/Output.aspx?rel="
SUFFIX = "&lastobs=&from=&to=&filetype=csv&label=include&layout=seriescolumn&type=package"
PACKAGES = {
    "g19_consumer_credit_sa": f"{BASE_URL}G19&series=696245eb361e0a8bc89b8e5b01cc971b{SUFFIX}",
    "g19_terms_of_credit": f"{BASE_URL}G19&series=10264fd36110a9c4906bd99f1daccf29{SUFFIX}",
    "h15_treasury_constant_maturities": f"{BASE_URL}H15&series=bf17364827e38702b42a58cf8eaa3f78{SUFFIX}",
}
# Header row (6th line) of each package, in file order.
PUBLISHED_COLUMNS = {
    "g19_consumer_credit_sa": [
        "Time Period", "DTCTL_@%A_BA.M", "DTCTLR_@%A_BA.M", "DTCTLN_@%A_BA.M", "DTCTL.M", "DTCTLR.M",
        "DTCTLN.M", "DTCTL_XDF_BA.M", "DTCTLR_XDF_BA.M", "DTCTLN_XDF_BA.M",
    ],
    "g19_terms_of_credit": [
        "Time Period", "RIFLPBCIANM72_N.M", "RIFLPBCIANM60_N.M", "RIFLPBCIANM48_N.M", "RIFLPBCIPLM24_N.M",
        "RIFSPBCICC_N.M", "RIFSPBCICCI_N.M", "H0.RIFLPCFAN_N.M", "H0.DTCTLVNM_N.M", "H0.DTCTLVNL_N.M",
        "H0.DTCTLVNA_N.M", "DTCTLVENM_N.M", "RIELPCFAN_N.M", "DTCTLVENA_N.M",
    ],
    "h15_treasury_constant_maturities": [
        "Time Period", "RIFLGFCM01_N.B", "RIFLGFCM03_N.B", "RIFLGFCM06_N.B", "RIFLGFCY01_N.B", "RIFLGFCY02_N.B",
        "RIFLGFCY03_N.B", "RIFLGFCY05_N.B", "RIFLGFCY07_N.B", "RIFLGFCY10_N.B", "RIFLGFCY20_N.B", "RIFLGFCY30_N.B",
    ],
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(table_id: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == table_id)


def test_frb_ddp_is_a_keyless_public_domain_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.federalreserve.gov/disclaimer.htm"
    assert "Board of Governors of the Federal Reserve System" in source["attribution"]
    assert "public domain" in source["attribution"]
    assert "Data Download Program" in source["authority"]
    assert source["release"]["latest"]["url"] == "https://www.federalreserve.gov/datadownload/"
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(PACKAGES)
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{table_id}" for table_id in PACKAGES]
    for key in ("description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"):
        assert key not in source, key


def test_frb_ddp_discover_sql_has_no_blocked_tokens() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert ";" not in discover_sql.rstrip().rstrip(";")
    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS


def test_frb_ddp_discovery_skips_metadata_rows_and_types_every_series() -> None:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()

    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        (name, "read_csv", url, None) for name, url in PACKAGES.items()
    ]
    for name, _, _, _, options in rows:
        parsed = json.loads(options)
        assert parsed["skip"] == 5
        assert parsed["header"] is True
        assert parsed["nullstr"] == ["ND", ""]
        assert list(parsed["columns"]) == PUBLISHED_COLUMNS[name]
        expected_period = "DATE" if name.startswith("h15") else "VARCHAR"
        assert parsed["columns"]["Time Period"] == expected_period
        assert {value for key, value in parsed["columns"].items() if key != "Time Period"} == {"DOUBLE"}


def test_frb_ddp_reader_options_read_a_package_shaped_file(tmp_path: Path) -> None:
    """skip = 5 lands on the "Time Period" header and ND becomes NULL, as in the live package."""
    sample = tmp_path / "FRB_H15.csv"
    sample.write_text(
        '"Series Description","Market yield 3-month","Market yield 10-year"\n'
        '"Unit:","Percent:_Per_Year","Percent:_Per_Year"\n'
        '"Multiplier:","1","1"\n'
        '"Currency:","NA","NA"\n'
        '"Unique Identifier:","H15/H15/RIFLGFCM03_N.B","H15/H15/RIFLGFCY10_N.B"\n'
        '"Time Period","RIFLGFCM03_N.B","RIFLGFCY10_N.B"\n'
        "2025-12-01,3.81,4.09\n"
        "2025-12-25,ND,ND\n"
        "2025-12-26,3.70,\n",
        encoding="utf-8",
    )
    sql = (
        f"SELECT * FROM read_csv('{sample}', skip = 5, header = true, nullstr = ['ND', ''], "
        "columns = {'Time Period': 'DATE', 'RIFLGFCM03_N.B': 'DOUBLE', 'RIFLGFCY10_N.B': 'DOUBLE'})"
    )
    rows = duckdb.connect().execute(sql).fetchall()
    assert [(str(r[0]), r[1], r[2]) for r in rows] == [
        ("2025-12-01", 3.81, 4.09),
        ("2025-12-25", None, None),
        ("2025-12-26", 3.7, None),
    ]


def test_frb_ddp_validation_pairs_use_settled_periods() -> None:
    expected_filters = {
        "g19_consumer_credit_sa": "WHERE \"Time Period\" BETWEEN '2019-01' AND '2019-06'",
        "g19_terms_of_credit": "WHERE \"Time Period\" BETWEEN '2019-01' AND '2019-12'",
        "h15_treasury_constant_maturities": "WHERE \"Time Period\" BETWEEN DATE '2025-12-01' AND DATE '2025-12-05'",
    }
    for table_id, url in PACKAGES.items():
        table = _table(table_id)
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["Time Period"]
        assert f"read_csv('{url}', skip = 5, header = true" in validation["direct_sql"]
        assert "INSTALL httpfs; LOAD httpfs;" in validation["direct_sql"]
        assert validation["odd_sql"].startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        for sql in (validation["direct_sql"], validation["odd_sql"]):
            assert expected_filters[table_id] in sql
            assert 'ORDER BY "Time Period"' in sql
            assert f"LIMIT {validation['limit']};" in sql


def test_frb_ddp_columns_hints_are_published_headers() -> None:
    """The source-contract canary checks every columns_hint key as a real column name."""
    for table_id, columns in PUBLISHED_COLUMNS.items():
        hint = _table(table_id)["columns_hint"]
        assert set(hint) <= set(columns), table_id
        assert "Time Period" in hint
        assert all(isinstance(value, str) for value in hint.values())


def test_frb_ddp_warnings_cover_quoting_nd_revisions_and_overlap() -> None:
    sa = "\n".join(_table("g19_consumer_credit_sa")["warnings"]).casefold()
    assert "double-quote" in sa
    assert "millions of usd" in sa
    assert "revises" in sa
    assert "fred.series-observations" in sa
    assert "re-hashes" in sa

    terms = "\n".join(_table("g19_terms_of_credit")["warnings"]).casefold()
    assert "quarterly" in terms and "nd" in terms

    h15 = "\n".join(_table("h15_treasury_constant_maturities")["warnings"]).casefold()
    assert "nd" in h15 and "null" in h15
    assert "treasury.daily-par-yield-curve" in h15


def test_frb_ddp_warnings_are_strings_not_split_lists() -> None:
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and len(item) > 10 for item in items), (table["id"], key)


def test_frb_ddp_is_classified_as_us_finance_fiscal() -> None:
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("finance-fiscal", "us-national")
