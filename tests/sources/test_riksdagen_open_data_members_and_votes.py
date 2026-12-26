from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "riksdagen.open-data.members-and-votes"
NAMESPACE = "odd.riksdagen.latest"
PERSONLISTA_URL = "https://data.riksdagen.se/personlista/?utformat=json"
DOKUMENTLISTA_URL = "https://data.riksdagen.se/dokumentlista/?doktyp=votering&sort=datum&sortorder=desc&sz=1&utformat=json"
VOTERINGLISTA_PREFIX = "https://data.riksdagen.se/voteringlista/?"
PINNED_VARIABLE = "riksdagen_votes_release"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
MEMBER_COLUMNS = [
    "intressent_id", "tilltalsnamn", "efternamn", "sorteringsnamn", "parti", "valkrets", "kon", "fodd_ar",
    "status", "uppdrag", "uppgifter", "sourceid", "person_url_xml", "systemdatum",
]
VOTE_COLUMNS = [
    "votering_id", "rm", "beteckning", "punkt", "punkttyp", "avser", "votering", "intressent_id", "namn",
    "fornamn", "efternamn", "parti", "valkrets", "kon", "fodd", "banknummer", "rost", "dok_id",
    "votering_url_xml", "systemdatum",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _discovery_rows(release: str) -> dict[str, str]:
    """Table name -> source-controlled table SQL for one release, without any network."""
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release).strip().rstrip(";")
    rows = duckdb.connect().execute(discover_sql).fetchall()
    assert [(row[0], row[1]) for row in rows] == [("members", "sql"), ("member_votes", "sql")]
    return {row[0]: row[2] for row in rows}


def _votes_url(table_sql: str) -> str:
    match = re.search(r"read_json\('([^']*)'", table_sql)
    assert match is not None
    return match.group(1)


def _personlista_file(path: Path) -> None:
    """A miniature personlista with the real nesting: uppdrag.uppgift is {} or a string."""
    def person(iid: str, first: str, last: str, party: str, valkrets: str, born: str, sex: str) -> dict:
        return {
            "hangar_guid": "f25cae3f-3815-4685-a947-bf7b50215da7",
            "sourceid": "645d7ec6-f5b4-4aa7-894c-bb86da008bae",
            "intressent_id": iid, "hangar_id": "5146591", "fodd_ar": born, "kon": sex,
            "efternamn": last, "tilltalsnamn": first, "sorteringsnamn": f"{last},{first}", "iort": "",
            "parti": party, "valkrets": valkrets, "status": "Tjänstgörande riksdagsledamot",
            "person_url_xml": "https://data.riksdagen.se/person/645d7ec6-f5b4-4aa7-894c-bb86da008bae",
            "bild_url_80": "https://data.riksdagen.se/filarkiv/bilder/ledamot/x_80.jpg",
            "bild_url_192": "https://data.riksdagen.se/filarkiv/bilder/ledamot/x_192.jpg",
            "bild_url_max": "https://data.riksdagen.se/filarkiv/bilder/ledamot/x_max.jpg",
            "personuppdrag": {"uppdrag": [
                {"organ_kod": "kam", "roll_kod": "Riksdagsledamot", "ordningsnummer": "242", "status": "Tjänstgörande",
                 "typ": "kammaruppdrag", "from": "2026-09-28 11:00:00", "tom": "2030-09-23 10:59:00", "uppgift": [{}],
                 "intressent_id": iid, "hangar_id": "5146591", "sortering": "10", "organ_sortering": "10",
                 "uppdrag_rollsortering": "60", "uppdrag_statussortering": "10"},
                {"organ_kod": "kam", "roll_kod": "Statsrådsersättare", "ordningsnummer": "25", "status": "Ersättare",
                 "typ": "kammaruppdrag", "from": "2022-10-18 13:00:00", "tom": "2026-09-28 10:59:00",
                 "uppgift": ["Johan Forssell"], "intressent_id": iid, "hangar_id": "5146591", "sortering": "",
                 "organ_sortering": "10", "uppdrag_rollsortering": "60", "uppdrag_statussortering": "20"},
                {"organ_kod": "KrU", "roll_kod": "Suppleant", "ordningsnummer": "3", "status": "", "typ": "uppdrag",
                 "from": "2022-10-27 15:31:00", "tom": "", "uppgift": ["Kulturutskottet"], "intressent_id": iid,
                 "hangar_id": "5146591", "sortering": "", "organ_sortering": "", "uppdrag_rollsortering": "",
                 "uppdrag_statussortering": ""},
            ]},
            "personuppgift": {"uppgift": [
                {"kod": "HarBild", "uppgift": ["true"], "typ": "bilder", "intressent_id": iid, "hangar_id": "5146591"},
                {"kod": "Officiell e-postadress", "uppgift": ["carl.nordblom[på]riksdagen.se"], "typ": "eadress",
                 "intressent_id": iid, "hangar_id": "5146591"},
                {"kod": "Utbildning", "uppgift": ["Gymnasieskola, Norra Real, Stockholm, slutår 13."], "typ": "biografi",
                 "intressent_id": "", "hangar_id": "5146591"},
                {"kod": "KandiderarINastaVal", "uppgift": ["true"], "typ": "val", "intressent_id": iid, "hangar_id": "5146591"},
            ]},
        }

    path.write_text(json.dumps({"personlista": {
        "@systemdatum": "2026-12-26 11:18:04", "@hits": "2",
        "person": [
            person("0723133822026", "Carl", "Nordblom", "M", "Stockholms kommun", "1994", "man"),
            person("0588277881928", "Mohamed", "Abdukani", "MP", "Södermanlands län", "1979", "man"),
        ],
    }}), encoding="utf-8")


def _voteringlista_file(path: Path, *, rows: int, antal: str | None = None) -> None:
    """A miniature voteringlista; rows=0 is the real shape of an unknown report (no votering key)."""
    def vote(iid: str, name: str, party: str, rost: str, seat: str) -> dict:
        return {
            "hangar_id": "5223895", "rm": "2024/25", "beteckning": "AU10", "punkt": "1", "punkttyp": "",
            "votering_id": "EDADC2B5-0C70-477E-B72E-F28BD5735975", "intressent_id": iid, "namn": name,
            "fornamn": name.split()[0], "efternamn": name.split()[-1], "valkrets": "Västra Götalands läns västra",
            "iort": "", "parti": party, "banknummer": seat, "kon": "man", "fodd": "1967", "rost": rost,
            "avser": "sakfrågan", "votering": "huvud",
            "votering_url_xml": "http://data.riksdagen.se/votering/EDADC2B5-0C70-477E-B72E-F28BD5735975",
            "dok_id": "HC01AU10", "systemdatum": "2025-05-14 16:33:21",
        }

    wrapper: dict = {"@gruppering": "", "@villkor": ": rm=2024/25 : bet=AU10 ", "@antal": antal or str(rows)}
    if rows:
        votes = [vote("0257612529618", "Kenneth G Forslund", "S", "Avstår", "1"),
                 vote("0103624617217", "Helén Pettersson", "S", "Ja", "204"),
                 vote("010643534813", "Eric Westroth", "SD", "Nej", "121")]
        wrapper["votering"] = votes[:rows]
    path.write_text(json.dumps({"voteringlista": wrapper}), encoding="utf-8")


def test_riksdagen_is_an_attributed_keyless_json_api_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "SE"}]
    assert source["license_url"].startswith("https://www.riksdagen.se/sv/dokument-och-lagar/riksdagens-oppna-data/")
    assert "Källa: Sveriges riksdag" in source["attribution"]
    assert "https://data.riksdagen.se/" in source["attribution"]
    assert "photos are excluded" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["members", "member_votes"]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_riksdagen_release_is_the_report_of_the_newest_votering() -> None:
    release = _source()["release"]

    assert release["latest"]["url"] == DOKUMENTLISTA_URL
    assert DOKUMENTLISTA_URL in release["latest"]["resolve_sql"]
    assert "d.rm || ':' || d.beteckning" in release["latest"]["resolve_sql"]
    assert release["pinned"] == {"duckdb_setting": PINNED_VARIABLE, "example": "2024/25:AU10"}
    assert not _tokens(release["latest"]["resolve_sql"]) & BLOCKED_TOKENS
    assert check_source_sql(SOURCE_ID, release["latest"]["resolve_sql"]) is True


def test_riksdagen_tables_hint_every_facade_column_and_the_join_key() -> None:
    tables = _tables()

    assert list(tables["members"]["columns_hint"]) == MEMBER_COLUMNS
    assert list(tables["member_votes"]["columns_hint"]) == VOTE_COLUMNS
    assert tables["members"]["key_columns"] == ["intressent_id", "parti", "valkrets"]
    assert tables["member_votes"]["key_columns"] == ["votering_id", "intressent_id", "rost"]
    assert tables["members"]["rows_basis"] == "full"
    assert tables["member_votes"]["rows_basis"] == "sample"
    for table in tables.values():
        assert isinstance(table["rows_estimate"], int) and table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        assert any("scb.elections" in warning for warning in table["warnings"])
    assert "join key to member_votes.intressent_id" in tables["members"]["columns_hint"]["intressent_id"]
    assert "joins members.intressent_id" in tables["member_votes"]["columns_hint"]["intressent_id"]
    assert "unnest(uppdrag)" in tables["members"]["columns_hint"]["uppdrag"]

    members_warnings = "\n".join(tables["members"]["warnings"])
    assert "6 MB" in members_warnings
    assert "photos (bild_url_*) are excluded" in members_warnings
    votes_warnings = "\n".join(tables["member_votes"]["warnings"])
    assert f"SET VARIABLE {PINNED_VARIABLE} = '2024/25:AU10'" in votes_warnings
    assert "10,000-row cap" in votes_warnings or "sz=10000" in votes_warnings
    assert any(PINNED_VARIABLE in item for item in tables["member_votes"]["ask_for"])


def test_riksdagen_validation_pairs_read_the_same_endpoints_as_the_facade() -> None:
    tables = _tables()

    members = tables["members"]["validations"][0]
    assert members["id"] == tables["members"]["ref"] == f"{NAMESPACE}.members"
    assert members["release"] == "latest"
    assert members["source_release_floats"] is True
    assert members["compare"] == "exact"
    assert members["order_by"] == ["sorteringsnamn", "intressent_id"]
    assert members["limit"] == 5
    assert f"read_json('{PERSONLISTA_URL}'" in members["direct_sql"]
    assert f"FROM {NAMESPACE}.members" in members["odd_sql"]
    assert "read_json" not in members["odd_sql"]

    votes = tables["member_votes"]["validations"][0]
    assert votes["id"] == tables["member_votes"]["ref"] == f"{NAMESPACE}.member_votes"
    assert votes["release"] == "latest"
    assert votes["source_release"] == "2024/25:AU10"
    assert votes["compare"] == "exact"
    assert votes["order_by"] == ["rost"]
    assert votes["limit"] == 10
    assert "voteringlista/?rm=2024%2F25&bet=AU10&punkt=1&sz=500&utformat=json" in votes["direct_sql"]
    assert f"SET VARIABLE {PINNED_VARIABLE} = '2024/25:AU10';" in votes["odd_sql"]
    assert f"FROM {NAMESPACE}.member_votes" in votes["odd_sql"]
    assert "WHERE punkt = 1" in votes["odd_sql"]
    assert "read_json" not in votes["odd_sql"]


def test_riksdagen_discovery_builds_the_report_url_from_the_release() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    assert not _tokens(discover_sql) & BLOCKED_TOKENS

    for release, expected in [
        ("2024/25:AU10", "rm=2024%2F25&bet=AU10&sz=10000&utformat=json"),
        ("2026/27:UFöU1", "rm=2026%2F27&bet=UF%C3%B6U1&sz=10000&utformat=json"),
        ("2026/27:1130-1", "rm=2026%2F27&bet=1130-1&sz=10000&utformat=json"),
    ]:
        tables = _discovery_rows(release)
        assert _votes_url(tables["member_votes"]) == VOTERINGLISTA_PREFIX + expected
        assert f"read_json('{PERSONLISTA_URL}'" in tables["members"]
        for table_sql in tables.values():
            assert not _tokens(table_sql) & BLOCKED_TOKENS
            assert check_source_sql(SOURCE_ID, table_sql) is True
    members_sql = _discovery_rows("2024/25:AU10")["members"]
    assert "bild_url" not in members_sql
    assert "g.typ IN ('biografi', 'titlar', 'val', 'parti')" in members_sql
    votes_sql = _discovery_rows("2024/25:AU10")["member_votes"]
    assert "\"@antal\" = '10000'" in votes_sql
    assert "hit the 10,000-row cap" in votes_sql


@pytest.mark.parametrize("release", ["2024/25", "latest", "2024/25:AU10;DROP", "2024/25:AU 10", "24/25:AU10"])
def test_riksdagen_discovery_refuses_a_release_that_is_not_rm_and_report(release: str) -> None:
    with pytest.raises(duckdb.Error, match="release must be riksmöte:beteckning"):
        _discovery_rows(release)


def test_riksdagen_members_sql_flattens_the_personlista_offline(tmp_path: Path) -> None:
    personlista = tmp_path / "personlista.json"
    _personlista_file(personlista)
    members_sql = _discovery_rows("2024/25:AU10")["members"]
    assert members_sql.count(PERSONLISTA_URL) == 1
    offline_sql = members_sql.replace(PERSONLISTA_URL, str(personlista))

    con = duckdb.connect()
    columns = con.execute(f"DESCRIBE {offline_sql}").fetchall()
    assert [column[0] for column in columns] == MEMBER_COLUMNS
    types = dict((column[0], column[1]) for column in columns)
    assert types["fodd_ar"] == "INTEGER"
    assert types["sourceid"] == "UUID"
    assert types["systemdatum"] == "TIMESTAMP"
    assert types["uppdrag"] == (
        "STRUCT(organ_kod VARCHAR, roll_kod VARCHAR, status VARCHAR, typ VARCHAR, ordningsnummer INTEGER, "
        "fran TIMESTAMP, tom TIMESTAMP, uppgift VARCHAR)[]"
    )
    assert types["uppgifter"] == "STRUCT(kod VARCHAR, typ VARCHAR, uppgift VARCHAR)[]"

    rows = con.execute(
        f"SELECT intressent_id, tilltalsnamn, efternamn, parti, valkrets, fodd_ar FROM ({offline_sql}) "
        "ORDER BY sorteringsnamn, intressent_id"
    ).fetchall()
    assert rows == [
        ("0588277881928", "Mohamed", "Abdukani", "MP", "Södermanlands län", 1979),
        ("0723133822026", "Carl", "Nordblom", "M", "Stockholms kommun", 1994),
    ]
    # {} uppgift becomes NULL-ish text '{}' upstream; a string is unwrapped; the empty status is NULL.
    assignments = con.execute(
        f"SELECT u.organ_kod, u.roll_kod, u.status, u.uppgift, u.tom FROM ({offline_sql}), unnest(uppdrag) AS t(u) "
        "WHERE efternamn = 'Nordblom' ORDER BY u.fran"
    ).fetchall()
    assert [row[:4] for row in assignments] == [
        ("kam", "Statsrådsersättare", "Ersättare", "Johan Forssell"),
        ("KrU", "Suppleant", None, "Kulturutskottet"),
        ("kam", "Riksdagsledamot", "Tjänstgörande", "{}"),
    ]
    assert assignments[1][4] is None  # open-ended tom '' -> NULL
    # Contact items (eadress) and the photo flag (bilder) stay out; biography and candidacy stay in.
    items = con.execute(
        f"SELECT g.typ, g.kod, g.uppgift FROM ({offline_sql}), unnest(uppgifter) AS t(g) "
        "WHERE efternamn = 'Nordblom' ORDER BY g.typ"
    ).fetchall()
    assert items == [
        ("biografi", "Utbildning", "Gymnasieskola, Norra Real, Stockholm, slutår 13."),
        ("val", "KandiderarINastaVal", "true"),
    ]


def test_riksdagen_votes_sql_reads_the_voteringlista_offline(tmp_path: Path) -> None:
    votes_sql = _discovery_rows("2024/25:AU10")["member_votes"]
    url = _votes_url(votes_sql)
    con = duckdb.connect()

    full = tmp_path / "au10.json"
    _voteringlista_file(full, rows=3)
    offline_sql = votes_sql.replace(url, str(full))
    columns = con.execute(f"DESCRIBE {offline_sql}").fetchall()
    assert [column[0] for column in columns] == VOTE_COLUMNS
    types = dict((column[0], column[1]) for column in columns)
    assert types["votering_id"] == "UUID"
    assert types["punkt"] == "INTEGER"
    assert types["fodd"] == "INTEGER"
    assert types["banknummer"] == "INTEGER"
    assert types["systemdatum"] == "TIMESTAMP"
    tally = con.execute(f"SELECT rost, count(*) FROM ({offline_sql}) WHERE punkt = 1 GROUP BY rost ORDER BY rost").fetchall()
    assert tally == [("Avstår", 1), ("Ja", 1), ("Nej", 1)]
    assert con.execute(f"SELECT punkttyp, banknummer FROM ({offline_sql}) ORDER BY banknummer LIMIT 1").fetchall() == [(None, 1)]

    # An unknown report answers a wrapper without the votering key: zero rows, not an error.
    empty = tmp_path / "au1.json"
    _voteringlista_file(empty, rows=0)
    assert con.execute(f"SELECT count(*) FROM ({votes_sql.replace(url, str(empty))})").fetchall() == [(0,)]

    # An answer that hits the sz cap is refused instead of silently truncated.
    capped = tmp_path / "capped.json"
    _voteringlista_file(capped, rows=3, antal="10000")
    with pytest.raises(duckdb.Error, match="10,000-row cap"):
        con.execute(f"SELECT count(*) FROM ({votes_sql.replace(url, str(capped))})").fetchall()
