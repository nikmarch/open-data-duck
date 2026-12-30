from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "cbs.suspects"
NAMESPACE = "odd.cbs_suspects.latest"
BASE_URL = "https://opendata.cbs.nl/ODataApi/odata/"
SEXES = ["T001038 ", "3000    ", "4000    ", "9000    "]
AGES = ["10000  ", "52020  ", "53103  ", "A052643", "53715  ", "80200  ", "99999  "]
OFFENCES = [
    "T001161", "CRI1000", "CRI1100", "CRI1111", "CRI1112", "CRI1117", "CRI1.12", "CRI1.13", "CRI1.14",
    "CRI1.15", "CRI1200", "CRI1300", "CRI2000", "CRI2100", "CRI2110", "CRI2200", "CRI2.24", "CRI3000",
    "CRI3100", "CRI3200", "CRI3300", "CRI5000", "CRI5100", "CRI5200", "CRI6000", "CRI7000",
]  # fmt: skip
ADDRESSES = ["T001479", "A047155", "A047154"]
LISTS = {
    "85655NED/Woongemeente", "85655NED/Leeftijd", "85657NED/Leeftijd", "85655NED/Geslacht",
    "85656NED/TypeMisdrijf", "85656NED/Nationaliteit", "85656NED/WelGeenWoonadresInNederland", "85657NED/Recidive",
}  # fmt: skip
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _slice(table: str, condition: str) -> str:
    query = condition.replace(" ", "%20").replace("'", "%27")
    return f"{BASE_URL}{table}/TypedDataSet?$format=json&$filter={query}"


# Keys are space-padded upstream; an unpadded literal matches nothing.
URLS = {
    "suspects_municipality": {
        _slice("85655NED", f"Geslacht eq '{sex}' and Leeftijd eq '{age}'") for sex in SEXES for age in AGES
    },
    "suspect_registrations_nationality": {
        _slice("85656NED", f"TypeMisdrijf eq '{offence}' and WelGeenWoonadresInNederland eq '{address}'")
        for offence in OFFENCES
        for address in ADDRESSES
    },
    "suspects_repeat": {f"{BASE_URL}85657NED/TypedDataSet?$format=json"},
    "suspects_codes": {f"{BASE_URL}{path}?$format=json" for path in LISTS},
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
    # A missing slice would silently drop people.
    for name, path in _paths().items():
        found = re.findall(r"'(https://[^']+)'", path)
        assert len(found) == len(set(found))
        assert set(found) == URLS[name]


def test_municipality_measures_and_region_types(tmp_path: Path) -> None:
    topics = [
        "TotaalVerdachtenVanMisdrijven", "VerdachtenVanVermogensmisdrijven", "VerdachtenVanVernielingEnOpenbOrde",
        "VerdachtenVanGeweldsmisdrijven", "VerdachtenVanVerkeersmisdrijven", "VerdachtenVanDrugsmisdrijven",
        "VerdachtenVanVuurWapenmisdrijven",
    ]  # fmt: skip
    # The count and the rate of one topic differ only in the number at the end.
    measures = {f"{topic}_{n + 1 + 7 * half}": n + 1 + 7 * half for half in (0, 1) for n, topic in enumerate(topics)}
    url = _slice("85655NED", "Geslacht eq 'T001038 ' and Leeftijd eq '10000  '")
    answer = [
        {"ID": 1, "Leeftijd": "10000  ", "Geslacht": "T001038 ", "Woongemeente": region, "Perioden": "2025JJ00", **measures}
        for region in ("NL01  ", "LD01  ", "PV27  ", "GM0363")
    ]
    answer.append({**answer[-1], "Woongemeente": "GM1651", **dict.fromkeys(measures)})
    rows = {row["region_code"]: row for row in _read("suspects_municipality", tmp_path, {url: answer})}
    assert {code: row["region_type"] for code, row in rows.items()} == {
        "NL01": "country",
        "LD01": "part",
        "PV27": "province",
        "GM0363": "municipality",
        "GM1651": "municipality",
    }
    assert list(rows["GM0363"].values()) == [2025, "municipality", "GM0363", "10000", "T001038", *range(1, 15)]
    # A municipality that does not exist in the year stays NULL, not zero.
    assert rows["GM1651"]["suspects"] is None


def test_nationality_trims_codes(tmp_path: Path) -> None:
    url = _slice("85656NED", "TypeMisdrijf eq 'CRI1.15' and WelGeenWoonadresInNederland eq 'A047154'")
    row = {
        "ID": 1, "TypeMisdrijf": "CRI1.15", "Geslacht": "3000    ", "WelGeenWoonadresInNederland": "A047154",
        "Nationaliteit": "NAT9415", "Perioden": "2025JJ00", "RegistratiesVanVerdachten_1": 20,
    }  # fmt: skip
    [result] = _read("suspect_registrations_nationality", tmp_path, {url: [row]})
    assert list(result.values()) == [2025, "CRI1.15", "NAT9415", "3000", "A047154", 20]


def test_repeat_trims_codes(tmp_path: Path) -> None:
    row = {
        "ID": 1, "Geslacht": "4000    ", "Leeftijd": "53310", "Recidive": "A041521", "Perioden": "2014JJ00",
        "VerdachtenVanMisdrijven_1": 30,
    }  # fmt: skip
    [result] = _read("suspects_repeat", tmp_path, {f"{BASE_URL}85657NED/TypedDataSet?$format=json": [row]})
    assert list(result.values()) == [2014, "A041521", "53310", "4000", 30]


def test_codes_have_one_row_per_code(tmp_path: Path) -> None:
    def code(key: str, title: str, description: str = "") -> dict:
        return {"Key": key, "Title": title, "Description": description, "CategoryGroupID": None}

    answers = {f"{BASE_URL}{path}?$format=json": [code("X  ", path)] for path in LISTS}
    answers[f"{BASE_URL}85655NED/Leeftijd?$format=json"] = [code("99999  ", "Overig of onbekend", "note")]
    answers[f"{BASE_URL}85657NED/Leeftijd?$format=json"] = [code("99999", "Leeftijd onbekend"), code("53310", "23 tot 45")]
    rows = _read("suspects_codes", tmp_path, answers)
    assert sorted((row["dimension"], row["code"], row["title"], row["description"]) for row in rows) == [
        ("address", "X", "85656NED/WelGeenWoonadresInNederland", None),
        ("age", "53310", "23 tot 45", None),
        ("age", "99999", "Overig of onbekend", "note"),
        ("nationality", "X", "85656NED/Nationaliteit", None),
        ("offence", "X", "85656NED/TypeMisdrijf", None),
        ("record", "X", "85657NED/Recidive", None),
        ("region", "X", "85655NED/Woongemeente", None),
        ("sex", "X", "85655NED/Geslacht", None),
    ]


def test_warnings_cover_pitfalls() -> None:
    warnings = {table_id: " ".join(table["warnings"]) for table_id, table in _tables().items()}
    for table_id in ("suspects_municipality", "suspect_registrations_nationality"):
        assert "not a convicted person" in warnings[table_id]
        assert "provisional" in warnings[table_id]
    assert "counts people" in warnings["suspects_municipality"]
    assert "add up to more than the total" in warnings["suspects_municipality"]
    assert "counts registrations" in warnings["suspect_registrations_nationality"]
    assert "'53310' here and 'A052643'" in warnings["suspects_repeat"]
