from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "oireachtas.open-data.members-and-divisions"
NAMESPACE = "odd.oireachtas.latest"
API_BASE = "https://api.oireachtas.ie/v1"
DAIL_34 = "chamber_id=https%3A%2F%2Fdata.oireachtas.ie%2Fie%2Foireachtas%2Fhouse%2Fdail%2F34"
SEANAD_27 = "chamber_id=https%3A%2F%2Fdata.oireachtas.ie%2Fie%2Foireachtas%2Fhouse%2Fseanad%2F27"
MEMBER_URLS = (
    f"{API_BASE}/members?{DAIL_34}&limit=1000",
    f"{API_BASE}/members?{SEANAD_27}&limit=1000",
)
DIVISION_URLS = (
    f"{API_BASE}/divisions?{DAIL_34}&limit=1000",
    f"{API_BASE}/divisions?{DAIL_34}&limit=1000&skip=1000",
    f"{API_BASE}/divisions?{SEANAD_27}&limit=1000",
    f"{API_BASE}/divisions?{SEANAD_27}&limit=1000&skip=1000",
)
PAGE_URLS = {
    "members": MEMBER_URLS,
    "divisions": DIVISION_URLS,
    "division_votes": DIVISION_URLS,
}
TABLE_REFS = {table_id: f"{NAMESPACE}.{table_id}" for table_id in PAGE_URLS}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
EXPECTED_COLUMNS = {
    "members": [
        "member_code", "full_name", "first_name", "last_name", "house", "house_code", "house_no",
        "membership_start", "membership_end", "party", "party_code", "party_history", "constituency",
        "constituency_code", "represent_type", "offices", "date_of_death", "uri",
    ],
    "divisions": [
        "division_date", "house", "house_code", "house_no", "vote_id", "outcome", "category", "is_bill",
        "subject", "debate_title", "ta_votes", "nil_votes", "staon_votes", "tellers", "debate_uri", "uri",
    ],
    "division_votes": [
        "division_uri", "division_date", "house_code", "vote_id", "vote", "vote_en", "member_code", "member_name",
    ],
}


def _membership(house_no: str, house_code: str, show_as: str, start: str, parties: list[tuple[str, str, str | None]],
                represent: tuple[str, str, str], offices: list[str], end: str | None = None) -> dict:
    return {
        "membership": {
            "uri": f"https://data.oireachtas.ie/ie/oireachtas/member/id/x/house/{house_code}/{house_no}",
            "dateRange": {"start": start, "end": end},
            "house": {"showAs": show_as, "houseNo": house_no, "chamberType": "house", "houseCode": house_code,
                      "uri": f"https://data.oireachtas.ie/ie/oireachtas/house/{house_code}/{house_no}"},
            "parties": [
                {"party": {"dateRange": {"start": p_start, "end": p_end}, "partyCode": code.replace(" ", "_"),
                           "showAs": code, "uri": None}}
                for code, p_start, p_end in parties
            ],
            "represents": [{"represent": {"uri": None, "representType": represent[0],
                                          "representCode": represent[1], "showAs": represent[2]}}],
            "offices": [{"office": {"dateRange": {"start": start, "end": None},
                                    "officeName": {"uri": None, "showAs": office}}} for office in offices],
            "committees": [{"committeeCode": "237", "role": [], "someFutureKey": 1}],
        }
    }


# One members page shaped like the live answer: head.counts plus results[].member.
# Eoin Hayes changed party twice (current party is the open-ended one), the
# Seanad member sits on a panel, and committees carry keys the facade ignores.
SAMPLE_MEMBERS_PAGE = {
    "head": {"counts": {"memberCount": 3, "resultCount": 3}},
    "results": [
        {"member": {
            "memberCode": "Eoin-Hayes.D.2024-11-29", "dateOfDeath": None, "image": False, "lastName": "Hayes",
            "wikiTitle": None, "gender": "", "fullName": "Eoin Hayes", "firstName": "Eoin", "showAs": "Hayes, Eoin",
            "pId": "EoinHayes", "uri": "https://data.oireachtas.ie/ie/oireachtas/member/id/Eoin-Hayes.D.2024-11-29",
            "memberships": [_membership("34", "dail", "34th Dáil", "2024-11-29",
                                        [("Social Democrats", "2024-11-29", "2025-01-10"),
                                         ("Independent", "2025-01-10", "2025-04-10"),
                                         ("Social Democrats", "2025-04-10", None)],
                                        ("constituency", "Dublin-Bay-South", "Dublin Bay South"), [])],
        }},
        {"member": {
            "memberCode": "Catherine-Connolly.D.2016-10-03", "dateOfDeath": None, "image": True,
            "lastName": "Connolly", "wikiTitle": None, "gender": "", "fullName": "Catherine Connolly",
            "firstName": "Catherine", "showAs": "Connolly, Catherine", "pId": "CatherineConnolly",
            "uri": "https://data.oireachtas.ie/ie/oireachtas/member/id/Catherine-Connolly.D.2016-10-03",
            "memberships": [_membership("34", "dail", "34th Dáil", "2024-11-29",
                                        [("Independent", "2024-11-29", None)],
                                        ("constituency", "Galway-West", "Galway West"), [], end="2025-10-25")],
        }},
        {"member": {
            "memberCode": "Aidan-Davitt.S.2016-04-25", "dateOfDeath": None, "image": False, "lastName": "Davitt",
            "wikiTitle": None, "gender": "", "fullName": "Aidan Davitt", "firstName": "Aidan",
            "showAs": "Davitt, Aidan", "pId": "AidanDavitt",
            "uri": "https://data.oireachtas.ie/ie/oireachtas/member/id/Aidan-Davitt.S.2016-04-25",
            "memberships": [_membership("27", "seanad", "27th Seanad", "2025-01-29",
                                        [("Fianna Fáil", "2025-01-29", None)],
                                        ("panel", "Industrial-and-Commercial-Panel", "Industrial and Commercial Panel"),
                                        ["Leas-Chathaoirleach"])],
        }},
    ],
}


def _member_vote(code: str, show_as: str) -> dict:
    return {"member": {"showAs": show_as, "memberCode": code,
                       "uri": f"https://data.oireachtas.ie/ie/oireachtas/member/id/{code}"}}


# One divisions page: two Dáil divisions with Irish tally names; the second has
# no Staon votes (empty list) and an extra key the facade ignores.
SAMPLE_DIVISIONS_PAGE = {
    "head": {"counts": {"divisionCount": 2, "resultCount": 2}},
    "results": [
        {"division": {
            "date": "2024-12-18", "category": "Division", "isBill": False,
            "house": {"showAs": "34th Dáil", "committeeCode": "", "houseCode": "dail", "chamberType": "house",
                      "houseNo": "34", "uri": "https://data.oireachtas.ie/ie/oireachtas/house/dail/34"},
            "chamber": {"uri": "https://data.oireachtas.ie/ie/oireachtas/def/house/dail", "showAs": "Dáil Éireann"},
            "voteId": "vote_162", "outcome": "Lost",
            "uri": "https://data.oireachtas.ie/ie/oireachtas/division/house/dail/34/2024-12-18/vote_162",
            "subject": {"showAs": "Question put: ", "uri": None}, "datetime": "2024-12-18T09:00:00+00:00",
            "tellers": "Tellers: Tá, Deputies Denise Mitchell and Pádraig Mac Lochlainn; Níl, Deputies Cormac Devlin and Hildegarde Naughton.",
            "voteNote": "",
            "debate": {"showAs": "Taoiseach a Ainmniú - Nomination of Taoiseach", "debateSection": "dbsect_5",
                       "uri": "https://data.oireachtas.ie/akn/ie/debateRecord/dail/2024-12-18/debate/main",
                       "formats": {"xml": {"uri": "x"}, "pdf": None}},
            "tallies": {
                "taVotes": {"showAs": "Tá", "tally": 2,
                            "members": [_member_vote("Pearse-Doherty.D.2011-03-09", "Doherty, Pearse."),
                                        _member_vote("Ivana-Bacik.S.2007-07-23", "Bacik, Ivana.")]},
                "nilVotes": {"showAs": "Níl", "tally": 1,
                             "members": [_member_vote("Aindrias-Moynihan.D.2016-10-03", "Moynihan, Aindrias.")]},
                "staonVotes": {"showAs": "Staon", "tally": 1,
                               "members": [_member_vote("Eoin-Hayes.D.2024-11-29", "Hayes, Eoin.")]},
            },
        }},
        {"division": {
            "date": "2024-12-18", "category": "Division", "isBill": True,
            "house": {"showAs": "34th Dáil", "committeeCode": "", "houseCode": "dail", "chamberType": "house",
                      "houseNo": "34", "uri": "https://data.oireachtas.ie/ie/oireachtas/house/dail/34"},
            "chamber": {"uri": "https://data.oireachtas.ie/ie/oireachtas/def/house/dail", "showAs": "Dáil Éireann"},
            "voteId": "vote_163", "outcome": "Carried",
            "uri": "https://data.oireachtas.ie/ie/oireachtas/division/house/dail/34/2024-12-18/vote_163",
            "subject": {"showAs": "Question put: ", "uri": None}, "datetime": "2024-12-18T09:00:00+00:00",
            "tellers": "Tellers: Tá, Deputies Cormac Devlin and Hildegarde Naughton; Níl, Deputies Cian O'Callaghan and Pádraig Mac Lochlainn.",
            "voteNote": "", "someFutureKey": "ignored",
            "debate": {"showAs": "Adjournment of Dáil", "debateSection": "dbsect_9",
                       "uri": "https://data.oireachtas.ie/akn/ie/debateRecord/dail/2024-12-18/debate/main",
                       "formats": {"xml": {"uri": "x"}, "pdf": None}},
            "tallies": {
                "taVotes": {"showAs": "Tá", "tally": 1,
                            "members": [_member_vote("Aindrias-Moynihan.D.2016-10-03", "Moynihan, Aindrias.")]},
                "nilVotes": {"showAs": "Níl", "tally": 1,
                             "members": [_member_vote("Pearse-Doherty.D.2011-03-09", "Doherty, Pearse.")]},
                "staonVotes": {"showAs": "Staon", "tally": 0, "members": []},
            },
        }},
    ],
}
EMPTY_DIVISIONS_PAGE = {"head": {"counts": {"divisionCount": 2, "resultCount": 2}}, "results": []}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple[str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def _local_path(table_id: str, members_file: Path | None = None, divisions_file: Path | None = None,
                empty_file: Path | None = None) -> str:
    _, path = _discovery_rows()[table_id]
    for url in MEMBER_URLS:
        if members_file is not None:
            path = path.replace(f"'{url}'", f"'{members_file.as_posix()}'")
    for url in DIVISION_URLS:
        target = empty_file if "skip=1000" in url else divisions_file
        if target is not None:
            path = path.replace(f"'{url}'", f"'{target.as_posix()}'")
    assert "https://" not in path, path
    return path


def test_oireachtas_is_a_keyless_cc_by_json_api_over_the_current_houses() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "IE"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("Houses of the Oireachtas Service")
    assert "api.oireachtas.ie" in source["authority"]
    assert source["license_url"] == "https://www.oireachtas.ie/en/open-data/license"
    assert "CC BY 4.0" in source["attribution"]
    assert "Oireachtas (Open Data) PSI Licence" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-oireachtas-api-current-terms"
    assert source["release"]["latest"]["url"] == MEMBER_URLS[0]
    assert "resolve_sql" not in source["release"]["latest"]
    assert "pinned" not in source["release"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(PAGE_URLS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_oireachtas_tables_each_carry_one_exact_floating_validation() -> None:
    tables = _tables()
    discover_sql = _source()["discovery"]["discover_sql"]
    expected_order = {"members": ["member_code"], "divisions": ["uri"], "division_votes": ["member_code"]}
    expected_limit = {"members": 5, "divisions": 5, "division_votes": 20}

    for table_id, table_ref in TABLE_REFS.items():
        table = tables[table_id]
        assert table["ref"] == table_ref
        assert table["rows_estimate"] > 0
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["rows_basis"] == "full"
        [validation] = table["validations"]
        assert validation["id"] == table_ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert "source_release" not in validation
        assert validation["compare"] == "exact"
        assert validation["order_by"] == expected_order[table_id]
        assert validation["limit"] == expected_limit[table_id]

        assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;\n")
        assert "unnest(results)" in validation["direct_sql"]
        assert "columns = {results: 'STRUCT(" in validation["direct_sql"]
        assert f"'{PAGE_URLS[table_id][0]}'" in validation["direct_sql"]
        assert f"ORDER BY {expected_order[table_id][0]}" in validation["direct_sql"]
        for url in PAGE_URLS[table_id]:
            assert f"''{url}''" in discover_sql

        assert validation["odd_sql"].startswith(
            "LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n"
        )
        assert f"FROM {table_ref}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert f"ORDER BY {expected_order[table_id][0]}" in validation["odd_sql"]
        assert f"LIMIT {expected_limit[table_id]};" in validation["odd_sql"]

    # Only the two current house terms are referenced, never the `chamber=dail`
    # filter that mixes select committee divisions into the result.
    assert "chamber=" not in discover_sql
    assert "dail%2F33" not in discover_sql
    # one members URL plus two divisions pages per facade (divisions, division_votes)
    assert discover_sql.count("house%2Fdail%2F34") == 1 + 2 * 2
    assert discover_sql.count("house%2Fseanad%2F27") == 1 + 2 * 2
    assert discover_sql.count("skip=1000") == 4
    assert "limit=1000" in discover_sql and "limit=200" not in discover_sql


def test_oireachtas_discovery_sql_is_single_statement_and_blocklist_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # Native ValidateSourceControlledSql rejects any literal ';' (even inside
    # string literals), so the whole discover_sql must be one statement.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")

    rows = _discovery_rows()
    assert list(rows) == list(PAGE_URLS)
    for table_id, (reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert path.lstrip().upper().startswith("SELECT ")
        assert "unnest(results)" in path
        assert "read_json(" in path
        assert "read_json_auto" not in path
        for url in PAGE_URLS[table_id]:
            assert f"'{url}'" in path
        nested_tokens = set(re.findall(r"[A-Za-z0-9_]+", path.lower()))
        assert not nested_tokens & BLOCKED_TOKENS
    # Irish tally names are the only ones upstream; there is no yesVotes key.
    assert "taVotes" in rows["divisions"][1] and "nilVotes" in rows["divisions"][1] and "staonVotes" in rows["divisions"][1]
    assert "yesVotes" not in rows["divisions"][1]
    assert "committees" not in rows["members"][1]


def test_oireachtas_columns_hint_keys_are_real_facade_columns(tmp_path: Path) -> None:
    members_file = tmp_path / "members.json"
    members_file.write_text(json.dumps(SAMPLE_MEMBERS_PAGE, ensure_ascii=False), encoding="utf-8")
    divisions_file = tmp_path / "divisions.json"
    divisions_file.write_text(json.dumps(SAMPLE_DIVISIONS_PAGE, ensure_ascii=False), encoding="utf-8")
    empty_file = tmp_path / "empty.json"
    empty_file.write_text(json.dumps(EMPTY_DIVISIONS_PAGE), encoding="utf-8")
    tables = _tables()
    con = duckdb.connect()

    for table_id in PAGE_URLS:
        local_sql = _local_path(table_id, members_file, divisions_file, empty_file)
        columns = [row[0] for row in con.execute(f"DESCRIBE {local_sql}").fetchall()]
        assert columns == EXPECTED_COLUMNS[table_id], table_id
        hint_keys = set(tables[table_id]["columns_hint"])
        assert hint_keys <= set(columns), (table_id, hint_keys - set(columns))


def test_oireachtas_members_facade_explodes_memberships_and_picks_the_current_party(tmp_path: Path) -> None:
    members_file = tmp_path / "members.json"
    members_file.write_text(json.dumps(SAMPLE_MEMBERS_PAGE, ensure_ascii=False), encoding="utf-8")
    local_sql = _local_path("members", members_file=members_file)
    con = duckdb.connect()

    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE {local_sql}").fetchall()}
    assert types["house_no"] == "INTEGER"
    assert types["membership_start"] == "DATE" and types["membership_end"] == "DATE"
    assert types["party_history"] == "VARCHAR[]" and types["offices"] == "VARCHAR[]"
    assert types["date_of_death"] == "DATE"

    rows = con.execute(
        f"SELECT member_code, full_name, house, house_code, house_no, membership_end, party, party_code, "
        f"party_history, constituency, represent_type, offices FROM ({local_sql}) ORDER BY member_code"
    ).fetchall()
    # Both member URLs point at the same file, so each member appears twice;
    # the real pages are disjoint (one house term each).
    assert rows == [
        ("Aidan-Davitt.S.2016-04-25", "Aidan Davitt", "27th Seanad", "seanad", 27, None, "Fianna Fáil", "Fianna_Fáil",
         ["Fianna Fáil"], "Industrial and Commercial Panel", "panel", ["Leas-Chathaoirleach"]),
        ("Aidan-Davitt.S.2016-04-25", "Aidan Davitt", "27th Seanad", "seanad", 27, None, "Fianna Fáil", "Fianna_Fáil",
         ["Fianna Fáil"], "Industrial and Commercial Panel", "panel", ["Leas-Chathaoirleach"]),
        ("Catherine-Connolly.D.2016-10-03", "Catherine Connolly", "34th Dáil", "dail", 34,
         date(2025, 10, 25), "Independent", "Independent", ["Independent"],
         "Galway West", "constituency", []),
        ("Catherine-Connolly.D.2016-10-03", "Catherine Connolly", "34th Dáil", "dail", 34,
         date(2025, 10, 25), "Independent", "Independent", ["Independent"],
         "Galway West", "constituency", []),
        ("Eoin-Hayes.D.2024-11-29", "Eoin Hayes", "34th Dáil", "dail", 34, None, "Social Democrats",
         "Social_Democrats", ["Social Democrats", "Independent", "Social Democrats"], "Dublin Bay South",
         "constituency", []),
        ("Eoin-Hayes.D.2024-11-29", "Eoin Hayes", "34th Dáil", "dail", 34, None, "Social Democrats",
         "Social_Democrats", ["Social Democrats", "Independent", "Social Democrats"], "Dublin Bay South",
         "constituency", []),
    ]


def test_oireachtas_division_facades_keep_irish_tallies_and_explode_member_votes(tmp_path: Path) -> None:
    divisions_file = tmp_path / "divisions.json"
    divisions_file.write_text(json.dumps(SAMPLE_DIVISIONS_PAGE, ensure_ascii=False), encoding="utf-8")
    empty_file = tmp_path / "empty.json"
    empty_file.write_text(json.dumps(EMPTY_DIVISIONS_PAGE), encoding="utf-8")
    con = duckdb.connect()

    divisions_sql = _local_path("divisions", divisions_file=divisions_file, empty_file=empty_file)
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE {divisions_sql}").fetchall()}
    assert types["division_date"] == "DATE" and types["is_bill"] == "BOOLEAN"
    assert types["ta_votes"] == types["nil_votes"] == types["staon_votes"] == "BIGINT"
    rows = con.execute(
        f"SELECT division_date, house_code, vote_id, outcome, is_bill, debate_title, ta_votes, nil_votes, staon_votes "
        f"FROM ({divisions_sql}) ORDER BY uri"
    ).fetchall()
    # The Dáil and Seanad skip=0 URLs both point at the sample file (the
    # skip=1000 pages are empty), so each division appears twice.
    assert rows == [
        (date(2024, 12, 18), "dail", "vote_162", "Lost", False,
         "Taoiseach a Ainmniú - Nomination of Taoiseach", 2, 1, 1),
        (date(2024, 12, 18), "dail", "vote_162", "Lost", False,
         "Taoiseach a Ainmniú - Nomination of Taoiseach", 2, 1, 1),
        (date(2024, 12, 18), "dail", "vote_163", "Carried", True, "Adjournment of Dáil", 1, 1, 0),
        (date(2024, 12, 18), "dail", "vote_163", "Carried", True, "Adjournment of Dáil", 1, 1, 0),
    ]

    votes_sql = _local_path("division_votes", divisions_file=divisions_file, empty_file=empty_file)
    votes = con.execute(
        f"SELECT vote_id, vote, vote_en, member_code, member_name FROM ({votes_sql}) "
        f"WHERE division_uri LIKE '%vote_162' ORDER BY vote_en, member_code"
    ).fetchall()
    assert votes == [
        ("vote_162", "Staon", "abstain", "Eoin-Hayes.D.2024-11-29", "Hayes, Eoin."),
        ("vote_162", "Staon", "abstain", "Eoin-Hayes.D.2024-11-29", "Hayes, Eoin."),
        ("vote_162", "Níl", "no", "Aindrias-Moynihan.D.2016-10-03", "Moynihan, Aindrias."),
        ("vote_162", "Níl", "no", "Aindrias-Moynihan.D.2016-10-03", "Moynihan, Aindrias."),
        ("vote_162", "Tá", "yes", "Ivana-Bacik.S.2007-07-23", "Bacik, Ivana."),
        ("vote_162", "Tá", "yes", "Ivana-Bacik.S.2007-07-23", "Bacik, Ivana."),
        ("vote_162", "Tá", "yes", "Pearse-Doherty.D.2011-03-09", "Doherty, Pearse."),
        ("vote_162", "Tá", "yes", "Pearse-Doherty.D.2011-03-09", "Doherty, Pearse."),
    ]
    # Tallies and exploded member votes agree: every member list has as many
    # entries as its tally, and an empty Staon list yields no row.
    [(total_votes, total_tally)] = con.execute(
        f"SELECT (SELECT count(*) FROM ({votes_sql})), "
        f"(SELECT sum(ta_votes + nil_votes + staon_votes) FROM ({divisions_sql}))"
    ).fetchall()
    assert total_votes == total_tally == 12


def test_oireachtas_hints_warn_about_fixed_terms_irish_tallies_and_memberships() -> None:
    tables = _tables()

    for table_id, table in tables.items():
        warnings = "\n".join(table["warnings"]).casefold()
        assert "34th dáil" in warnings and "27th seanad" in warnings, table_id
        assert "limit=1000" in warnings, table_id
        assert "same session" in warnings, table_id
        assert "smoke sample" in warnings and "2026-12-26" in warnings, table_id
        ask_for = "\n".join(table["ask_for"]).casefold()
        assert "house" in ask_for, table_id
        assert "limit" in ask_for, table_id

    members = tables["members"]
    assert "one membership, not one person" in "\n".join(members["warnings"])
    assert "party_history" in "\n".join(members["warnings"])
    assert "gender is blank" in "\n".join(members["warnings"])
    assert "division_votes.member_code" in members["columns_hint"]["member_code"]
    assert "Nominated by the Taoiseach" in members["columns_hint"]["constituency"]

    divisions = tables["divisions"]
    assert "yesVotes" in "\n".join(divisions["warnings"])
    assert "staon_votes is NULL on all 261 Seanad divisions" in "\n".join(divisions["warnings"])
    assert "vote_id is not unique" in "\n".join(divisions["warnings"])
    assert "'_'" in divisions["columns_hint"]["outcome"]
    assert "Tá (yes)" in divisions["columns_hint"]["ta_votes"]
    assert "select committee" in "\n".join(divisions["warnings"])
    assert "division_votes" in "\n".join(divisions["warnings"])
    assert "422" in "\n".join(divisions["warnings"])

    votes = tables["division_votes"]
    assert "absent members have no row" in "\n".join(votes["warnings"]).casefold()
    assert "join on member_code" in "\n".join(votes["warnings"])
    assert "'yes', 'no' or 'abstain'" in votes["columns_hint"]["vote_en"]


def test_oireachtas_list_items_are_strings() -> None:
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and item.strip() for item in items), (table["id"], key)
