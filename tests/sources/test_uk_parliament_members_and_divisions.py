from __future__ import annotations

import json
from datetime import datetime
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import classify_source, load_plan, source_categories

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "uk_parliament.members-and-divisions"
NAMESPACE = "odd.uk_parliament_members.latest"
MEMBERS_URL = "https://members-api.parliament.uk/api/Members/Search?IsCurrentMember=true&take=20&skip="
DIVISIONS_URL = (
    "https://commonsvotes-api.parliament.uk/data/divisions.json/search"
    "?queryParameters.startDate=2024-07-04&queryParameters.endDate=2026-12-31&queryParameters.take=25&queryParameters.skip="
)
PAGE_RANGES = {
    "members": ("range(0, 1600, 20)", MEMBERS_URL),
    "commons_divisions": ("range(0, 750, 25)", DIVISIONS_URL),
}
TABLE_REFS = {table_id: f"{NAMESPACE}.{table_id}" for table_id in PAGE_RANGES}
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
MEMBER_COLUMNS = [
    "id", "name_list_as", "name_display_as", "name_full_title", "name_address_as", "gender",
    "party_id", "party_name", "party_abbreviation", "party_is_independent",
    "house", "membership_from", "membership_from_id", "membership_start_date",
    "membership_status", "membership_status_is_active", "membership_status_start_date",
]
DIVISION_COLUMNS = [
    "division_id", "division_date", "number", "title", "aye_count", "no_count", "is_deferred", "publication_updated",
]
PAGE_LIST = re.compile(r"list_transform\(range\([^)]*\), lambda s: '[^']*' \|\| s\)")

# One Members/Search page shaped like the live answer: items[].value plus paging
# metadata. The first member omits nameAddressAs and the second carries an
# unknown extra key, so the test proves the explicit schema keeps the shape.
SAMPLE_MEMBERS_PAGE = {
    "items": [
        {
            "value": {
                "id": 172, "nameListAs": "Abbott, Ms Diane", "nameDisplayAs": "Ms Diane Abbott",
                "nameFullTitle": "Rt Hon Diane Abbott MP",
                "latestParty": {"id": 15, "name": "Labour", "abbreviation": "Lab", "backgroundColour": "d50000",
                                "isIndependentParty": False},
                "gender": "F",
                "latestHouseMembership": {
                    "membershipFrom": "Hackney North and Stoke Newington", "membershipFromId": 4074, "house": 1,
                    "membershipStartDate": "1987-06-11T00:00:00", "membershipEndDate": None,
                    "membershipStatus": {"statusIsActive": True, "statusDescription": "Current Member",
                                         "statusId": 0, "statusStartDate": "2024-07-04T00:00:00"},
                },
                "thumbnailUrl": "https://members-api.parliament.uk/api/Members/172/Thumbnail",
            },
            "links": [{"rel": "self", "href": "/Members/172", "method": "GET"}],
        },
        {
            "value": {
                "id": 8, "nameListAs": "May of Maidenhead, Baroness", "nameDisplayAs": "Baroness May of Maidenhead",
                "nameFullTitle": "The Rt Hon. the Baroness May of Maidenhead", "nameAddressAs": None,
                "latestParty": {"id": 4, "name": "Conservative", "abbreviation": "Con", "isIndependentParty": False},
                "gender": "F",
                "latestHouseMembership": {
                    "membershipFrom": "Life peer", "membershipFromId": 6, "house": 2,
                    "membershipStartDate": "2024-08-19T00:00:00",
                    "membershipStatus": {"statusIsActive": True, "statusDescription": "Current Member",
                                         "statusStartDate": "2024-08-19T00:00:00"},
                },
                "someFutureKey": "ignored",
            },
            "links": [],
        },
    ],
    "totalResults": 1459,
    "resultContext": "",
    "skip": 0,
    "take": 20,
    "links": [],
    "resultType": "member",
}

# One divisions.json/search page: a flat array; the second division carries the
# empty EVEL fields and null double-majority counts the API sends.
SAMPLE_DIVISIONS_PAGE = [
    {
        "DivisionId": 1827, "Date": "2024-07-22T21:59:00", "PublicationUpdated": "2024-07-22T22:30:11",
        "Number": 1, "IsDeferred": False, "EVELType": "", "EVELCountry": "",
        "Title": "King's Speech (Motion for an Address): Amendment (h)", "AyeCount": 111, "NoCount": 390,
        "DoubleMajorityAyeCount": None, "DoubleMajorityNoCount": None,
        "AyeTellers": None, "NoTellers": None, "Ayes": None, "Noes": None, "NoVoteRecorded": None,
    },
    {
        "DivisionId": 1838, "Date": "2024-09-05T15:04:00", "PublicationUpdated": "2024-09-05T16:00:00",
        "Number": 12, "IsDeferred": False, "EVELType": "", "EVELCountry": "",
        "Title": "Great British Energy Bill: Reasoned Amendment to Second Reading", "AyeCount": 94, "NoCount": 347,
        "DoubleMajorityAyeCount": None, "DoubleMajorityNoCount": None, "FutureKey": 1,
    },
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple[str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def _local_sql(path: str, sample: Path) -> str:
    local_sql, replaced = PAGE_LIST.subn(f"'{sample.as_posix()}'", path)
    assert replaced == 1
    return local_sql


def test_members_and_divisions_is_a_keyless_open_parliament_licence_json_api() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "GB"}]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["authority"].startswith("UK Parliament, Parliamentary Digital Service")
    assert "members-api.parliament.uk" in source["authority"]
    assert "commonsvotes-api.parliament.uk" in source["authority"]
    assert source["license_url"] == "https://www.parliament.uk/site-information/copyright-parliament/open-parliament-licence/"
    assert "Open Parliament Licence v3.0" in source["attribution"]
    assert "developer.parliament.uk" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-api-pages"
    assert source["release"]["latest"]["url"] == f"{MEMBERS_URL}0"
    assert "resolve_sql" not in source["release"]["latest"]
    assert "auth" not in source
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == list(PAGE_RANGES)
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source

    plan = load_plan(Path("docs/source-coverage.yml"))
    assert classify_source(SOURCE_ID, source_categories(SOURCE_ID), plan.classify) == ("elections", "developed-national")


def test_members_and_divisions_tables_each_carry_one_exact_validation() -> None:
    tables = _tables()

    members = tables["members"]
    assert members["ref"] == TABLE_REFS["members"]
    assert members["rows_estimate"] > 1000
    assert members["rows_basis"] == "full"
    [validation] = members["validations"]
    assert validation["id"] == TABLE_REFS["members"]
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["id"]
    assert validation["limit"] == 5
    assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;\n")
    assert "Members/Search?Location=Hackney&IsCurrentMember=true" in validation["direct_sql"]
    assert "unnest(items)" in validation["direct_sql"]
    assert "columns = {items: 'STRUCT(value STRUCT(" in validation["direct_sql"]
    assert "membership_from LIKE 'Hackney%'" in validation["odd_sql"]

    divisions = tables["commons_divisions"]
    assert divisions["ref"] == TABLE_REFS["commons_divisions"]
    assert divisions["rows_estimate"] > 500
    assert divisions["rows_basis"] == "sample"
    [validation] = divisions["validations"]
    assert validation["id"] == TABLE_REFS["commons_divisions"]
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2024-07-04..2026-12-31"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["division_id"]
    assert validation["limit"] == 5
    assert validation["direct_sql"].startswith("INSTALL httpfs; LOAD httpfs;\n")
    assert "queryParameters.startDate=2024-07-04&queryParameters.endDate=2024-07-31" in validation["direct_sql"]
    assert "division_date >= DATE '2024-07-04' AND division_date < DATE '2024-08-01'" in validation["odd_sql"]

    for table_id, table_ref in TABLE_REFS.items():
        table = tables[table_id]
        assert ROW_DATE.fullmatch(table["rows_as_of"])
        [validation] = table["validations"]
        assert "read_json(" in validation["direct_sql"]
        assert "read_json_auto" not in validation["direct_sql"]
        assert validation["odd_sql"].startswith(
            "LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\n"
        )
        assert f"FROM {table_ref}" in validation["odd_sql"]
        assert "read_json" not in validation["odd_sql"]
        assert "httpfs" not in validation["odd_sql"]
        assert "LIMIT 5;" in validation["odd_sql"]


def test_members_and_divisions_discovery_sql_is_single_statement_and_blocklist_safe() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_TOKENS
    # Native ValidateSourceControlledSql rejects any literal ';' (even inside
    # string literals), so the whole discover_sql must be one statement and the
    # nested facade SQL may carry none.
    assert discover_sql.count(";") == 1
    assert discover_sql.rstrip().endswith(";")

    rows = _discovery_rows()
    assert list(rows) == list(PAGE_RANGES)
    for table_id, (reader, path) in rows.items():
        page_range, url = PAGE_RANGES[table_id]
        assert reader == "sql"
        assert ";" not in path
        assert path.lstrip().upper().startswith("SELECT ")
        assert "read_json(" in path
        assert "read_json_auto" not in path
        assert f"list_transform({page_range}, lambda s: '{url}' || s)" in path
        assert path.count("https://") == 1
        nested_tokens = set(re.findall(r"[A-Za-z0-9_]+", path.lower()))
        assert not nested_tokens & BLOCKED_TOKENS
    # The Members page nests members under items[].value; divisions are a flat array.
    assert "unnest(items)" in rows["members"][1]
    assert "unnest" not in rows["commons_divisions"][1]
    # Headroom pages past the end answer an empty array, so each facade lists a
    # few more pages than the live count needs (1,459 members, 689 divisions).
    assert "range(0, 1600, 20)" in rows["members"][1]
    assert "range(0, 750, 25)" in rows["commons_divisions"][1]


def _facade_columns(path: str) -> list[str]:
    select = path.split(" FROM ", 1)[0]
    return re.findall(r" AS ([a-z_]+)", select)


def test_members_and_divisions_columns_hint_keys_are_real_facade_columns() -> None:
    tables = _tables()
    rows = _discovery_rows()

    assert _facade_columns(rows["members"][1]) == MEMBER_COLUMNS
    assert _facade_columns(rows["commons_divisions"][1]) == DIVISION_COLUMNS
    for table_id, (_, path) in rows.items():
        columns = _facade_columns(path)
        assert len(columns) == len(set(columns)), table_id
        hint_keys = set(tables[table_id]["columns_hint"])
        assert hint_keys <= set(columns), (table_id, hint_keys - set(columns))
        for key in tables[table_id].get("key_columns", []):
            assert key in columns
    # The EVEL and double-majority fields are deliberately left out.
    for dropped in ("evel", "double_majority", "thumbnail", "links"):
        assert dropped not in rows["commons_divisions"][1].lower().split(" from ", 1)[0]
        assert dropped not in rows["members"][1].lower().split(" from ", 1)[0]


def test_members_facade_sql_flattens_a_local_page_into_17_typed_columns(tmp_path: Path) -> None:
    sample = tmp_path / "members_page.json"
    sample.write_text(json.dumps(SAMPLE_MEMBERS_PAGE), encoding="utf-8")
    _, path = _discovery_rows()["members"]
    local_sql = _local_sql(path, sample)

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {local_sql}").fetchall()
    assert [row[0] for row in described] == MEMBER_COLUMNS
    types = {row[0]: row[1] for row in described}
    assert types["id"] == "BIGINT"
    assert types["house"] == "BIGINT"
    assert types["party_is_independent"] == "BOOLEAN"
    assert types["membership_start_date"] == "TIMESTAMP"
    assert types["membership_status_is_active"] == "BOOLEAN"
    assert types["membership_status_start_date"] == "TIMESTAMP"
    assert types["membership_from"] == "VARCHAR"

    rows = con.execute(
        f"SELECT id, name_display_as, party_abbreviation, house, membership_from, membership_start_date, "
        f"name_address_as, party_id, membership_status_is_active "
        f"FROM ({local_sql}) ORDER BY id"
    ).fetchall()
    assert rows == [
        (8, "Baroness May of Maidenhead", "Con", 2, "Life peer", datetime(2024, 8, 19), None, 4, True),
        (172, "Ms Diane Abbott", "Lab", 1, "Hackney North and Stoke Newington", datetime(1987, 6, 11), None, 15, True),
    ]
    # The validation pair's facade filter finds the Hackney MP and not the peer.
    [(hackney_id,)] = con.execute(
        f"SELECT id FROM ({local_sql}) WHERE house = 1 AND membership_from LIKE 'Hackney%' ORDER BY id LIMIT 5"
    ).fetchall()
    assert hackney_id == 172


def test_divisions_facade_sql_keeps_8_typed_columns_on_a_local_page(tmp_path: Path) -> None:
    sample = tmp_path / "divisions_page.json"
    sample.write_text(json.dumps(SAMPLE_DIVISIONS_PAGE), encoding="utf-8")
    _, path = _discovery_rows()["commons_divisions"]
    local_sql = _local_sql(path, sample)

    con = duckdb.connect()
    described = con.execute(f"DESCRIBE {local_sql}").fetchall()
    assert [row[0] for row in described] == DIVISION_COLUMNS
    types = {row[0]: row[1] for row in described}
    assert types["division_id"] == "BIGINT"
    assert types["division_date"] == "TIMESTAMP"
    assert types["aye_count"] == "BIGINT"
    assert types["is_deferred"] == "BOOLEAN"
    assert types["publication_updated"] == "TIMESTAMP"

    rows = con.execute(
        f"SELECT division_id, division_date, number, title, aye_count, no_count FROM ({local_sql}) "
        f"WHERE division_date >= DATE '2024-07-04' AND division_date < DATE '2024-08-01' ORDER BY division_id LIMIT 5"
    ).fetchall()
    assert rows == [
        (1827, datetime(2024, 7, 22, 21, 59), 1,
         "King's Speech (Motion for an Address): Amendment (h)", 111, 390),
    ]


def test_members_and_divisions_hints_warn_about_paging_rate_limits_and_scope() -> None:
    tables = _tables()

    for table_id, table in tables.items():
        warnings = "\n".join(table["warnings"]).casefold()
        assert "http 429" in warnings, table_id
        assert "retry-after" in warnings, table_id
        assert "same session" in warnings or "do not loop" in warnings, table_id
        assert "smoke sample" in warnings and "2026-12-26" in warnings, table_id
        assert "null column, not a bind error" in warnings, table_id
        ask_for = "\n".join(table["ask_for"]).casefold()
        assert "limit" in ask_for, table_id

    members = "\n".join(tables["members"]["warnings"]).casefold()
    assert "80 page urls" in members and "caps a search page at 20 rows" in members
    assert "both houses" in members and "house = 1" in members and "house = 2" in members
    assert "1,459 rows" in members and "650 in house 1 and 809 in house 2" in members
    assert "candidate_mnis_id" in tables["members"]["columns_hint"]["id"]
    assert "Leave of Absence" in tables["members"]["columns_hint"]["membership_status"]
    assert "1 = House of Commons" in tables["members"]["columns_hint"]["house"]
    assert "Life peer" in tables["members"]["columns_hint"]["membership_from"]
    assert "house (1 commons, 2 lords)" in "\n".join(tables["members"]["ask_for"]).casefold()

    divisions = "\n".join(tables["commons_divisions"]["warnings"]).casefold()
    assert "fixed bounded window" in divisions and "2024-07-04" in divisions and "2026-12-31" in divisions
    assert "30 page urls" in divisions
    assert "division/<division_id>.json" in divisions and "94 ayes and 347 noes" in divisions
    assert "lordsvotes-api.parliament.uk" in divisions
    assert "searchtotalresults" in divisions
    assert "689 rows with 689 distinct ids" in divisions
    assert "tellers are not counted" in tables["commons_divisions"]["columns_hint"]["aye_count"]
    assert "restarts" in tables["commons_divisions"]["columns_hint"]["number"]
    assert "date window" in "\n".join(tables["commons_divisions"]["ask_for"]).casefold()


def test_members_and_divisions_list_items_are_strings() -> None:
    for table in _source()["tables"]:
        for key in ("ask_for", "warnings"):
            items = table[key]
            assert isinstance(items, list) and items
            assert all(isinstance(item, str) and item.strip() for item in items), (table["id"], key)
