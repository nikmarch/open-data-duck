from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "europarl.elections"
NAMESPACE = "odd.europarl.elections"
BASE = "https://results.elections.europa.eu/data-sheets/csv/"
TABLES = [
    "party_results",
    "seats_by_party",
    "seats_by_group",
    "parties",
    "political_groups",
    "turnout_by_country",
    "turnout_eu",
]
TERMS = [f"{year}-{year + 5}" for year in range(1979, 2025, 5)]
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, str]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    assert all(reader == "sql" for _, reader, _ in rows)
    return {name: path for name, _, path in rows}


def _paths(sql: str) -> list[str]:
    match = re.search(r"list_transform\((\[[^\]]*\])", sql)
    assert match, sql
    return re.findall(r"'([^']+)'", match.group(1))


def test_europarl_elections_is_a_keyless_attribution_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://elections.europa.eu/en/legal-notice/"
    assert "European Parliament" in source["authority"]
    assert "Source: European Parliament" in source["attribution"]
    assert "CC BY 4.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == TABLES
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_europarl_elections_every_table_has_a_matching_validation_pair() -> None:
    for table in _source()["tables"]:
        [validation] = table["validations"]
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert validation["id"] == table["ref"]
        assert validation["release"] == "elections"
        assert validation["source_release"] == "2024-09-20"
        assert validation["compare"] == "exact"
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "read_csv" not in validation["odd_sql"]
        assert f"read_csv('{BASE}" in validation["direct_sql"]
        assert "delim = ';'" in validation["direct_sql"]
        limit = f"LIMIT {validation['limit']}"
        assert limit in validation["direct_sql"] and limit in validation["odd_sql"]
        for column in validation["order_by"]:
            assert column.split()[0] in validation["direct_sql"]
            assert column.split()[0] in validation["odd_sql"]


def test_europarl_elections_discovery_is_safe_single_statement() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    tokens = set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower()))
    assert not tokens & BLOCKED_SOURCE_SQL_TOKENS
    # Native validation rejects any semicolon, so the delimiter is chr(59).
    assert discover_sql.count(";") == 1
    rows = _discovery_rows()
    assert list(rows) == TABLES
    for name, path in rows.items():
        assert ";" not in path, name
        assert "delim = chr(59)" in path, name
        assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_SOURCE_SQL_TOKENS, name
        # Parse only (no bind, no network): the nested SQL must be one valid SELECT.
        [(serialized,)] = duckdb.connect().execute("SELECT json_serialize_sql(?)", [path]).fetchall()
        assert '"error":false' in serialized, (name, serialized[:300])


def test_europarl_elections_url_lists_cover_every_term() -> None:
    rows = _discovery_rows()

    party_results = _paths(rows["party_results"])
    assert len(party_results) == 128
    assert {p.split("/")[0] for p in party_results} == set(TERMS[-4:])
    assert "2024-2029/de" in party_results and "2009-2014/ni" in party_results
    assert "2024-2029/uk" not in party_results  # UK left before 2024

    seats_by_party = _paths(rows["seats_by_party"])
    assert len(seats_by_party) == 238
    assert {p.split("/")[0] for p in seats_by_party} == set(TERMS)
    assert "1979-1984/be" in seats_by_party and "1979-1984/es" not in seats_by_party

    seats_by_group = _paths(rows["seats_by_group"])
    assert len(seats_by_group) == 248
    assert sorted(p for p in seats_by_group if p.endswith("/eu")) == [f"{t}/eu" for t in TERMS]

    for table in ("parties", "political_groups"):
        assert _paths(rows[table]) == TERMS
        assert "quote = '\"', escape = '\"'" in rows[table]


def test_europarl_elections_path_columns_from_filename(tmp_path: Path) -> None:
    # Mirror the published layout so filename-derived term/division_id can be checked offline.
    files = {
        "2024-2029/election-results/results-parties/results-parties-de.csv": "DE01;COALITION;30.0;OFFICIAL;2024-07-16 13:26\r\n",
        "2009-2014/election-results/results-parties/results-parties-fbe.csv": "BE05;PARTY;13.23;FINAL;\r\n",
    }
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True)
        path.write_text("PARTY_ID;TYPE;VOTES_PERCENT;UPDATE_STATUS;UPDATE_TIME\r\n" + body)

    sql = _discovery_rows()["party_results"].replace(BASE, f"{tmp_path.as_posix()}/")
    sql = re.sub(r"list_transform\(\[[^\]]*\]", "list_transform(['2024-2029/de', '2009-2014/fbe']", sql)
    rows = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY ALL").fetchall()
    assert rows == [
        ("2009-2014", 2009, "FBE", "BE05", "PARTY", 13.23, "FINAL", None),
        ("2024-2029", 2024, "DE", "DE01", "COALITION", 30.0, "OFFICIAL", "2024-07-16 13:26"),
    ]


def test_europarl_elections_parties_reader_handles_doubled_quotes(tmp_path: Path) -> None:
    # 2019-2024/parties.csv has labels like """Enhedslisten, de Rød-Grønne""" that the sniffer misreads.
    path = tmp_path / "2019-2024/election-results/parties.csv"
    path.parent.mkdir(parents=True)
    path.write_text(
        "DIVISION_ID;ID;TYPE;ACRONYM;LABEL;MEMBER_OF_COALITION;COALITION_MEMBERS\r\n"
        'DK;DK09;PARTY;Ø (EL);"""Enhedslisten, de Rød-Grønne""";;\r\n'
        "DE;DE04;PARTY;AfD;Alternative für Deutschland;;\r\n"
    )
    sql = _discovery_rows()["parties"].replace(BASE, f"{tmp_path.as_posix()}/")
    sql = re.sub(r"list_transform\(\[[^\]]*\]", "list_transform(['2019-2024']", sql)
    rows = duckdb.connect().execute(f"SELECT term, ID, LABEL FROM ({sql}) ORDER BY ID").fetchall()
    assert rows == [
        ("2019-2024", "DE04", "Alternative für Deutschland"),
        ("2019-2024", "DK09", '"Enhedslisten, de Rød-Grønne"'),
    ]


def test_europarl_elections_columns_hint_and_warnings() -> None:
    tables = {table["id"]: table for table in _source()["tables"]}
    for table in tables.values():
        assert table["columns_hint"], table["id"]
        assert table["ask_for"], table["id"]
        assert table["warnings"], table["id"]
    assert {"term", "election_year", "division_id", "PARTY_ID", "VOTES_PERCENT"} <= set(tables["party_results"]["columns_hint"])
    assert "COALITION rows are the totals" in "\n".join(tables["seats_by_party"]["warnings"])
    assert "'EU' is already the Parliament total" in "\n".join(tables["seats_by_group"]["warnings"])
    assert "no absolute vote counts" in "\n".join(tables["party_results"]["warnings"])
    assert "Overlap" in "\n".join(tables["party_results"]["warnings"])
