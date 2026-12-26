from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "folketinget.oda.votes"
NAMESPACE = "odd.folketinget.latest"
API_BASE = "https://oda.ft.dk/api"
VOTES_QUERY = (
    "Afstemning?%24filter=M%C3%B8de/periodeid%20eq%20160&%24expand=M%C3%B8de,Afstemningstype,Sagstrin/Sag"
    "&%24select=id,nummer,typeid,vedtaget,konklusion,kommentar,m%C3%B8deid,sagstrinid,opdateringsdato,"
    "M%C3%B8de/dato,M%C3%B8de/nummer,M%C3%B8de/periodeid,Afstemningstype/type,"
    "Sagstrin/titel,Sagstrin/Sag/nummer,Sagstrin/Sag/titel&%24orderby=id&%24format=json&%24top=100&%24skip="
)
MEMBER_VOTES_QUERY = (
    "Stemme?%24filter=afstemningid%20eq%209471&%24expand=Akt%C3%B8r,Stemmetype"
    "&%24select=id,typeid,afstemningid,akt%C3%B8rid,opdateringsdato,"
    "Akt%C3%B8r/navn,Akt%C3%B8r/fornavn,Akt%C3%B8r/efternavn,Stemmetype/type"
    "&%24orderby=id&%24format=json&%24top=100&%24skip="
)
MEMBERS_QUERY = (
    "Akt%C3%B8r?%24filter=typeid%20eq%205%20and%20substringof(%27%3Cstatus%3E1%3C/status%3E%27,biografi)"
    "&%24select=id,navn,fornavn,efternavn,biografi,startdato,slutdato,opdateringsdato"
    "&%24orderby=id&%24format=json&%24top=100&%24skip="
)
PAGE_URLS = {
    "votes": tuple(f"{API_BASE}/{VOTES_QUERY}{skip}" for skip in range(0, 600, 100)),
    "member_votes": tuple(f"{API_BASE}/{MEMBER_VOTES_QUERY}{skip}" for skip in (0, 100)),
    "members": tuple(f"{API_BASE}/{MEMBERS_QUERY}{skip}" for skip in range(0, 400, 100)),
}
TABLE_REFS = {table_id: f"{NAMESPACE}.{table_id}" for table_id in PAGE_URLS}
FACADE_COLUMNS = {
    "votes": [
        "id", "vote_number", "meeting_id", "meeting_date", "meeting_number", "period_id", "vote_type_id",
        "vote_type", "adopted", "conclusion", "note", "case_step_id", "case_step", "case_number", "case_title",
        "updated_at",
    ],
    "member_votes": [
        "id", "vote_id", "actor_id", "actor_name", "first_name", "last_name", "vote_type_id", "vote_type",
        "vote_cast", "updated_at",
    ],
    "members": [
        "id", "name", "first_name", "last_name", "party", "party_name", "title", "sex", "born", "profession",
        "education_level", "start_date", "end_date", "updated_at",
    ],
}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# One ODA page per facade shaped like the live JSON answer (odata.metadata plus `value`).
# Danish keys (mødeid, aktørid, Aktør, Møde), $expand sub-objects, an optional key that is
# missing (kommentar) and an unknown extra key (odata.nextLink) prove the explicit column
# schema keeps the facade shape stable.
SAMPLE_PAGES = {
    "votes": {
        "odata.metadata": "https://oda.ft.dk/api/$metadata#Afstemning",
        "odata.nextLink": "https://oda.ft.dk/api/Afstemning?$skip=100",
        "value": [
            {
                "Møde": {"dato": "2023-12-14T10:00:00", "nummer": "36", "periodeid": 160},
                "Afstemningstype": {"type": "Endelig vedtagelse"},
                "Sagstrin": {"titel": "3. behandling, 2. del,", "Sag": {"nummer": "L 1", "titel": "Forslag til finanslov for finansåret 2024."}},
                "id": 9471, "nummer": 121, "typeid": 1, "vedtaget": True,
                "konklusion": "Forslaget blev vedtaget. For stemte 106 (S, V), imod stemte 6 (EL), hverken for eller imod stemte 0.",
                "mødeid": 13721, "sagstrinid": 200, "opdateringsdato": "2023-12-14T10:30:12.123",
            }
        ],
    },
    "member_votes": {
        "odata.metadata": "https://oda.ft.dk/api/$metadata#Stemme",
        "value": [
            {
                "Aktør": {"navn": "Pelle Dragsted", "fornavn": "Pelle", "efternavn": "Dragsted"},
                "Stemmetype": {"type": "Imod"},
                "id": 2150975, "typeid": 2, "afstemningid": 9471, "aktørid": 15777,
                "opdateringsdato": "2023-12-14T19:43:11.773",
            },
            {
                "Aktør": {"navn": "Ida Auken", "fornavn": "Ida", "efternavn": "Auken"},
                "Stemmetype": {"type": "Fravær"},
                "id": 2150936, "typeid": 3, "afstemningid": 9471, "aktørid": 152,
                "opdateringsdato": "2023-12-14T19:43:11.773",
            },
        ],
    },
    "members": {
        "odata.metadata": "https://oda.ft.dk/api/$metadata#Aktør",
        "value": [
            {
                "id": 12, "navn": "Nicolai Wammen", "fornavn": "Nicolai", "efternavn": "Wammen",
                "biografi": (
                    "<member><url>/medlemmer/mf/n/nicolai-wammen</url><status>1</status><sex>Mand</sex>"
                    "<educationStatistic>LVU</educationStatistic><profession>Justitsminister</profession>"
                    "<party>Socialdemokratiet</party><partyShortname>S</partyShortname><born>07-02-1971</born>"
                    "<personalInformation><function><formattedTitle>Medlem af Folketinget;Minister</formattedTitle>"
                    "</function></personalInformation></member>"
                ),
                "startdato": None, "slutdato": None, "opdateringsdato": "2026-12-25T19:13:15.1966667",
            },
            {
                "id": 21619, "navn": "Søren Lund Hansen", "fornavn": "Søren", "efternavn": "Lund Hansen",
                "biografi": "<member><status>1</status><partyShortname>V</partyShortname></member>",
                "startdato": "2026-11-10T00:00:00", "slutdato": None, "opdateringsdato": "2026-11-10T08:00:00",
            },
        ],
    },
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple[str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def test_folketinget_is_a_keyless_attribution_only_odata_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "DK"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("Folketinget (the Danish Parliament)")
    assert "oda.ft.dk" in source["authority"]
    assert source["license_url"] == "https://www.ft.dk/da/dokumenter/aabne_data"
    assert source["attribution"].startswith("Kilde: Folketinget, Folketingets åbne data (https://oda.ft.dk/).")
    for phrase in ("modify and combine", "commercially or not", "do not imply Folketinget endorsement", "logo"):
        assert phrase in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-api-sample"
    assert source["release"]["latest"]["url"] == "https://oda.ft.dk/api/"
    assert source["release"]["latest"]["source_release"] == "2023-24"
    assert "resolve_sql" not in source["release"]["latest"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(PAGE_URLS)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_folketinget_tables_carry_one_exact_validation_against_their_own_pages() -> None:
    tables = _tables()
    discover_sql = _source()["discovery"]["discover_sql"]

    for table_id, table_ref in TABLE_REFS.items():
        table = tables[table_id]
        assert table["ref"] == table_ref
        assert table["rows_estimate"] > 0
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        assert table["rows_basis"] == ("full" if table_id == "members" else "sample")
        [validation] = table["validations"]
        assert validation["id"] == table_ref
        assert validation["release"] == "latest"
        assert validation["compare"] == "exact"
        assert validation["order_by"] == ["id"]
        assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;\n")
        assert "SELECT unnest(value) AS v" in validation["direct_sql"]
        assert "columns = {value: 'STRUCT(" in validation["direct_sql"]
        for url in PAGE_URLS[table_id]:
            assert f"'{url}'" in validation["direct_sql"]
            assert f"''{url}''" in discover_sql
        assert "ORDER BY v.id" in validation["direct_sql"]
        assert validation["odd_sql"].startswith("LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n")
        assert f"FROM {table_ref}\n" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert "force_download" not in validation["odd_sql"]
        assert "ORDER BY id" in validation["odd_sql"]
        assert f"LIMIT {validation['limit']};" in validation["odd_sql"]

    # The 2023-24 samples pin a release string; the members list moves with every
    # substitution, so its validation floats.
    assert tables["votes"]["validations"][0]["source_release"] == "2023-24"
    assert tables["member_votes"]["validations"][0]["source_release"] == "2023-24"
    assert tables["members"]["validations"][0]["source_release_floats"] is True
    assert tables["votes"]["validations"][0]["limit"] == 12
    assert tables["member_votes"]["validations"][0]["limit"] == 10
    assert tables["members"]["validations"][0]["limit"] == 5
    assert "WHERE case_number = 'L 1'" in tables["votes"]["validations"][0]["odd_sql"]
    assert "WHERE vote_type_id = 2" in tables["member_votes"]["validations"][0]["odd_sql"]
    assert "WHERE party = 'S'" in tables["members"]["validations"][0]["odd_sql"]

    # Only the bounded slices are referenced: one session, one division, the active-member filter.
    assert discover_sql.count("%24skip=") == 12
    assert discover_sql.count("periodeid%20eq%20160") == 6
    assert discover_sql.count("afstemningid%20eq%209471") == 2
    assert discover_sql.count("%3Cstatus%3E1%3C/status%3E") == 4
    assert "%24skip=600" not in discover_sql
    assert "%24skip=200" in discover_sql
    assert "$top" not in discover_sql.replace("%24top", "")


def test_folketinget_discovery_sql_is_single_statement_and_passes_the_source_sql_policy() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # Native ValidateSourceControlledSql rejects any literal ';' (even inside
    # string literals), so the whole discover_sql must be one statement and the
    # nested facade SQL may carry none.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")

    rows = _discovery_rows()
    assert list(rows) == list(PAGE_URLS)
    for table_id, (reader, path) in rows.items():
        assert reader == "sql"
        assert ";" not in path
        assert path.lstrip().upper().startswith("SELECT ")
        assert "SELECT unnest(value) AS v" in path
        assert "read_json(" in path
        assert "read_json_auto" not in path
        for url in PAGE_URLS[table_id]:
            assert f"'{url}'" in path
        nested_tokens = set(re.findall(r"[A-Za-z0-9_]+", path.lower()))
        assert not nested_tokens & BLOCKED_TOKENS
        # Same walker the extension runs: only listed readers, literal https URLs, no catalog tables.
        assert check_source_sql(SOURCE_ID, path) is True


def _rewrite_to_fixture(path: str, table_id: str, fixture: Path) -> str:
    # Point every page URL of the list at the one fixture file; DuckDB reads the list
    # as one file per entry, so the row counts below are multiples of the sample size.
    for url in PAGE_URLS[table_id]:
        path = path.replace(f"'{url}'", f"'{fixture.as_posix()}'")
    return path


def test_folketinget_facades_flatten_danish_odata_pages_with_a_fixed_schema(tmp_path: Path) -> None:
    tables = _tables()
    rows = _discovery_rows()

    for table_id, (_, path) in rows.items():
        fixture = tmp_path / f"{table_id}.json"
        fixture.write_text(json.dumps(SAMPLE_PAGES[table_id], ensure_ascii=False), encoding="utf-8")
        relation = duckdb.connect().execute(_rewrite_to_fixture(path, table_id, fixture))
        columns = [column[0] for column in relation.description]
        types = {column[0]: column[1] for column in relation.description}
        records = [dict(zip(columns, row)) for row in relation.fetchall()]

        assert columns == FACADE_COLUMNS[table_id], table_id
        assert all(column == column.lower() for column in columns)
        assert not any("ø" in column for column in columns)
        # Every columns_hint key is a real facade column (the canary checks them).
        assert set(tables[table_id]["columns_hint"]) <= set(columns), table_id
        assert len(records) == len(PAGE_URLS[table_id]) * len(SAMPLE_PAGES[table_id]["value"])
        assert types["id"] == "BIGINT"
        assert types["updated_at"] == "TIMESTAMP"

        first = records[0]
        if table_id == "votes":
            assert types["meeting_date"] == "TIMESTAMP" and types["adopted"] == "BOOLEAN"
            assert (first["id"], first["vote_number"], first["meeting_id"], first["period_id"]) == (9471, 121, 13721, 160)
            assert str(first["meeting_date"]) == "2023-12-14 10:00:00"
            assert (first["vote_type_id"], first["vote_type"], first["adopted"]) == (1, "Endelig vedtagelse", True)
            assert (first["case_number"], first["case_step"]) == ("L 1", "3. behandling, 2. del,")
            assert first["case_title"].startswith("Forslag til finanslov")
            assert first["note"] is None  # kommentar missing from the page -> NULL, column kept
            assert first["conclusion"].startswith("Forslaget blev vedtaget.")
        elif table_id == "member_votes":
            by_id = {record["id"]: record for record in records}
            assert (by_id[2150975]["actor_id"], by_id[2150975]["actor_name"]) == (15777, "Pelle Dragsted")
            assert (by_id[2150975]["vote_type_id"], by_id[2150975]["vote_type"], by_id[2150975]["vote_cast"]) == (2, "Imod", "against")
            assert (by_id[2150936]["vote_cast"], by_id[2150936]["vote_type"]) == ("absent", "Fravær")
            assert by_id[2150936]["vote_id"] == 9471
            assert (by_id[2150936]["first_name"], by_id[2150936]["last_name"]) == ("Ida", "Auken")
        else:
            by_id = {record["id"]: record for record in records}
            wammen = by_id[12]
            assert types["born"] == "DATE" and types["start_date"] == "TIMESTAMP"
            assert (wammen["name"], wammen["party"], wammen["party_name"]) == ("Nicolai Wammen", "S", "Socialdemokratiet")
            assert (wammen["sex"], str(wammen["born"]), wammen["profession"]) == ("Mand", "1971-02-07", "Justitsminister")
            assert (wammen["education_level"], wammen["title"]) == ("LVU", "Medlem af Folketinget;Minister")
            assert wammen["start_date"] is None and wammen["end_date"] is None
            # A biography without the optional XML elements yields NULLs, not errors or ''.
            sparse = by_id[21619]
            assert sparse["party"] == "V"
            for column in ("party_name", "title", "sex", "born", "profession", "education_level"):
                assert sparse[column] is None, column
            assert str(sparse["start_date"]) == "2026-11-10 00:00:00"


def test_folketinget_warnings_and_hints_cover_the_api_pitfalls() -> None:
    tables = _tables()

    for table in tables.values():
        warnings = "\n".join(table["warnings"])
        assert "HEAD with HTTP 405" in warnings
        assert "GET with 200" in warnings
        assert "SET force_download" not in warnings
        assert "%24" in warnings
        assert "Smoke sample (2026-12-26)" in warnings
        assert len(table["ask_for"]) >= 4
        for item in table["warnings"] + table["ask_for"]:
            assert isinstance(item, str) and item.strip(), item
        for warning in table["warnings"]:
            assert len(warning) > 60, warning
        assert all(isinstance(hint, str) and hint for hint in table["columns_hint"].values())

    votes = "\n".join(tables["votes"]["warnings"]).casefold()
    assert "fixed bounded sample" in votes
    assert "session 160" in votes
    assert "$top=100" in votes
    assert "member_votes" in votes
    assert "dst.statbank.folketing" in votes
    assert "1 Endelig vedtagelse" in tables["votes"]["columns_hint"]["vote_type_id"]
    assert "L = bill" in tables["votes"]["columns_hint"]["case_number"]

    member_votes = "\n".join(tables["member_votes"]["warnings"]).casefold()
    assert "division 9471" in member_votes
    assert "1.86 million" in member_votes
    assert "never be read unfiltered" in member_votes
    assert "absentees" in member_votes
    assert "106 for, 6 against" in member_votes
    assert "1 For, 2 Imod" in tables["member_votes"]["columns_hint"]["vote_type_id"]

    members = "\n".join(tables["members"]["warnings"]).casefold()
    assert "status 1" in members
    assert "regex-extracted" in members
    assert "biografi" in members
    assert "medlem af folketinget%" in members
    assert "Grundskole" in tables["members"]["columns_hint"]["education_level"]
    assert "UFG" in tables["members"]["columns_hint"]["party"]


def test_folketinget_does_not_collide_with_the_statbank_election_source() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = {
        source["discovery"]["namespace"]
        for source in registry["sources"]
        if isinstance(source.get("discovery"), dict) and source["discovery"].get("namespace")
    }
    assert NAMESPACE in namespaces
    assert sum(1 for namespace in namespaces if namespace.startswith("odd.folketinget.")) == 1
    refs = {table["ref"] for source in registry["sources"] for table in source["tables"] if table.get("ref")}
    assert set(TABLE_REFS.values()) <= refs
