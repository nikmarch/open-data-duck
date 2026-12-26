from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_geography, load_plan


SOURCE_ID = "censtatd.labour.labour-force"
TABLE_REF = "odd.censtatd.latest.labour_force_monthly"
API_URL = "https://www.censtatd.gov.hk/api/get.php?id=210-06101&lang=en&full_series=1"
TERMS_URL = "https://www.data.gov.hk/en/terms-and-conditions"
LEVEL = "No. ('000)"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_sql() -> str:
    [(name, reader, sql)] = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("labour_force_monthly", "sql")
    return sql


def _observation(**changes: object) -> dict:
    row = {
        "SEX": "", "SEXDesc": "Total", "freq": "M3M", "period": "202610", "sv": "LF",
        "svDesc": LEVEL, "figure": 3804.2, "sd_value": "",
    }
    return row | changes


def test_censtatd_labour_force_applies_the_licence_decision() -> None:
    source = _source()
    warnings = "\n".join(source["tables"][0]["warnings"])

    assert source["license_url"] == TERMS_URL
    for party in (
        "Government of the Hong Kong Special Administrative Region",
        "Census and Statistics Department",
        "DATA.GOV.HK",
    ):
        assert party in source["attribution"]
    assert "Changes: ODD" in source["attribution"]  # C&SD requires modifications to be indicated
    assert "indemnity clause" in warnings
    assert TERMS_URL in warnings


def test_censtatd_labour_force_is_classified_for_coverage() -> None:
    source = _source()

    assert source["categories"] == ["economy-labor"]
    assert source["geography"] == [{"level": "country", "code": "HK"}]
    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_geography(SOURCE_ID, plan.classify) == "developed-national"


def test_censtatd_labour_force_discovery_sql_passes_the_native_guard() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS


def test_censtatd_labour_force_facade_types_figures_and_flags(tmp_path: Path) -> None:
    """Run the real facade SQL on a small file shaped like the API response."""
    response = tmp_path / "response.json"
    response.write_text(
        json.dumps(
            {
                "header": {"status": {"name": "Success"}},
                "dataSet": [
                    _observation(),
                    _observation(SEXDesc="Male", SEX="M", figure=1845),
                    _observation(period="202611", figure=3799.5, sd_value="p"),
                    _observation(period="198504", figure="", sd_value="N.A."),
                    _observation(freq="Y", period="2025", figure=3811.3),
                ],
            }
        )
    )
    sql = _facade_sql()
    assert sql.count(API_URL) == 1

    result = duckdb.connect().execute(
        f"SELECT * FROM ({sql.replace(API_URL, str(response))}) ORDER BY frequency, period, sex"
    )

    assert [column[0] for column in result.description] == list(_source()["tables"][0]["columns_hint"])
    assert result.fetchall() == [
        ("Total", "M3M", "198504", "LF", LEVEL, None, "N.A."),
        ("Male", "M3M", "202610", "LF", LEVEL, 1845.0, None),
        ("Total", "M3M", "202610", "LF", LEVEL, 3804.2, None),
        ("Total", "M3M", "202611", "LF", LEVEL, 3799.5, "p"),
        ("Total", "Y", "2025", "LF", LEVEL, 3811.3, None),
    ]


def test_censtatd_labour_force_validation_pair_selects_the_same_slice() -> None:
    [table] = _source()["tables"]
    [validation] = table["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]

    assert table["ref"] == validation["id"] == TABLE_REF
    assert f"FROM {TABLE_REF}\n" in odd_sql
    assert f"'{API_URL}'" in direct_sql
    direct_tail = direct_sql[direct_sql.index("WHERE ") :]
    for upstream, facade in (("freq =", "frequency ="), ("sv =", "series ="), ("svDesc =", "unit =")):
        direct_tail = direct_tail.replace(upstream, facade)
    assert direct_tail == odd_sql[odd_sql.index("WHERE ") :]
