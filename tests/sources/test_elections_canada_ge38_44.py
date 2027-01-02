from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "elections_canada.ge38-44"
NAMESPACE = "odd.elections_canada.ge38_44"
TABLE12_URLS = {
    2004: "zip://https://open.canada.ca/data/dataset/3d44e2da-3e36-45cf-ab2a-037801eaaa6b/resource/6ffdff30-1328-4b23-99c4-7d500b86709c/download/38th-ge-poll-by-polls-tables.zip/38th/table_tableau12.csv",
    2006: "zip://https://www.elections.ca/Scripts/OVR2006/25/data_donnees/pollbypoll_bureauparbureau_canada.zip/table_tableau12.csv",
    2008: "https://www.elections.ca/scripts/OVR2008/31/data/table_tableau12.csv",
    2011: "zip://https://www.elections.ca/scripts/OVR2011/34/data_donnees/pollbypoll_bureauparbureau_canada.zip/table_tableau12.csv",
    2015: "https://www.elections.ca/res/rep/off/ovr2015app/41/data_donnees/table_tableau12.csv",
    2019: "https://open.canada.ca/data/dataset/199e5070-2fd5-49d3-aa21-aece08964d18/resource/23253a8d-88d7-4710-8945-10ec896e5a11/download/table_tableau12.csv",
    2021: "https://open.canada.ca/data/dataset/065439a9-c194-4259-9c95-245a852be4a1/resource/8d6380a6-c1a3-4a19-b2ca-df0228ab4ddd/download/table_tableau12.csv",
}
POLL_GLOBS = {
    2019: "zip://https://www.elections.ca/res/rep/off/ovr2019app/51/data_donnees/pollresults_resultatsbureauCanada.zip/*.csv",
    2021: "zip://https://www.elections.ca/res/rep/off/ovr2021app/53/data_donnees/pollresults_resultatsbureauCanada.zip/*.csv",
}
CANDIDATE_COLUMNS = [
    "election_year", "province", "district_name", "district_number", "candidate", "candidate_residence",
    "candidate_occupation", "votes", "vote_pct", "majority", "majority_pct",
]
CANDIDATE_TYPES = [
    "INTEGER", "VARCHAR", "VARCHAR", "BIGINT", "VARCHAR", "VARCHAR", "VARCHAR", "BIGINT", "DOUBLE", "BIGINT", "DOUBLE",
]
POLL_COLUMNS = [
    "election_year", "district_number", "district_name_en", "district_name_fr", "polling_station", "polling_station_name",
    "void_poll", "no_poll_held", "merged_with", "rejected_ballots", "electors", "family_name", "middle_name", "first_name",
    "party_en", "party_fr", "incumbent", "elected", "votes",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}

# Miniature Table 12 files: the 2004/2006 layout (no riding number, Latin-1) and the
# 2008+ layout (riding name + number). The 2008 miniature ends with a row two columns
# short, as the real file does, which is why that year is read with null_padding.
MINI_T12_OLD = (
    "Province,Electoral District/Circonscription,Candidate/Candidat,Candidate Residence/Résidence du candidat,"
    "Candidate Occupation/Profession du candidat,Votes Obtained/Votes obtenus,"
    "Percentage of Votes Obtained /Pourcentage des votes obtenus,Majority/Majorité,Majority Percentage/Pourcentage de majorité\n"
    'Quebec/Québec,LaSalle--Émard,Paul Martin ** Liberal/Libéral,"Montréal, Que./Qc",Prime Minister/Premier ministre,25806,56.55,11805,25.87\n'
    'Quebec/Québec,LaSalle--Émard,Emma Arnould Bloc Québécois/Bloc Québécois,"Montréal, Que./Qc",Student/Étudiante,14001,30.68,,\n'
)
MINI_T12_NEW = (
    "Province,Electoral District Name/Nom de circonscription,Electoral District Number/Numéro de circonscription,"
    "Candidate/Candidat,Candidate Residence/Résidence du candidat,Candidate Occupation/Profession du candidat,"
    "Votes Obtained/Votes obtenus,Percentage of Votes Obtained /Pourcentage des votes obtenus,Majority/Majorité,"
    "Majority Percentage/Pourcentage de majorité\n"
    'Quebec/Québec,Papineau,24056,Justin Trudeau Liberal/Libéral,"Montréal, Que./Qc",Teacher/Enseignant,17724,41.47,1189,2.78\n'
    'Quebec/Québec,Papineau,24056,Vivian Barbot ** Bloc Québécois/Bloc Québécois,"Montréal, Que./Qc",Teacher/Enseignante,16535,38.69\n'
)
MINI_POLLS = (
    "Electoral District Number/Numéro de circonscription,Electoral District Name_English/Nom de circonscription_Anglais,"
    "Electoral District Name_French/Nom de circonscription_Français,Polling Station Number/Numéro du bureau de scrutin,"
    "Polling Station Name/Nom du bureau de scrutin,Void Poll Indicator/Indicateur de bureau supprimé,"
    "No Poll Held Indicator/Indicateur de bureau sans scrutin,Merge With/Fusionné avec,"
    "Rejected Ballots for Polling Station/Bulletins rejetés du bureau,Electors for Polling Station/Électeurs du bureau,"
    "Candidate’s Family Name/Nom de famille du candidat,Candidate’s Middle Name/Second prénom du candidat,"
    "Candidate’s First Name/Prénom du candidat,Political Affiliation Name_English/Appartenance politique_Anglais,"
    "Political Affiliation Name_French/Appartenance politique_Français,Incumbent Indicator/Indicateur_Candidat sortant,"
    "Elected Candidate Indicator/Indicateur du candidat élu,Candidate Poll Votes Count/Votes du candidat pour le bureau\n"
    "24056,Papineau,Papineau,1   ,Villeray,N,N,,2,350,Trudeau,,Justin,Liberal,Libéral,Y,Y,120\n"
    "24056,Papineau,Papineau,1   ,Villeray,N,N,,2,350,Boulerice,,Christine,NDP-New Democratic Party,NPD-Nouveau Parti démocratique,N,N,60\n"
    "24056,Papineau,Papineau,2   ,Villeray,N,N,1,0,0,Trudeau,,Justin,Liberal,Libéral,Y,Y,0\n"
    "24056,Papineau,Papineau,2   ,Villeray,N,N,1,0,0,Boulerice,,Christine,NDP-New Democratic Party,NPD-Nouveau Parti démocratique,N,N,0\n"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _branches(sql: str) -> list[str]:
    return sql.split(" UNION ALL ")


def _aliases(branch: str) -> list[str]:
    select_list = branch[: branch.index(" FROM read_csv(")]
    return re.findall(r" AS ([a-z_]+)(?:,|$)", select_list)


def _select_list(sql: str) -> str:
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    match = re.search(r"\n(WHERE|GROUP BY|ORDER BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_ge38_44_is_an_ogl_canada_source_with_zipfs() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "CA"}]
    assert source["license_url"] == "https://open.canada.ca/en/open-government-licence-canada"
    assert "Open Government Licence – Canada" in source["attribution"]
    assert "38th to 44th General Elections (2004-2021)" in source["attribution"]
    assert "stacks the seven Table 12 files" in source["attribution"]
    assert source["requirements"] == {
        "duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]
    }
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == ["candidate_results", "poll_results"]
    assert source["release"]["latest"]["source_release"] == "2021-09-20"
    assert "pinned" not in source["release"]


def test_ge38_44_discovery_sql_is_safe_and_stacks_every_election() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    # Native ValidateSourceControlledSql rejects any semicolon and blocked tokens.
    assert discover_sql.count(";") == 1
    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS

    rows = _discovery_rows()
    assert set(rows) == {"candidate_results", "poll_results"}
    for name, reader, path in rows.values():
        assert reader == "sql"
        assert ";" not in path
        assert len(duckdb.extract_statements(path)) == 1
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
        assert check_source_sql(SOURCE_ID, path) is True
        assert "union_by_name" not in path
        # Every branch produces exactly the documented columns, in order.
        for branch in _branches(path):
            assert _aliases(branch) == list(_tables()[name]["columns_hint"])

    candidates = _branches(rows["candidate_results"][2])
    assert [int(re.match(r"SELECT (\d{4}) AS election_year", b).group(1)) for b in candidates] == sorted(TABLE12_URLS)
    for year, branch in zip(sorted(TABLE12_URLS), candidates):
        assert f"read_csv('{TABLE12_URLS[year]}', header = true" in branch
        if year <= 2011:
            assert "encoding = 'latin-1'" in branch
        else:
            assert "encoding" not in branch
        assert ("null_padding = true" in branch) == (year == 2008)
        if year <= 2006:
            assert '"Electoral District/Circonscription" AS district_name, NULL::BIGINT AS district_number' in branch
            assert "Electoral District Number" not in branch
        else:
            assert '"Electoral District Number/Numéro de circonscription" AS district_number' in branch
            assert "'Electoral District Number/Numéro de circonscription': 'BIGINT'" in branch

    polls = _branches(rows["poll_results"][2])
    assert [int(re.match(r"SELECT (\d{4}) AS election_year", b).group(1)) for b in polls] == sorted(POLL_GLOBS)
    for year, branch in zip(sorted(POLL_GLOBS), polls):
        assert f"read_csv('{POLL_GLOBS[year]}', header = true" in branch
        assert 'trim("Polling Station Number/Numéro du bureau de scrutin") AS polling_station' in branch
        assert "'Polling Station Number/Numéro du bureau de scrutin': 'VARCHAR'" in branch
        assert "'Merge With/Fusionné avec': 'VARCHAR'" in branch


def test_ge38_44_candidate_reader_handles_both_table12_layouts(tmp_path: Path) -> None:
    old = tmp_path / "old.csv"
    new = tmp_path / "new.csv"
    # Both miniatures are Latin-1 like the real 2004-2011 files.
    old.write_text(MINI_T12_OLD, encoding="latin-1")
    new.write_text(MINI_T12_NEW, encoding="latin-1")
    branches = _branches(_discovery_rows()["candidate_results"][2])
    # Read local copies through the 2004 (old layout, latin-1) and 2008 (new layout,
    # null_padding) branches of the same reader SQL; zipfs and httpfs are not needed offline.
    sql = " UNION ALL ".join([
        branches[0].replace(TABLE12_URLS[2004], str(old)),
        branches[2].replace(TABLE12_URLS[2008], str(new)),
    ])
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [(d[0], d[1]) for d in described] == list(zip(CANDIDATE_COLUMNS, CANDIDATE_TYPES))

    rows = con.execute(f"SELECT * FROM ({sql}) ORDER BY election_year, votes DESC").fetchall()
    assert [(r[0], r[2], r[3], r[4], r[7], r[8], r[9], r[10]) for r in rows] == [
        (2004, "LaSalle--Émard", None, "Paul Martin ** Liberal/Libéral", 25806, 56.55, 11805, 25.87),
        (2004, "LaSalle--Émard", None, "Emma Arnould Bloc Québécois/Bloc Québécois", 14001, 30.68, None, None),
        (2008, "Papineau", 24056, "Justin Trudeau Liberal/Libéral", 17724, 41.47, 1189, 2.78),
        (2008, "Papineau", 24056, "Vivian Barbot ** Bloc Québécois/Bloc Québécois", 16535, 38.69, None, None),
    ]
    assert rows[0][1] == "Quebec/Québec" and rows[0][5] == "Montréal, Que./Qc"


def test_ge38_44_poll_reader_trims_codes_and_maps_indicators(tmp_path: Path) -> None:
    polls = tmp_path / "pollresults_resultatsbureau24056.csv"
    polls.write_text(MINI_POLLS, encoding="utf-8")
    branches = _branches(_discovery_rows()["poll_results"][2])
    sql = branches[1].replace(POLL_GLOBS[2021], str(polls))
    con = duckdb.connect()

    described = con.execute(f"DESCRIBE {sql}").fetchall()
    assert [d[0] for d in described] == POLL_COLUMNS
    types = dict((d[0], d[1]) for d in described)
    assert types["election_year"] == "INTEGER"
    assert types["polling_station"] == "VARCHAR" and types["merged_with"] == "VARCHAR"
    assert types["void_poll"] == types["no_poll_held"] == types["incumbent"] == types["elected"] == "BOOLEAN"
    assert types["votes"] == types["electors"] == types["rejected_ballots"] == "BIGINT"

    rows = con.execute(
        f"SELECT election_year, district_number, polling_station, merged_with, electors, family_name, party_en, incumbent, elected, votes "
        f"FROM ({sql}) ORDER BY polling_station, votes DESC"
    ).fetchall()
    assert rows == [
        (2021, 24056, "1", None, 350, "Trudeau", "Liberal", True, True, 120),
        (2021, 24056, "1", None, 350, "Boulerice", "NDP-New Democratic Party", False, False, 60),
        (2021, 24056, "2", "1", 0, "Trudeau", "Liberal", True, True, 0),
        (2021, 24056, "2", "1", 0, "Boulerice", "NDP-New Democratic Party", False, False, 0),
    ]


def test_ge38_44_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = f"{NAMESPACE}.{table_id}"
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "ge38_44"
        assert validation["source_release"] == "2021-09-20"
        assert validation["compare"] == "exact"
        assert validation["limit"] == 5
        direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
        assert f"FROM {ref}\nWHERE election_year = 2021\n" in odd_sql
        assert "read_" not in odd_sql
        assert _select_list(direct_sql) == _select_list(odd_sql)
        # The control query reads the 2021 file alone, so the facade's year filter is the only difference.
        assert _after_from(direct_sql) == _after_from(odd_sql).replace("WHERE election_year = 2021\n", "")

    tables = _tables()
    assert TABLE12_URLS[2021] in tables["candidate_results"]["validations"][0]["direct_sql"]
    assert POLL_GLOBS[2021] in tables["poll_results"]["validations"][0]["direct_sql"]
    assert "INSTALL zipfs FROM community;" in tables["poll_results"]["validations"][0]["direct_sql"]
    assert "zipfs" not in tables["candidate_results"]["validations"][0]["direct_sql"]


def test_ge38_44_hints_and_warnings_cover_years_boundaries_and_read_cost() -> None:
    tables = _tables()

    candidates = tables["candidate_results"]
    assert list(candidates["columns_hint"]) == CANDIDATE_COLUMNS
    assert "NULL for 2004 and 2006" in candidates["columns_hint"]["district_number"]
    candidate_warnings = "\n".join(candidates["warnings"])
    assert "Party is not a separate column" in candidate_warnings
    assert "308 to 338 ridings" in candidate_warnings
    assert "2004 and 2006 have no district_number" in candidate_warnings
    assert "zipfs" in candidate_warnings
    assert "elections_canada.ge45" in candidate_warnings
    assert any("election_year" in item for item in candidates["ask_for"])

    polls = tables["poll_results"]
    assert list(polls["columns_hint"]) == POLL_COLUMNS
    poll_warnings = "\n".join(polls["warnings"])
    assert "Always filter on one election_year" in poll_warnings
    assert "never sum them across candidates" in poll_warnings
    assert "merged_with" in poll_warnings
    assert "zipfs" in poll_warnings
    assert "format 1" in poll_warnings
    assert any("2019 or 2021" in item for item in polls["ask_for"])
