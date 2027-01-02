from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "elections_bc.referendum2018"
NAMESPACE = "odd.elections_bc_referendum2018.latest"
DATASET = "https://catalogue.data.gov.bc.ca/dataset/a696ccef-6e52-4950-9b05-b8074f7f31f3/resource/"
TABULATION_URL = DATASET + "8230e8f4-305f-40cd-b350-62954b9b3368/download/2018-referendum-tabulation-data-file.csv"
PARTICIPATION_URL = DATASET + "ad384d5b-c04d-48a3-9f11-f231196e107c/download/2018-referendum-participation-data.csv"
MARK_COLUMNS = [
    "q1_fptp", "q1_pr", "q2_dmp_1st", "q2_mmp_1st", "q2_rup_1st",
    "q2_dmp_2nd", "q2_mmp_2nd", "q2_rup_2nd", "q2_dmp_3rd", "q2_mmp_3rd", "q2_rup_3rd",
]  # fmt: skip
BALLOT_COLUMNS = [
    "ballot_count", "ed_code", "ed_name", "q1_valid_vote", "q2_valid_vote", "rejected_ballot",
    "q1_choice", "q2_1st_choice", "q2_2nd_choice", "q2_round2_choice", *MARK_COLUMNS,
]  # fmt: skip
TURNOUT_COLUMNS = ["ed_code", "ed_name", "age_group", "voters", "registered_voters", "turnout"]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip
FPTP = "The current First Past the Post voting system"
PR = "A proportional representation voting system"
DMP = "Dual Member Proportional (DMP)"
MMP = "Mixed Member Proportional (MMP)"
RUP = "Rural-Urban Proportional (RUP)"
NONE = "None / Invalid choice"


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple[str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def _select_list(sql: str) -> str:
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> list[str]:
    match = re.search(r"\n(WHERE|GROUP BY|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :].strip().splitlines()


def test_referendum_is_an_elections_bc_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "state", "code": "CA-BC"}]
    assert source["license_url"] == "https://www.elections.bc.ca/docs/EBC-Open-Data-Licence.pdf"
    assert source["attribution"].startswith("Contains information licenced under the Elections BC Open Data Licence")
    assert "2018-referendum-voting-results" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["source_release"] == "2020-02-06"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["ballot_patterns", "turnout_by_age"]
    for table in source["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert table["rows_basis"] == "full"


def test_referendum_discovery_sql_is_safe_and_parses() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert list(rows) == ["ballot_patterns", "turnout_by_age"]
    for name, (reader, path) in rows.items():
        assert reader == "sql", name
        assert ";" not in path, name
        assert len(duckdb.connect().extract_statements(path)) == 1, name

    _reader, ballots = rows["ballot_patterns"]
    assert f"read_csv('{TABULATION_URL}'" in ballots
    assert "nullstr = 'NA'" in ballots
    for column in BALLOT_COLUMNS:
        assert f" AS {column}" in ballots, column
    # Every count and mark flag is pinned, so 'NA' on rejected-ballot rows cannot widen them to VARCHAR.
    for upstream in ("Ballot_Count", "Q1_Valid_Vote", "Q2_Valid_Vote", "Rejected_Ballot",
                     "Q1_FPTP", "Q1_PR", "Q2_DMP_1st", "Q2_MMP_1st", "Q2_RUP_1st",
                     "Q2_DMP_2nd", "Q2_MMP_2nd", "Q2_RUP_2nd", "Q2_DMP_3rd", "Q2_MMP_3rd", "Q2_RUP_3rd"):  # fmt: skip
        assert f"'{upstream}': 'BIGINT'" in ballots, upstream

    _reader, turnout = rows["turnout_by_age"]
    assert f"read_csv('{PARTICIPATION_URL}'" in turnout
    for column in TURNOUT_COLUMNS:
        assert f" AS {column}" in turnout, column
    assert "'PARTICIPATION': 'BIGINT'" in turnout
    assert "'REGISTERED_VOTERS': 'BIGINT'" in turnout
    assert "replace(PARTICIPATION_RATE, '%', '')" in turnout


def test_ballot_patterns_reader_applies_the_two_round_count_on_a_sample(tmp_path: Path) -> None:
    _reader, path = _discovery_rows()["ballot_patterns"]
    header = (
        "Ballot_Count,ED_Code,ED_Name,Q1_Valid_Vote,Q2_Valid_Vote,Rejected_Ballot,Q1_Choice,Q2_1st_Choice,Q2_2nd_Choice,"
        "Q1_FPTP,Q1_PR,Q2_DMP_1st,Q2_MMP_1st,Q2_RUP_1st,Q2_DMP_2nd,Q2_MMP_2nd,Q2_RUP_2nd,Q2_DMP_3rd,Q2_MMP_3rd,Q2_RUP_3rd\r\n"
    )
    rows = [
        # Q1 only: FPTP, nothing valid on Q2.
        f"8273,ABM,Abbotsford-Mission,1,0,0,{FPTP},{NONE},{NONE},1,0,0,0,0,0,0,0,0,0,0\r\n",
        # Both questions: FPTP, DMP then MMP. Round 2 keeps the first choice.
        f"972,ABM,Abbotsford-Mission,1,1,0,{FPTP},{DMP},{MMP},1,0,1,0,0,0,1,0,0,0,1\r\n",
        # RUP first, MMP second: transferred to MMP in round 2.
        f"861,ABM,Abbotsford-Mission,1,1,0,{PR},{RUP},{MMP},0,1,0,0,1,0,1,0,1,0,0\r\n",
        # RUP first, no valid second choice: exhausted.
        f"40,ABM,Abbotsford-Mission,0,1,0,{NONE},{RUP},{NONE},0,0,0,0,1,0,0,0,0,0,0\r\n",
        # RUP first and RUP second again: not transferable, exhausted.
        f"5,ABM,Abbotsford-Mission,1,1,0,{PR},{RUP},{RUP},0,1,0,0,1,0,0,1,0,0,0\r\n",
        # Rejected ballot with unknown district: marks are 'NA'.
        f"26,ZZZ,District unknown,0,0,1,{NONE},{NONE},{NONE},NA,NA,NA,NA,NA,NA,NA,NA,NA,NA,NA\r\n",
    ]
    sample_path = tmp_path / "tabulation_sample.csv"
    sample_path.write_text(header + "".join(rows), encoding="utf-8")
    local_sql = path.replace(TABULATION_URL, str(sample_path))

    relation = duckdb.connect().sql(local_sql)
    assert relation.columns == BALLOT_COLUMNS
    types = dict(zip(relation.columns, (str(t) for t in relation.types)))
    assert types["ballot_count"] == "BIGINT"
    assert types["q2_round2_choice"] == "VARCHAR"
    assert all(types[column] == "BIGINT" for column in MARK_COLUMNS)

    fetched = relation.order("ballot_count DESC").fetchall()
    by_count = {row[0]: row for row in fetched}
    assert [row[0] for row in fetched] == [8273, 972, 861, 40, 26, 5]
    round2 = {count: row[BALLOT_COLUMNS.index("q2_round2_choice")] for count, row in by_count.items()}
    assert round2 == {8273: None, 972: DMP, 861: MMP, 40: "Exhausted", 5: "Exhausted", 26: None}
    rejected = by_count[26]
    assert rejected[1:3] == ("ZZZ", "District unknown")
    assert rejected[5] == 1
    assert all(rejected[BALLOT_COLUMNS.index(column)] is None for column in MARK_COLUMNS)
    assert by_count[972][BALLOT_COLUMNS.index("q2_rup_3rd")] == 1


def test_turnout_by_age_reader_turns_the_rate_into_a_share(tmp_path: Path) -> None:
    _reader, path = _discovery_rows()["turnout_by_age"]
    sample = (
        "ED_ABBREVIATION,ED_NAME,AGE_GROUP,PARTICIPATION,REGISTERED_VOTERS,PARTICIPATION_RATE\r\n"
        "ABM,Abbotsford-Mission,18 - 24,1005,3413,29.45%\r\n"
        "ABM,Abbotsford-Mission,75+,1856,3059,60.67%\r\n"
    )
    sample_path = tmp_path / "participation_sample.csv"
    sample_path.write_text(sample, encoding="utf-8")
    local_sql = path.replace(PARTICIPATION_URL, str(sample_path))

    relation = duckdb.connect().sql(local_sql)
    assert relation.columns == TURNOUT_COLUMNS
    assert str(relation.types[3]) == "BIGINT"
    assert str(relation.types[-1]) == "DOUBLE"
    assert relation.order("age_group").fetchall() == [
        ("ABM", "Abbotsford-Mission", "18 - 24", 1005, 3413, 0.2945),
        ("ABM", "Abbotsford-Mission", "75+", 1856, 3059, 0.6067),
    ]


def test_ballot_patterns_validation_pair_matches() -> None:
    table = _tables()["ballot_patterns"]
    ref = f"{NAMESPACE}.ballot_patterns"
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2020-02-06"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["ballots"]
    assert validation["limit"] == 2
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert TABULATION_URL in direct_sql
    assert "nullstr = 'NA'" in direct_sql
    assert f"FROM {ref}\n" in odd_sql
    assert "read_" not in odd_sql
    assert _select_list(odd_sql) == "\nSELECT q1_choice, sum(ballot_count)::BIGINT AS ballots"
    assert _select_list(direct_sql) == "\nSELECT Q1_Choice AS q1_choice, sum(Ballot_Count)::BIGINT AS ballots"
    assert _after_from(direct_sql) == ["WHERE Q1_Valid_Vote = 1", "GROUP BY 1", "ORDER BY ballots DESC", "LIMIT 2;"]
    assert _after_from(odd_sql) == ["WHERE q1_valid_vote = 1", "GROUP BY 1", "ORDER BY ballots DESC", "LIMIT 2;"]


def test_turnout_by_age_validation_pair_matches() -> None:
    table = _tables()["turnout_by_age"]
    ref = f"{NAMESPACE}.turnout_by_age"
    (validation,) = table["validations"]
    assert validation["id"] == ref
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2020-02-06"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["age_group"]
    assert validation["limit"] == 3
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert PARTICIPATION_URL in direct_sql
    assert f"FROM {ref}\n" in odd_sql
    assert "read_" not in odd_sql
    assert _select_list(odd_sql) == "\nSELECT age_group, sum(voters)::BIGINT AS voters, sum(registered_voters)::BIGINT AS registered_voters"
    assert "sum(PARTICIPATION)::BIGINT AS voters, sum(REGISTERED_VOTERS)::BIGINT AS registered_voters" in _select_list(direct_sql)
    assert _after_from(direct_sql) == _after_from(odd_sql) == ["GROUP BY 1", "ORDER BY age_group", "LIMIT 3;"]


def test_referendum_hints_and_warnings() -> None:
    tables = _tables()
    ballots = tables["ballot_patterns"]
    assert list(ballots["columns_hint"]) == BALLOT_COLUMNS
    assert "'ZZZ'" in ballots["columns_hint"]["ed_code"]
    assert "Exhausted" in ballots["columns_hint"]["q2_round2_choice"]
    assert "NULL on rejected ballots" in ballots["columns_hint"]["q1_fptp"]
    warnings = "\n".join(ballots["warnings"])
    assert "Always sum(ballot_count)" in warnings
    assert "q1_valid_vote = 1" in warnings and "q2_valid_vote = 1" in warnings
    assert "counted in two rounds" in warnings
    assert "q2_round2_choice is derived by ODD" in warnings
    assert "nullstr = 'NA'" in warnings
    assert "elections_bc.provincial" in warnings

    turnout = tables["turnout_by_age"]
    assert list(turnout["columns_hint"]) == TURNOUT_COLUMNS
    assert "'75+'" in turnout["columns_hint"]["age_group"]
    assert "0 to 1" in turnout["columns_hint"]["turnout"]
    warnings = "\n".join(turnout["warnings"])
    assert "There is no total row" in warnings
    assert "do not average turnout across rows" in warnings
    assert "'ZZZ'" in warnings
    assert "'18 - 24' not '18-24'" in warnings
