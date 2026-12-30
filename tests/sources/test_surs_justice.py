from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "surs.justice"
NAMESPACE = "odd.surs_justice.latest"
BASE_URL = "https://pxweb.stat.si/SiStatData/api/v1/en/Data/"
OFFENCE, SANCTION, SEX, YEAR, DECISION = "KAZNIVO DEJANJE", "GLAVNA KAZEN", "SPOL", "LETO", "VRSTA ODLOČBE"
# table id -> (PxWeb table, its dimensions in the order of the cube)
TABLES = {
    "convicted_adults": ("1360301S.px", [OFFENCE, SANCTION, SEX, YEAR]),
    "court_decisions": ("1360201S.px", [OFFENCE, SEX, DECISION, YEAR]),
    "sentences_by_chapter": ("1360301S.px", [OFFENCE, SANCTION, SEX, YEAR]),
    "convictions_by_offence_group": ("1360203S.px", [OFFENCE, SANCTION, YEAR, SEX]),
    "convicted_by_municipality": ("1372201S.px", ["OBČINE", "KAZALNIK", YEAR]),
}
WIDE = {"convicted_adults": (SANCTION, "sanction_code"), "court_decisions": (DECISION, "decision_code")}
POST = r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'(\{.*?\})'\s*\)"
MEASURE = r"FILTER \(WHERE (?:d\.)?(\w+) = '(\w+)'(?: AND (?:d\.)?sex_code = '(\w+)')?\)(?:, 0\))? AS (\w+)"
SEXES = {"TOT": "Sex - TOTAL", "1": "Male", "2": "Female"}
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


def _selections(sql: str) -> list[dict[str, list[str]]]:
    return [{item["code"]: item["selection"]["values"] for item in json.loads(body)["query"]} for _, body in re.findall(POST, sql, re.S)]


def _run_offline(table_id: str, tmp_path: Path, labels: list[dict[str, str]], cells: dict[tuple, float | None]) -> list[dict]:
    """Run the real facade SQL on local labels (one dict per dimension) and cells. Each POST returns only what it selects."""
    px_table, dimensions = TABLES[table_id]
    variables = [{"code": code, "values": list(names), "valueTexts": list(names.values())} for code, names in zip(dimensions, labels, strict=True)]
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"title": "t", "variables": variables}), encoding="utf-8")

    def answer(match: re.Match) -> str:
        [selection] = _selections(match[0])
        picked = [
            (key, value)
            for key, value in cells.items()
            if all(selection[code] == ["*"] or part in selection[code] for code, part in zip(dimensions, key, strict=True))
        ]
        assert picked
        return "(VALUES " + ", ".join(f"({', '.join(map(repr, key))}, {'NULL' if v is None else v}::DOUBLE)" for key, v in picked) + ")"

    sql = _facades()[table_id].replace(f"read_text('{BASE_URL}{px_table}')", f"read_text('{metadata}')")
    sql = re.sub(POST, answer, sql, flags=re.S)
    assert "https://" not in sql
    result = duckdb.connect().sql(sql)
    columns = [column[0] for column in result.description]
    hints = _tables()[table_id]["columns_hint"]
    assert columns == list(hints)
    for name, column_type in zip(columns, result.types, strict=True):
        assert f"({column_type}" in hints[name]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_surs_justice_is_an_attribution_only_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "SI"}]
    assert source["license_url"] == "https://www.stat.si/StatWeb/en/StaticPages/Index/Copyright"
    assert "Source: SURS" in source["attribution"]
    assert all(Path(px_table).stem in source["attribution"] for px_table, _ in TABLES.values())
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_surs_justice_reads_its_own_table_without_head() -> None:
    discovery = _source()["discovery"]
    # The API answers HEAD with 400.
    assert discovery["force_download"] is True
    assert not set(re.findall(r"[a-z0-9_]+", discovery["discover_sql"].lower())) & BLOCKED_TOKENS
    assert discovery["discover_sql"].count(";") == 1
    for name, sql in _facades().items():
        px_table, dimensions = TABLES[name]
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        selections = _selections(sql)
        assert len(selections) == (2 if name in WIDE else 1)
        for selection in selections:
            assert list(selection) == dimensions
            assert selection[YEAR] == ["*"]


def test_surs_article_facades_list_codes_down_to_articles_and_fetch_every_column() -> None:
    facades = _facades()
    lists = [selection[OFFENCE] for name in WIDE for selection in _selections(facades[name])]
    codes = lists[0]
    assert all(other == codes for other in lists)
    assert len(set(codes)) == len(codes)
    assert {len(code) for code in codes} == {1, 3, 7}
    # Every article has its chapter, every chapter its penal code.
    assert {code[:3] for code in codes if len(code) == 7} == {code for code in codes if len(code) == 3} - {"TOT"}
    assert {code[0] for code in codes if len(code) == 3 and code != "TOT"} <= set(codes)
    assert _selections(facades["sentences_by_chapter"])[0][OFFENCE] == [code for code in codes if len(code) <= 3]

    for name, (dimension, column) in WIDE.items():
        both, by_sex = _selections(facades[name])
        used = {(code, sex) for filtered, code, sex, _ in re.findall(MEASURE, facades[name]) if filtered == column}
        fetched = {(code, sex) for part in (both, by_sex) for code in part[dimension] for sex in part[SEX]}
        assert used == fetched
        # No cell comes back twice.
        assert not set(both[SEX]) & set(by_sex[SEX])


def test_surs_article_facades_decode_codes_and_keep_only_rows_with_people(tmp_path: Path) -> None:
    offences = {
        "TOT": "CRIMINAL OFFENCE - TOTAL",
        "4": "4. PENAL CODE (KZ-1)",
        "415": "4.XV CRIMINAL OFFENCES AGAINST LIFE AND BODY",
        "4151160": "4.XV.116 murder",
        "4161341": "4.XVI.134a stalking",
        "1242342": "1.XXIV.234b organising pyramids  and illegal gambling",
        "9": "9. OTHER",
    }
    expected = {
        "TOT": ("Total", "total", None, None, None),
        "4": ("PENAL CODE (KZ-1)", "penal code", "4", None, None),
        "415": ("CRIMINAL OFFENCES AGAINST LIFE AND BODY", "chapter", "4", "15", None),
        "4151160": ("murder", "article", "4", "15", "116"),
        "4161341": ("stalking", "article", "4", "16", "134a"),
        "1242342": ("organising pyramids and illegal gambling", "article", "1", "24", "234b"),
    }
    for name, (dimension, column) in WIDE.items():
        measures = [(code, sex, alias) for filtered, code, sex, alias in re.findall(MEASURE, _facades()[name]) if filtered == column]
        position = TABLES[name][1].index(dimension)
        cells: dict[tuple, float | None] = {}
        for row, offence in enumerate(offences):
            for index, (code, sex, _) in enumerate(measures):
                key = [offence, sex, "2025"]
                key.insert(position, code)
                # '9' has no people at all. The last column of the others is an empty cell.
                cells[tuple(key)] = None if offence == "9" or index == len(measures) - 1 else row * 100 + index + 1
        labels = [offences, SEXES, {"2025": "2025"}]
        labels.insert(position, {code: code for code, _, _ in measures})
        rows = {row["offence_code"]: row for row in _run_offline(name, tmp_path, labels, cells)}

        assert set(rows) == set(expected)
        for number, offence in enumerate(offences):
            if offence == "9":
                continue
            row = rows[offence]
            assert tuple(row[key] for key in ("offence", "offence_level", "penal_code", "chapter", "article")) == expected[offence]
            assert row["year"] == 2025
            assert [row[alias] for _, _, alias in measures] == [number * 100 + index + 1 for index in range(len(measures) - 1)] + [0]


def test_surs_long_facades_decode_labels_and_leave_out_empty_cells(tmp_path: Path) -> None:
    sanctions = {"TOT": "Main penal sanction - TOTAL", "11101": "11101 Imprisonment - over 10 years (unsuspended)"}
    offences = {"TOT": "TOTAL", "423": "4.XXIII CRIMINAL OFFENCES AGAINST PROPERTY"}
    cells = {("TOT", "TOT", "TOT", "2025"): 7, ("423", "11101", "2", "2025"): 1, ("423", "11101", "1", "2025"): None}
    rows = _run_offline("sentences_by_chapter", tmp_path, [offences, sanctions, SEXES, {"2025": "2025"}], cells)
    assert sorted(tuple(row.values()) for row in rows) == [
        ("423", "CRIMINAL OFFENCES AGAINST PROPERTY", "chapter", "4", "23", "11101", "Imprisonment - over 10 years (unsuspended)", "Female", 2025, 1),
        ("TOT", "Total", "total", None, None, "TOT", "Total", "Total", 2025, 7),
    ]

    offences = {"TOT": "TOTAL", "01": "01 Acts leading to death", "0101": "0101 Intentional homicide", "010321": "010321 Vehicular homicide"}
    cells = {(code, "TOT", "2025", "1"): index for index, code in enumerate(offences, 1)} | {("01", "11101", "2025", "TOT"): None}
    rows = _run_offline("convictions_by_offence_group", tmp_path, [offences, sanctions, {"2025": "2025"}, SEXES], cells)
    assert sorted((row["offence_level"], row["offence"], row["sex"], row["convictions"]) for row in rows) == [
        (0, "Total", "Male", 1),
        (1, "Acts leading to death", "Male", 2),
        (2, "Intentional homicide", "Male", 3),
        (4, "Vehicular homicide", "Male", 4),
    ]


def test_surs_municipality_facade_keeps_hidden_numbers_as_null(tmp_path: Path) -> None:
    places = {"0": "SLOVENIA", "061": "Ljubljana", "148": "Benedikt", "888": "Abroad"}
    values = {"0": (2.5, 5417), "061": (2.1, 635), "148": (None, None), "888": (None, 970)}
    cells = {(place, measure, "2025"): value for place, pair in values.items() for measure, value in zip("12", pair, strict=True)}
    rows = _run_offline("convicted_by_municipality", tmp_path, [places, {"1": "rate", "2": "number"}, {"2025": "2025"}], cells)
    assert sorted(tuple(row.values()) for row in rows) == [
        ("0", "Slovenia", 2025, 5417, 2.5),
        ("061", "Ljubljana", 2025, 635, 2.1),
        ("148", "Benedikt", 2025, None, None),
        ("888", "Abroad", 2025, 970, None),
    ]


def test_surs_justice_validation_pairs_select_the_same_slice() -> None:
    facades = _facades()
    for name, table in _tables().items():
        px_table, dimensions = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql
        assert [url for url, _ in re.findall(POST, direct_sql, re.S)] == [BASE_URL + px_table]

        [selection] = _selections(direct_sql)
        assert list(selection) == dimensions
        key = validation["order_by"][0]
        listed = re.search(rf"\b{key} IN \(([^)]*)\)", odd_sql)
        assert listed is not None and re.findall(r"\w+", listed[1]) == selection[dimensions[0]]
        # Direct and facade SQL give each code the same column.
        assert re.findall(MEASURE, direct_sql) == re.findall(MEASURE, facades[name])
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]
        assert odd_sql.rstrip().endswith(f"LIMIT {validation['limit']};")


def test_surs_justice_warns_about_its_traps() -> None:
    traps = {
        "convicted_adults": ("Filter on one offence_level", "murder is article 116", "fixed list of codes", "Reprimands are in 2014 only"),
        "court_decisions": ("Filter on one offence_level", "murder is article 116", "fixed list of codes", "not part of them"),
        "sentences_by_chapter": ("Three columns have totals", "Sanctions are nested", "fixed list of chapter codes"),
        "convictions_by_offence_group": ("Three columns have totals", "not penal code articles", "Only 2025"),
        "convicted_by_municipality": ("NULL is not zero", "do not add up to Slovenia", "where the convicted person lives"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in traps[name]:
            assert trap in warnings
