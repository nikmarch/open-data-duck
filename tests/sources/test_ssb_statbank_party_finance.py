from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb

from odd.registry import load_registry


SOURCE_ID = "ssb.statbank.party-finance"
NAMESPACE = "odd.ssb_statbank.latest"
API = "https://data.ssb.no/api/pxwebapi/v2/tables/"
# table id -> (SSB table, SSB dimensions in the order of the key columns, value columns of the CSV)
TABLES = {
    "party_accounts": ("11233", ["Regnskapsp", "PolitParti", "Tid"], ["Partifinans", "Finansiering"]),
    "costs_by_activity": ("11319", ["Aktivitet", "PolitParti", "Tid"], ["Partifinans"]),
    "state_support": ("10601", ["PolitParti", "Tid"], ["GrunnOgStemmestotte", "StotteUngdomsorg"]),
    "campaign_donations": (
        "10198",
        ["PolitPartiLag", "Tid"],
        ["BidragIalt", "Privatpersoner", "OrganisasjonArbLiv", "BidragKommersielle", "BidragAndre"],
    ),
}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _registry() -> list[dict]:
    return load_registry(Path("registry/sources.yml"))["sources"]


def _source() -> dict:
    return next(source for source in _registry() if source["id"] == SOURCE_ID)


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
    metadata, data = tmp_path / f"{table_id}.json", tmp_path / f"{table_id}.csv"
    dimension = {name: {"category": {"label": names}} for name, names in labels.items()}
    metadata.write_text(json.dumps({"dimension": dimension}, ensure_ascii=False), encoding="utf-8")
    _, dimensions, values = TABLES[table_id]
    data.write_bytes("\r\n".join([",".join(f'"{name}"' for name in [*dimensions, *values]), *rows, ""]).encode())
    result = duckdb.connect().sql(sql.replace(metadata_url, str(metadata)).replace(data_url, str(data)))
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_ssb_party_finance_is_a_cc_by_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["elections", "finance-fiscal"]
    assert source["geography"] == [{"level": "country", "code": "NO"}]
    assert source["license_url"] == "https://www.ssb.no/en/diverse/lisens"
    assert "CC BY 4.0" in source["attribution"]
    assert all(ssb_table in source["attribution"] for ssb_table, _, _ in TABLES.values())
    assert source["discovery"]["namespace"] == NAMESPACE
    assert {name: table["ref"] for name, table in _tables().items()} == {name: f"{NAMESPACE}.{name}" for name in TABLES}


def test_ssb_party_finance_refs_do_not_clash_with_other_ssb_sources() -> None:
    refs = [
        table["ref"]
        for source in _registry()
        if source.get("discovery", {}).get("namespace") == NAMESPACE
        for table in source["tables"]
    ]
    assert len(refs) == len(set(refs))


def test_ssb_party_finance_facades_request_the_whole_table() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().removesuffix(";")
    assert ";" not in discover_sql
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    for name, sql in _facades().items():
        ssb_table, dimensions, _ = TABLES[name]
        metadata_url, data_url = _urls(sql)
        # Codes differ between tables, so the labels must come from the table being read.
        assert metadata_url == f"{API}{ssb_table}/metadata?lang=en"
        assert data_url.startswith(f"{API}{ssb_table}/data?")
        # A literal * makes DuckDB treat the URL as a glob.
        assert not set(data_url) & set("*[]")
        assert _selection(data_url) == dict.fromkeys([*dimensions, "ContentsCode"], "*")
        # The CSV columns are renamed by position, so stub fixes their order.
        assert parse_qs(urlsplit(data_url).query)["stub"] == [",".join(dimensions)]


def test_ssb_party_finance_reads_nil_as_zero_and_missing_as_null(tmp_path: Path) -> None:
    labels = {"Regnskapsp": {"A": "Income, total", "A.1": "Government subsidy, total", "A.3.3": "Unions", "C": "Result"}, "PolitParti": {"01": "Labour Party", "55": "Red Party"}}
    rows = _run_offline(
        tmp_path,
        "party_accounts",
        labels,
        [
            '"A","01","2025",270015403,100.0',
            '"A.1","01","2025",159239520,59.0',
            '"A.3.3","01","2025",47612043,17.6',
            '"C","01","2025",-1192568,-0.4',
            '"A.3.3","01","2016",20776,-',
            '"A.1","55","2005",.,.',
            '"A","130","2015",..,..',
            '"A","133","2025",:,:',
            '"A.3.3","55","2016",-,-',
        ],
    )
    by_key = {(row["item_code"], row["party_code"], row["year"]): row for row in rows}

    labour = by_key[("A.1", "01", 2025)]
    assert labour["item"] == "Government subsidy, total"
    assert labour["party"] == "Labour Party"
    assert (labour["amount_nok"], labour["percent_of_income"], labour["value_status"]) == (159239520, 59.0, None)
    assert by_key[("C", "01", 2025)]["amount_nok"] == -1192568
    # The per cent column can be nil while the amount is a number: 0.0, not NULL.
    assert (by_key[("A.3.3", "01", 2016)]["amount_nok"], by_key[("A.3.3", "01", 2016)]["percent_of_income"]) == (20776, 0.0)
    # Each SSB symbol gets its own status, and only '-' is a number.
    assert {key: (row["amount_nok"], row["percent_of_income"], row["value_status"]) for key, row in by_key.items() if row["value_status"]} == {
        ("A.1", "55", 2005): (None, None, "not_applicable"),
        ("A", "130", 2015): (None, None, "not_available"),
        ("A", "133", 2025): (None, None, "confidential"),
        ("A.3.3", "55", 2016): (0, 0.0, "nil"),
    }
    # Unknown codes keep their rows without a label.
    assert by_key[("A", "130", 2015)]["party"] is None
    assert {row["item_code"]: row["item_level"] for row in rows} == {"A": 1, "A.1": 2, "A.3.3": 3, "C": 1}


def test_ssb_party_finance_labels_costs_and_support(tmp_path: Path) -> None:
    [campaign, missing] = _run_offline(
        tmp_path,
        "costs_by_activity",
        {"Aktivitet": {"D.3": "Election campaign's costs"}, "PolitParti": {"01": "Labour Party", "130": "The Alliance"}},
        ['"D.3","01","2025",70058225', '"D.3","130","2015",.'],
    )
    assert (campaign["activity"], campaign["party"], campaign["amount_nok"], campaign["value_status"]) == ("Election campaign's costs", "Labour Party", 70058225, None)
    assert (missing["party"], missing["amount_nok"], missing["value_status"]) == ("The Alliance", None, "not_applicable")

    [total, nil, youth_missing] = _run_offline(
        tmp_path,
        "state_support",
        {"PolitParti": {"00": "Total", "44": "Coastal Party"}},
        ['"00","2025",564707701,46303274', '"44","2020",-,.', '"00","2018",444890084,..'],
    )
    assert (total["party"], total["support_nok"], total["youth_support_nok"], total["value_status"]) == ("Total", 564707701, 46303274, None)
    assert (nil["support_nok"], nil["youth_support_nok"], nil["value_status"]) == (0, None, "nil")
    # value_status describes the support column only.
    assert (youth_missing["support_nok"], youth_missing["youth_support_nok"], youth_missing["value_status"]) == (444890084, None, None)


def test_ssb_party_finance_classifies_campaign_donation_units(tmp_path: Path) -> None:
    units = {
        "9000000": ("All parties", "all_parties", False, "00"),
        "9040000": ("Labour Party, total", "party", False, "04"),
        "0040000": ("Labour Party, main organisation", "national", False, "04"),
        "0040300": ("Labour Party Oslo", "county", False, "04"),
        "0040104": ("Labour Party Moss", "local", False, "04"),
        "1040000": ("Labour Party Youths' organization", "national", True, "04"),
        "1040100": ("Labour Party Youths' organisation in Østfold", "county", True, "04"),
    }
    rows = _run_offline(
        tmp_path,
        "campaign_donations",
        {"PolitPartiLag": {code: label for code, (label, _, _, _) in units.items()}},
        [f'"{code}","2025",100,40,30,20,10' for code in units if code != "9000000"] + ['"9000000","2025",7920000,1450000,150000,6320000,-'],
    )

    assert {row["unit_code"]: (row["unit"], row["unit_level"], row["youth"], row["party_number"]) for row in rows} == units
    by_code = {row["unit_code"]: row for row in rows}
    assert (by_code["0040104"]["total_nok"], by_code["0040104"]["private_nok"], by_code["0040104"]["employer_labour_org_nok"], by_code["0040104"]["commercial_nok"], by_code["0040104"]["other_nok"]) == (100, 40, 30, 20, 10)
    # '-' is nil: 0, so the four donor columns always add up to the total.
    assert (by_code["9000000"]["other_nok"], by_code["9000000"]["total_nok"]) == (0, 7920000)
    assert all(row["total_nok"] == row["private_nok"] + row["employer_labour_org_nok"] + row["commercial_nok"] + row["other_nok"] for row in rows)


def test_ssb_party_finance_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        ssb_table, dimensions, values = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [url] = _urls(direct_sql)
        assert url.startswith(f"{API}{ssb_table}/data?")
        selection = _selection(url)
        assert selection.pop("ContentsCode") == "*"
        assert list(selection) == dimensions
        rows = 1
        for dimension, column in zip(dimensions, validation["order_by"], strict=True):
            assert f"{dimension} AS {column}" in direct_sql
            values_selected = selection[dimension].split(",")
            rows *= len(values_selected)
            quoted = values_selected if dimension == "Tid" else [f"'{value}'" for value in values_selected]
            assert f"{column} IN ({', '.join(quoted)})" in odd_sql
        assert validation["limit"] == rows
        # The direct side reads the value columns as text and casts the SSB symbols the same way as the facade.
        for value in values:
            assert f"'{value}': 'VARCHAR'" in direct_sql
            assert f"WHEN {value} = '-' THEN 0" in direct_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_ssb_party_finance_warns_about_its_traps() -> None:
    traps = {
        "party_accounts": ("Never sum over all items", "Leave it out when you sum over parties", "More than half of the rows have no number", "not adjusted for inflation"),
        "costs_by_activity": ("Never sum over all activities", "can differ from total costs 'B'", "election years"),
        "state_support": ("youth_support_nok is part of support_nok", "not equal to 'A.1.1'", "Leave it out when you sum over parties"),
        "campaign_donations": ("Use one unit_level at a time", "65,000 NOK more", "party_number is not the party_code", "no donor names"),
    }
    for name, table in _tables().items():
        assert table["rows_estimate"] > 0
        warnings = "\n".join(table["warnings"])
        for trap in traps[name]:
            assert trap in warnings
