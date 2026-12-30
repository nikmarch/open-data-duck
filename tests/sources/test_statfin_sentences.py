from __future__ import annotations

import json
import re
from math import prod
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "statfin.sentences"
NAMESPACE = "odd.statfin_sentences.latest"
BASE_URL = "https://pxdata.stat.fi/PxWeb/api/v1/en/StatFin/syyttr/"
RECIDIVISM, COURT, CITIZENSHIP = (
    "recidivism_annual",
    "sentences_by_court_annual",
    "sentences_by_citizenship_annual",
)
# table id -> (PxWeb table, number of codes per PxWeb dimension on 2026-12-30)
TABLES = {
    RECIDIVISM: (
        "12d2.px",
        {
            "timeperiod_y": 36,
            "sukupuoli_9_20180101": 4,
            "ikaryhma_10_20180101": 11,
            "rikokset_57_20190101": 23,
            "rikokset_55_20190101": 7,
        },
    ),
    COURT: (
        "15dh.px",
        {"timeperiod_y": 10, "rikokset_67_20190101": 40, "rikokset_45_20190101": 1232, "rikokset_41_20190101": 40},
    ),
    CITIZENSHIP: (
        "15hh.px",
        {
            "timeperiod_y": 17,
            "rikokset_109_20190101": 3,
            "kansalaisuus_14_20260401": 26,
            "rikokset_58_20180101": 59,
            "rikokset_206_20200101": 1,
        },
    ),
}
# PxWeb returns measures in the order of the cube, whatever the order in the query.
MEASURES = {
    RECIDIVISM: {
        "tuomitut": "convicted",
        "uusijat": "recidivists",
        "ei_uusijat": "non_recidivists",
        "uusimisprosentti": "recidivism_pct",
    },
    COURT: {"sar1": "sentences"},
    CITIZENSHIP: {
        "syyttr-yht": "all_sanctions",
        "oiktuom_yht": "sentenced_in_court",
        "elink": "life_imprisonment",
        "ehdoton": "unconditional_imprisonment",
        "syyttr-yhdysk": "community_service",
        "ehdollin": "conditional_imprisonment",
        "sakko_tuo": "fined_in_court",
        "hyl_syy": "charges_dismissed",
    },
}
MAX_CELLS = 120_000
POST = r"open_data_pxweb_v1_post\(\s*'([^']+)',\s*'(\{.*?\})'\s*\)"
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


def _posts(sql: str) -> list[tuple[str, dict[str, dict]]]:
    return [
        (url, {item["code"]: item["selection"] for item in json.loads(body)["query"]})
        for url, body in re.findall(POST, sql, re.S)
    ]


def _run_offline(table_id: str, tmp_path: Path, labels: dict[str, dict[str, str]], rows: str) -> list[dict]:
    """Run the real facade SQL on local metadata and rows; only the first POST returns rows."""
    metadata = tmp_path / "metadata.json"
    variables = [{"code": code, "values": list(names), "valueTexts": list(names.values())} for code, names in labels.items()]
    metadata.write_text(json.dumps({"title": "t", "variables": variables}), encoding="utf-8")
    sql = _facades()[table_id].replace(f"read_text('{BASE_URL}{TABLES[table_id][0]}'", f"read_text('{metadata}'")
    first = iter([f"(VALUES {rows})"])
    sql = re.sub(POST, lambda _: next(first, f"(SELECT * FROM (VALUES {rows}) LIMIT 0)"), sql, flags=re.S)
    assert "https://" not in sql
    result = duckdb.connect().execute(sql)
    columns = [column[0] for column in result.description]
    assert columns == list(_tables()[table_id]["columns_hint"])
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def test_statfin_sentences_is_a_cc_by_pxweb_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice"]
    assert source["geography"] == [{"level": "country", "code": "FI"}]
    assert source["license_url"] == "https://stat.fi/org/lainsaadanto/copyright_en.html"
    assert "CC BY 4.0" in source["attribution"]
    assert source["release"]["latest"] == {"method": "static-pxweb-v1-post-query", "url": BASE_URL}
    assert [table["ref"] for table in source["tables"]] == [f"{NAMESPACE}.{name}" for name in TABLES]


def test_statfin_sentences_posts_stay_under_the_cell_cap_and_cover_every_year() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not set(re.findall(r"[a-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    for name, sql in _facades().items():
        px_table, sizes = TABLES[name]
        # Codes differ between tables, so labels must come from the table being read.
        assert set(re.findall(r"https://[^']+", sql)) == {BASE_URL + px_table}
        years: list[str] = []
        slices = set()
        for _, selections in _posts(sql):
            # A dimension left out of the query is collapsed or missing in the result.
            assert list(selections) == [*sizes, "contentscode"]
            assert selections["contentscode"]["values"] == list(MEASURES[name])
            counts = {
                code: sizes[code] if selection["filter"] == "all" else len(selection["values"])
                for code, selection in selections.items()
            }
            assert prod(counts.values()) <= MAX_CELLS
            years += selections.pop("timeperiod_y")["values"]
            slices.add(json.dumps(selections))
        assert len(years) == len(set(years)) == sizes["timeperiod_y"]
        assert years == [str(year) for year in range(int(years[0]), 2026)]
        # Every POST reads the same slice of the cube, only the years differ.
        assert len(slices) == 1


def test_statfin_sentences_court_slice_has_chapters_and_no_charge_counts() -> None:
    selections = _posts(_facades()[COURT])[0][1]
    offences = selections["rikokset_45_20190101"]["values"]

    assert offences[:2] == ["SSS", "5RLRIKO"]
    assert all(re.fullmatch(r"4\d\dLUKU", code) for code in offences[2:])
    # 78 to 80 count charges, not persons, so they would not fit the column.
    assert not {"78", "79", "80"} & set(selections["rikokset_41_20190101"]["values"])


def test_statfin_sentences_adds_labels_and_court_levels(tmp_path: Path) -> None:
    levels = {"SSS": "country", "YHE": "court of appeal area", "706": "court", "016": "court"}
    labels = {
        "rikokset_67_20190101": {**{code: f"{code} name" for code in levels}, "706": "District Court of Helsinki "},
        "rikokset_45_20190101": {"428LUKU": "Chapter 28"},
        "rikokset_41_20190101": {"10": "Prison"},
    }
    rows = ", ".join(f"('2025', '{code}', '428LUKU', '10', 7::DOUBLE)" for code in [*levels, "999"])
    result = {row["court_code"]: row for row in _run_offline(COURT, tmp_path, labels, rows)}

    assert {code: result[code]["court_level"] for code in levels} == levels
    assert result["706"] == {
        "year": 2025, "court_code": "706", "court": "District Court of Helsinki", "court_level": "court",
        "offence_code": "428LUKU", "offence": "Chapter 28", "sentence_code": "10", "sentence": "Prison", "sentences": 7.0,
    }  # fmt: skip
    # A code that is missing in the metadata stays visible, with a NULL label.
    assert result["999"]["court"] is None


def test_statfin_sentences_maps_positional_columns_in_cube_order(tmp_path: Path) -> None:
    [recidivism] = _run_offline(
        RECIDIVISM,
        tmp_path,
        {
            "sukupuoli_9_20180101": {"1": "Males"},
            "ikaryhma_10_20180101": {"15-17": "15 - 17"},
            "rikokset_57_20190101": {"1": "Thefts"},
            "rikokset_55_20190101": {"1": "Fine"},
        },
        "('2025', '1', '15-17', '1', '1', 4::DOUBLE, 1::DOUBLE, 3::DOUBLE, 25::DOUBLE)",
    )
    [citizenship] = _run_offline(
        CITIZENSHIP,
        tmp_path,
        {
            "rikokset_109_20190101": {"1": "Resident"},
            "kansalaisuus_14_20260401": {"246": "Finland"},
            "rikokset_58_20180101": {"AA": "Property"},
        },
        "('2025', '1', '246', 'AA', '01', " + ", ".join(f"{value}::DOUBLE" for value in range(8)) + ")",
    )

    # The same code '1' gets the label of its own dimension.
    assert [recidivism[column] for column in ("sex", "age", "offence", "sanction")] == ["Males", "15 - 17", "Thefts", "Fine"]
    assert [recidivism[column] for column in MEASURES[RECIDIVISM].values()] == [4.0, 1.0, 3.0, 25.0]
    assert (citizenship["residence"], citizenship["citizenship"], citizenship["offence"]) == ("Resident", "Finland", "Property")
    assert [citizenship[column] for column in MEASURES[CITIZENSHIP].values()] == [float(value) for value in range(8)]


def test_statfin_sentences_validation_pairs_select_the_same_slice() -> None:
    for name, table in _tables().items():
        px_table, sizes = TABLES[name]
        [validation] = table["validations"]
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}\n" in odd_sql

        [(url, selections)] = _posts(direct_sql)
        assert url == BASE_URL + px_table
        assert list(selections) == [*sizes, "contentscode"]
        for code, column in MEASURES[name].items():
            assert f'd."{code}" AS {column}' in direct_sql
        compared = []
        for code in sizes:
            values = selections[code]["values"]
            column = re.search(rf'd\."{code}"(?: AS INTEGER\))? AS (\w+)', direct_sql)
            if column is None:
                # The facade has no column for the dimension with a single code.
                assert sizes[code] == len(values) == 1
                continue
            listed = re.search(rf"\b{column[1]} IN \(([^)]*)\)", odd_sql)
            assert listed is not None
            assert re.findall(r"\w+", listed[1]) == values
            compared.append(column[1])
        assert compared == validation["order_by"]
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]


def test_statfin_sentences_warns_about_its_traps() -> None:
    traps = {
        RECIDIVISM: ("Do not use age groups for 2024", "convicted > 0", "less than three years", "code 'SSS'"),
        COURT: ("Filter court_level to one value", "Sentence types overlap", "cut in 2019", "19.7 million cells"),
        CITIZENSHIP: ("not rates", "'X' unknown citizenship", "never sum the column", "law of 2023", "petty fines fell"),
    }
    for name, table in _tables().items():
        warnings = "\n".join(table["warnings"])
        for trap in (*traps[name], "Never join them on offence_code", "once for each court decision", "120,000 cells"):
            assert trap in warnings
