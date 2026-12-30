from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


SOURCE_ID = "dzs.justice"
NAMESPACE = "odd.dzs_justice.latest"
BASE_URL = "https://web.dzs.hr/PXWeb/api/v1/en/Pravosudje/"
CRIMES = BASE_URL + "kaznena/punoljetni/"
MISDEMEANOURS = BASE_URL + "prekrsaji/punoljetni/"
# table id -> (files in the order they are posted, dimensions)
TABLES = {
    "reported_adults": (
        [CRIMES + "2022-2024/T0101_2024.px", CRIMES + "2025/T0101_2025.px"],
        ["Kazneni zakon", "Godina", "Prijavljeni punoljetni počinitelji"],
    ),
    "accused_adults": (
        [CRIMES + "2022-2024/T0202_2024.px", CRIMES + "2025/T0202_2025.px"],
        ["Vrsta odluke", "Godina", "Optuženi punoljetni počinitelji"],
    ),
    "convicted_adults": (
        [CRIMES + "2022-2024/T0301_2024.px", CRIMES + "2022-2024/T0301_2024.px", CRIMES + "2025/T0301_2025.px"],
        ["Kazneni zakon", "Godina", "Osuđeni punoljetni počinitelji"],
    ),
    "misdemeanours_accused": (
        [MISDEMEANOURS + "T0701.px"],
        ["Klasifikacija prekršaja", "Godina", "Okrivljene punoljetne osobe"],
    ),
    "misdemeanours_sanctions": (
        [MISDEMEANOURS + "T0706.px"],
        ["Klasifikacija prekršaja", "Godina", "Punoljetne osobe proglašene krivima"],
    ),
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
POST = re.compile(r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'([^']+)'\s*\)")


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _facades() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _ in rows] == [(name, "sql") for name in TABLES]
    return {name: sql for name, _, sql in rows}


def _posts(sql: str) -> list[tuple[str, list[dict]]]:
    return [(url, json.loads(body)["query"]) for url, body in POST.findall(sql)]


def _run_offline(
    table_id: str, files: dict[str, tuple[list[list[str]], list[str]]], tmp_path: Path, where: str = "true"
) -> list[dict]:
    """Run the real facade SQL on local metadata files and cubes given as VALUES lists, one per POST."""
    sql = _facades()[table_id]
    cubes = iter([cube for _, cubes in files.values() for cube in cubes])
    sql = POST.sub(lambda _: f"(VALUES {next(cubes)})", sql)
    for index, (url, (labels, _)) in enumerate(files.items()):
        variables = [
            {"code": code, "text": code, "values": [str(i) for i in range(len(texts))], "valueTexts": texts}
            for code, texts in zip(TABLES[table_id][1], labels)
        ]
        metadata = tmp_path / f"{index}.json"
        metadata.write_text(json.dumps({"title": "t", "variables": variables}), encoding="utf-8")
        sql = sql.replace(url, str(metadata))
    assert "https://" not in sql
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) WHERE {where}")
    columns = [column[0] for column in result.description]
    assert columns == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(columns, row)) for row in result.fetchall()]


def test_dzs_justice_is_an_attribution_only_pxweb_source() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "HR"}]
    assert source["license_url"] == "https://web.dzs.hr/Hrv/about_us/Legals/Open%20Licence.pdf"
    assert "Open Licence of the Republic of Croatia" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert source["discovery"]["namespace"] == NAMESPACE
    # Saves the HEAD and range requests that would run into the host's rate limit.
    assert source["discovery"]["force_download"] is True
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_dzs_justice_facades_read_every_cell_under_the_cap() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not BLOCKED_TOKENS & set(re.findall(r"[a-z0-9_]+", discover_sql.lower()))
    assert discover_sql.count(";") == 1

    everything = {"filter": "all", "values": ["*"]}
    for name, sql in _facades().items():
        files, dimensions = TABLES[name]
        posts = _posts(sql)
        assert [url for url, _ in posts] == files
        # A missing label must show as NULL, not as a lost row.
        assert sql.count("LEFT JOIN") == sql.count("JOIN") == 3
        years = []
        for _, query in posts:
            assert [item["code"] for item in query] == dimensions
            assert query[0]["selection"] == query[2]["selection"] == everything
            years.append(query[1]["selection"])
        if name == "convicted_adults":
            # 1,227 x 3 x 34 cells are over the cap of 100,000, so the three years are split.
            assert years == [{"filter": "item", "values": ["0", "1"]}, {"filter": "item", "values": ["2"]}, everything]
            assert 1227 * 2 * 34 < 100_000 < 1227 * 3 * 34
        else:
            assert all(selection == everything for selection in years)


def test_dzs_justice_matches_the_two_files_by_label(tmp_path: Path) -> None:
    old, new = TABLES["convicted_adults"][0][1:]
    files = {
        old: (
            [
                ["TOTAL", "AGAINST COUNTERFEITING", " Counterfeiting of  money, Art. 274.", "AGAINST PROPERTY", "Larceny, Art. 228."],
                ["2022", "2023", "2024"],
                ["Convicted perpetrators, total", "Judicial admonition", "Convicted persons, but no penal sentence"],
            ],
            [
                "('0','0','0',9.0), ('2','0','0',4.0), ('4','1','2',1.0)",
                "('1','2','0',4.0), ('4','2','0',5.0), ('4','2','1',NULL)",
            ],
        ),
        new: (
            [
                ["TOTAL", "COUNTERFEITING", "Counterfeiting of money, Art. 274.", "New, Art. 1.", "AGAINST PROPERTY", "Larceny, Art. 228."],
                ["2025"],
                ["Convicted perpetrators, total", "Convicted persons, but no penal sentence"],
            ],
            ["('1','0','0',6.0), ('5','0','0',7.0), ('5','0','1',2.0)"],
        ),
    }
    rows = {
        (row["year"], row["offence"]): (row["offence_level"], row["chapter"], row["convicted"], row["no_sentence"])
        for row in _run_offline("convicted_adults", files, tmp_path)
    }
    assert rows == {
        (2022, "TOTAL"): ("total", "TOTAL", 9.0, None),
        (2022, "Counterfeiting of money, Art. 274."): ("offence", "COUNTERFEITING", 4.0, None),
        (2023, "Larceny, Art. 228."): ("offence", "AGAINST PROPERTY", None, 1.0),
        (2024, "COUNTERFEITING"): ("chapter", "COUNTERFEITING", 4.0, None),
        (2024, "Larceny, Art. 228."): ("offence", "AGAINST PROPERTY", 5.0, None),
        (2025, "COUNTERFEITING"): ("chapter", "COUNTERFEITING", 6.0, None),
        (2025, "Larceny, Art. 228."): ("offence", "AGAINST PROPERTY", 7.0, 2.0),
    }


def test_dzs_justice_filters_on_year(tmp_path: Path) -> None:
    # DuckDB pushes the filter below the join, where the year cast meets every label.
    (url,) = TABLES["misdemeanours_accused"][0]
    labels = [["TOTAL", "ECONOMY", "Violation of regulations on wine"], ["2016", "2025"], ["Total", "Women"]]
    files = {url: (labels, ["('0','0','0',9.0), ('0','1','0',7.0), ('2','1','1',3.0)"])}
    rows = _run_offline("misdemeanours_accused", files, tmp_path, where="year IN (2025, 2030)")
    assert sorted((row["offence_code"], row["year"], row["accused"], row["accused_women"]) for row in rows) == [
        ("0", 2025, 7.0, None),
        ("2", 2025, None, 3.0),
    ]


def test_dzs_justice_splits_decision_sex_and_age(tmp_path: Path) -> None:
    old, new = TABLES["accused_adults"][0]
    measures = [
        "Accused perpetrators, men, total",
        "Accused perpetrators, women, total",
        "Accused perpetrators 25 - 29 years,      men",
        "Accused perpetrators 60 and over,   women",
        "Accused perpetrators unknown age, men",
    ]
    files = {
        old: ([["TOTAL", "     Rebuff - Against counterfeiting"], ["2022"], measures], ["('0','0','0',9.0), ('1','0','3',1.0)"]),
        new: ([["  Convicted persons - Counterfeiting"], ["2025"], measures], ["('0','0','2',3.0), ('0','0','4',2.0), ('0','0','1',8.0)"]),
    }
    rows = [
        {column: value for column, value in row.items() if value is not None}
        for row in _run_offline("accused_adults", files, tmp_path)
    ]
    assert sorted(rows, key=lambda row: (row["year"], row["chapter"], row["sex"])) == [
        {"year": 2022, "chapter": "COUNTERFEITING", "decision": "Rebuff", "sex": "women", "age_60_over": 1.0},
        {"year": 2022, "chapter": "TOTAL", "decision": "All accused persons", "sex": "men", "persons": 9.0},
        {"year": 2025, "chapter": "COUNTERFEITING", "decision": "Convicted persons", "sex": "men", "age_25_29": 3.0, "age_unknown": 2.0},
        {"year": 2025, "chapter": "COUNTERFEITING", "decision": "Convicted persons", "sex": "women", "persons": 8.0},
    ]


@pytest.mark.parametrize("table_id", TABLES)
def test_dzs_justice_validation_pairs_use_an_independent_control(table_id: str) -> None:
    table = _tables()[table_id]
    (validation,) = table["validations"]
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert f"SELECT {', '.join(table['columns_hint'])}\nFROM {table['ref']}\n" in odd_sql
    # The control reads fixed codes and has no label lookup, so it cannot repeat a facade error.
    assert "read_json" not in direct_sql and "odd." not in direct_sql
    files, dimensions = TABLES[table_id]
    assert [url for url, _ in _posts(direct_sql)] == list(dict.fromkeys(files))
    for _, query in _posts(direct_sql):
        assert [item["code"] for item in query] == dimensions
        assert [item["selection"]["filter"] for item in query] == ["item", "item", "all"]
    tail = f"ORDER BY {', '.join(validation['order_by'])}\nLIMIT {validation['limit']};"
    assert direct_sql.strip().endswith(tail) and odd_sql.strip().endswith(tail)


def test_dzs_justice_warns_about_its_traps() -> None:
    for table_id, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in ("HTTP 429", "DZS prints no zeros", "before you add rows"):
            assert trap in warnings, (table_id, trap)
        if not table_id.startswith("misdemeanours"):
            assert "2026 will not appear" in warnings and "are not the same people" in warnings
    warnings = {table_id: "\n".join(table["warnings"]) for table_id, table in _tables().items()}
    assert "Published error" in warnings["accused_adults"]
    assert "most prison sentences are suspended" in warnings["convicted_adults"]
    assert "Join the two tables on year and offence_code" in warnings["misdemeanours_accused"]
