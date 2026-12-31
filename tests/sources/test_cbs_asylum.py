from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "cbs.asylum"
NAMESPACE = "odd.cbs_asylum.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata/"
SEXES = ["T001038", "3000   ", "4000   "]
AGES = [
    "10000", "70100", "51510", "80016", "80017", "53070", "53105",
    "53500", "53700", "53800", "53900", "80200", "99999",
]  # fmt: skip
PERIODS = [
    f"(substring(Perioden,0,4) eq '{year}' or substring(Perioden,0,4) eq '{year + 1}')" for year in range(2013, 2027, 2)
] + ["Perioden ge '2027'"]
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _slice(condition: str) -> str:
    query = condition.replace(" ", "%20").replace("'", "%27")
    return f"{BASE_URL}83102NED/TypedDataSet?$format=json&$filter={query}"


# Keys are space-padded upstream; an unpadded literal matches nothing.
URLS = {
    "asylum_monthly": [
        _slice(f"Leeftijd eq '10000' and Geslacht eq '{sex}' and {period}") for sex in SEXES for period in PERIODS
    ],
    "asylum_by_age_monthly": [_slice(f"Nationaliteit eq 'T001059  ' and Geslacht eq '{sex}'") for sex in SEXES],
    "asylum_by_age_yearly": [_slice(f"Leeftijd eq '{age}' and substring(Perioden,4,2) eq 'JJ'") for age in AGES],
    "asylum_yearly": [f"{BASE_URL}80059ned/TypedDataSet?$format=json"],
    "asylum_codes": [
        f"{BASE_URL}{path}?$format=json"
        for path in ("83102NED/Nationaliteit", "80059ned/Nationaliteit", "83102NED/Geslacht", "83102NED/Leeftijd")
    ],
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _paths() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"].rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _read(table_id: str, tmp_path: Path, answers: list[list[dict]]) -> list[dict]:
    """Run the facade SQL with one local JSON file per URL."""
    sql = _paths()[table_id]
    assert len(answers) == len(URLS[table_id])
    for index, (url, rows) in enumerate(zip(URLS[table_id], answers)):
        fixture = tmp_path / f"{table_id}_{index}.json"
        fixture.write_text(json.dumps({"odata.metadata": "x", "value": rows}), encoding="utf-8")
        sql = sql.replace(f"'{url}'", f"'{fixture}'")
    assert "https://" not in sql
    result = duckdb.connect().execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(names, row)) for row in result.fetchall()]


def _fact(period: str, nationality: str = "T001059  ", sex: str = "T001038", age: str = "10000") -> dict:
    return {
        "ID": 1, "Geslacht": sex, "Leeftijd": age, "Nationaliteit": nationality, "Perioden": period,
        "TotaalAsielverzoeken_1": 25840, "EersteAsielverzoekenPersonen_2": 24075,
        "VolgendeAsielverzoeken_3": 1765, "NareizigersPersonen_4": 16495,
    }  # fmt: skip


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["conflict-humanitarian", "demographics"]
    assert "CC BY 4.0" in source["attribution"]
    assert "creativecommons.org/licenses/by/4.0" in source["license_url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # The host answers 404 to HEAD.
    assert source["discovery"]["force_download"] is True
    assert list(_tables()) == list(URLS)


def test_validation_pairs_use_facades() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]
        assert table["ref"] == validation["id"] == f"{NAMESPACE}.{table_id}"
        assert validation["compare"] == "exact"
        assert f"read_json_auto('{BASE_URL}" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]


def test_discovery_is_safe_and_reads_every_slice() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1
    # A missing slice would silently drop people.
    assert {name: re.findall(r"'(https://[^']+)'", path) for name, path in _paths().items()} == URLS


def test_monthly_labels_period_types_and_accepts_empty_future_slices(tmp_path: Path) -> None:
    answers: list[list[dict]] = [[] for _ in URLS["asylum_monthly"]]
    answers[6] = [_fact("2025MM01"), _fact("2025KW01"), _fact("2025JJ00")]
    answers[8 + 6] = [_fact("2026MM11", "NAT9444  ", "3000   ")]
    rows = {row["period_code"]: row for row in _read("asylum_monthly", tmp_path, answers)}
    assert {code: (row["year"], row["period_type"]) for code, row in rows.items()} == {
        "2025MM01": (2025, "month"),
        "2025KW01": (2025, "quarter"),
        "2025JJ00": (2025, "year"),
        "2026MM11": (2026, "month"),
    }
    assert (rows["2026MM11"]["nationality_code"], rows["2026MM11"]["sex_code"]) == ("NAT9444", "3000")
    # The total leaves out following family members.
    total = rows["2025JJ00"]
    assert total["asylum_applications"] == total["first_applications"] + total["repeat_applications"] == 25840
    assert total["following_family_members"] == 16495


def test_age_tables_trim_codes(tmp_path: Path) -> None:
    monthly = _read("asylum_by_age_monthly", tmp_path, [[_fact("2025MM01", sex=sex, age="70100")] for sex in SEXES])
    assert {(row["age_code"], row["sex_code"]) for row in monthly} == {("70100", sex.strip()) for sex in SEXES}
    yearly = _read("asylum_by_age_yearly", tmp_path, [[_fact("2025JJ00", "NAT9444  ", age=age)] for age in AGES])
    assert {(row["nationality_code"], row["age_code"], row["year"]) for row in yearly} == {
        ("NAT9444", age, 2025) for age in AGES
    }


def test_yearly_keeps_unknown_measures_null(tmp_path: Path) -> None:
    row = {
        "ID": 0, "Nationaliteit": "T001059  ", "Perioden": "1975JJ00", "TotaalAsielverzoekenEnNareizigers_1": 390,
        "EersteAsielverzoekenPersonen_2": 390, "VolgendeAsielverzoeken_3": None, "NareizigersPersonen_4": None,
    }  # fmt: skip
    assert _read("asylum_yearly", tmp_path, [[row]]) == [
        {
            "year": 1975,
            "nationality_code": "T001059",
            "applications_and_family_members": 390,
            "first_applications": 390,
            "repeat_applications": None,
            "following_family_members": None,
        }
    ]


def test_codes_have_one_row_per_code_and_prefer_the_83102ned_label(tmp_path: Path) -> None:
    def code(key: str, title: str, description: str = "") -> dict:
        return {"Key": key, "Title": title, "Description": description, "CategoryGroupID": None}

    answers = [
        [code("NAT9298  ", "Burger van Bosnië-Herzegovina")],
        [code("NAT9298  ", "Bosnisch ", "note"), code("NAT9500  ", "(voormalige) Sovjet-Unie", "note")],
        [code("3000   ", "Mannen")],
        [code("10000", "Totaal")],
    ]
    rows = _read("asylum_codes", tmp_path, answers)
    assert sorted((row["dimension"], row["code"], row["title"]) for row in rows) == [
        ("age", "10000", "Totaal"),
        ("nationality", "NAT9298", "Burger van Bosnië-Herzegovina"),
        ("nationality", "NAT9500", "(voormalige) Sovjet-Unie"),
        ("sex", "3000", "Mannen"),
    ]


def test_warnings_cover_pitfalls() -> None:
    monthly = " ".join(_tables()["asylum_monthly"]["warnings"])
    assert "period_type" in monthly
    assert "leaves out following family members" in monthly
    yearly = " ".join(_tables()["asylum_yearly"]["warnings"])
    for pitfall in ("includes following family members", "Before 2007", "NAT9500", "break in 2014"):
        assert pitfall in yearly
