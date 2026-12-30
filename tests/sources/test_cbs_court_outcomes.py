from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "cbs.court-outcomes"
NAMESPACE = "odd.cbs_court_outcomes.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata/85812NED/"
ALL_EDUCATION, ALL_ORIGIN, ALL_INCOME = "T001143", "T001040", "T001164"
EDUCATION = ["A025280", "A025286", "A042783", "A025289", "T001336", "A041750", "A043057", "2018820"]
ORIGIN = [
    "1012600", "H007933", "H008673", "H007119", "H008751", "H008766", "H008866", "2012659",
    "A051760", "A051742", "A051736", "A052139",
]  # fmt: skip
INCOME = ["1050290", "1050295", "1050285"]
LISTS = {
    "offence": "Misdrijven", "age": "Leeftijd", "suspect_type": "SoortVerdachte",
    "education": "Opleiding", "origin": "Herkomstkenmerken", "income": "Huishoudensinkomen",
}  # fmt: skip
# In the order of the measure columns; CBS numbers them 1 to 22.
MEASURES = [
    "IngeschrevenRechtbankstrafzaken", "TotaalBeslissingenDoorOM", "Dagvaarding", "OproepenTerTerechtzittingNAVVerzet",
    "OnvoorwaardelijkSepot", "VoorwaardelijkBeleidssepot", "Transactie", "Strafbeschikking", "Overig",
    "TotaalEindbeslissing", "SchuldigverklaringMetStraf", "SchuldigverklaringZonderStraf",
    "VrijspraakEnOntslagRechtsvervolging", "Overig", "TotaalOpgelegdeSancties", "TotaalHoofdstraffen",
    "GevangenisstrafInclJeugddetentie", "Geldboete", "Taakstraf", "BijkomendeStraffen", "Maatregelen", "StrafOnbekend",
]  # fmt: skip
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _slice(education: str = ALL_EDUCATION, origin: str = ALL_ORIGIN, income: str = ALL_INCOME) -> str:
    query = f"Opleiding eq '{education}' and Herkomstkenmerken eq '{origin}' and Huishoudensinkomen eq '{income}'"
    return f"{BASE_URL}TypedDataSet?$format=json&$filter=" + query.replace(" ", "%20").replace("'", "%27")


URLS = {
    "case_outcomes": {
        _slice(),
        *(_slice(education=code) for code in EDUCATION),
        *(_slice(origin=code) for code in ORIGIN),
        *(_slice(income=code) for code in INCOME),
    },
    "case_outcomes_codes": {f"{BASE_URL}{name}?$format=json" for name in LISTS.values()},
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


def _read(table_id: str, tmp_path: Path, answers: dict[str, list[dict]]) -> list[dict]:
    """Run the facade SQL with one local JSON file per URL; URLs without an answer are empty."""
    sql = _paths()[table_id]
    assert set(answers) <= URLS[table_id]
    for index, url in enumerate(sorted(URLS[table_id])):
        fixture = tmp_path / f"{table_id}_{index}.json"
        fixture.write_text(json.dumps({"odata.metadata": "x", "value": answers.get(url, [])}), encoding="utf-8")
        sql = sql.replace(f"'{url}'", f"'{fixture}'")
    assert "https://" not in sql
    result = duckdb.connect().execute(sql)
    names = [column[0] for column in result.description]
    assert names == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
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
        assert BASE_URL in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]


def test_discovery_is_safe_and_reads_every_slice() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    for sql in (discover_sql, *_paths().values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    for name, path in _paths().items():
        found = re.findall(r"'(https://[^']+)'", path)
        assert len(found) == len(set(found))
        assert set(found) == URLS[name]


def test_outcomes_measures_and_breakdowns(tmp_path: Path) -> None:
    def row(education: str = ALL_EDUCATION, origin: str = ALL_ORIGIN, income: str = ALL_INCOME) -> dict:
        return {
            "ID": 1, "Leeftijd": "  10000", "SoortVerdachte": "   3000", "Misdrijven": "T001312", "Opleiding": education,
            "Herkomstkenmerken": origin, "Huishoudensinkomen": income, "Perioden": "2022JJ00",
            **{f"{name}_{number}": number * 10 for number, name in enumerate(MEASURES, 1)},
        }  # fmt: skip

    answers = {
        _slice(): [row()],
        _slice(education="T001336"): [row(education="T001336")],
        _slice(origin="H008766"): [row(origin="H008766")],
        # Income has no figures in 2023: NULL, not zero.
        _slice(income="1050290"): [
            {**row(income="1050290"), "Perioden": "2023JJ00", **{f"{name}_{n}": None for n, name in enumerate(MEASURES, 1)}}
        ],
    }
    rows = {row["breakdown"]: row for row in _read("case_outcomes", tmp_path, answers)}
    counts = [number * 10 for number in range(1, 23)]
    total = ["T001312", "10000", "3000"]
    assert {name: list(row.values()) for name, row in rows.items()} == {
        "none": [2022, "none", *total, ALL_EDUCATION, ALL_ORIGIN, ALL_INCOME, *counts],
        "education": [2022, "education", *total, "T001336", ALL_ORIGIN, ALL_INCOME, *counts],
        "origin": [2022, "origin", *total, ALL_EDUCATION, "H008766", ALL_INCOME, *counts],
        "income": [2023, "income", *total, ALL_EDUCATION, ALL_ORIGIN, "1050290", *[None] * 22],
    }


def test_codes_label_each_dimension(tmp_path: Path) -> None:
    answers = {
        f"{BASE_URL}{name}?$format=json": [{"Key": "  10000", "Title": name, "Description": "", "CategoryGroupID": None}]
        for name in LISTS.values()
    }
    rows = _read("case_outcomes_codes", tmp_path, answers)
    assert {tuple(row.values()) for row in rows} == {(dimension, "10000", name, None) for dimension, name in LISTS.items()}


def test_warnings_cover_pitfalls() -> None:
    warnings = " ".join(_tables()["case_outcomes"]["warnings"])
    assert "2013 to 2022 only" in warnings
    assert "2005 to 2022 only" in warnings
    assert "two lists that overlap" in warnings
    assert "most serious offence only" in warnings
    assert "counts cases, not people" in warnings
    assert "'A042001' for people only" in warnings
    assert "in the income rows to hundreds" in warnings
