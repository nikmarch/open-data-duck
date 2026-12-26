from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "sso_mk.cpi"
TABLE_REF = "odd.sso_mk.latest.cpi_by_ecoicop_monthly"
TABLE_URL = (
    "https://makstat.stat.gov.mk/PXWeb/api/v1/en/MakStat/Ceni/IndeksTrosZivot/TrosociZivot/"
    "121_CeniTr_Mk_IndTroZi_ecoicop_ml.px"
)
MONTH, BASE, GROUP = "Месец", "Базен период", "Главни COICOP групи"
CYRILLIC_M = "\u041c"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_sql() -> str:
    [(name, reader, sql)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("cpi_by_ecoicop_monthly", "sql")
    return sql


def _selections(sql: str) -> dict[str, dict]:
    match = re.search(r"'(\{\"query\":.*?\})'\s*\)", sql, re.S)
    assert match is not None, sql
    return {item["code"]: item["selection"] for item in json.loads(match.group(1))["query"]}


def test_sso_mk_cpi_is_an_attribution_only_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["economy-labor"]
    assert source["geography"] == [{"level": "country", "code": "MK"}]
    assert source["license_url"] == "https://www.stat.mk/en/about-us/policies-and-strategies/open-data"
    assert "Source: State Statistical Office" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": TABLE_URL}
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]


def test_sso_mk_cpi_facade_requests_the_whole_cube() -> None:
    sql = _facade_sql()

    # Labels (GET) and data (POST) come from the same table.
    assert sql.count(f"'{TABLE_URL}'") == 2
    everything = {"filter": "all", "values": ["*"]}
    assert _selections(sql) == {MONTH: everything, BASE: everything, GROUP: everything}


def test_sso_mk_cpi_facade_cleans_months_and_labels() -> None:
    """Run the real facade SQL on a small offline cube with MakStat's mixed month codes."""
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE cube AS SELECT * FROM (VALUES (?, '03', '001', 99.5), ('2026M11', '04', '008', 104.1)) "
        "AS t(month_code, base_period, coicop_group, cpi)",
        [f"2015{CYRILLIC_M}01"],
    )
    con.execute("CREATE TABLE metadata (variables STRUCT(code VARCHAR, \"values\" VARCHAR[], \"valueTexts\" VARCHAR[])[])")
    con.execute(
        "INSERT INTO metadata VALUES (?)",
        [
            [
                {"code": BASE, "values": ["03", "04"], "valueTexts": ["same month", "year 2025"]},
                {"code": GROUP, "values": ["001", "008"], "valueTexts": ["0 Total", "07 Transport"]},
            ]
        ],
    )
    sql, posts = re.subn(r"open_data_pxweb_v1_post\(.*?\}'\s*\)", "cube", _facade_sql(), flags=re.S)
    sql, gets = re.subn(r"read_json\(.*?\}\)", "metadata", sql, flags=re.S)
    assert (posts, gets) == (1, 1)

    result = con.execute(f"SELECT * FROM ({sql}) ORDER BY month")

    assert [column[0] for column in result.description] == list(_source()["tables"][0]["columns_hint"])
    assert [(*row[:-1], float(row[-1])) for row in result.fetchall()] == [
        ("2015M01", "03", "same month", "001", "0", "Total", 99.5),
        ("2026M11", "04", "year 2025", "008", "07", "Transport", 104.1),
    ]


def test_sso_mk_cpi_validation_pair_selects_the_same_slice() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert f"FROM {TABLE_REF}\n" in odd_sql
    assert f"'{TABLE_URL}'" in direct_sql
    for selection in _selections(direct_sql).values():
        for code in selection["values"]:
            assert f"'{code}'" in odd_sql
    assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_sso_mk_cpi_warns_about_mixed_bases_and_shifted_codes() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"])

    for trap in ("Always filter base_period", "not a rate", "shifted by one", "Cyrillic", "no weights"):
        assert trap in warnings
