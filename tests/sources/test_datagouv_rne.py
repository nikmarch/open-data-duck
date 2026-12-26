from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "datagouv.rne"
NAMESPACE = "odd.datagouv_rne.latest"
DATASET_API = "https://www.data.gouv.fr/api/1/datasets/repertoire-national-des-elus-1/"

# Table id -> mandate suffix of the data.gouv.fr file name (elus-<mandate>-<suffix>.csv).
TABLE_SUFFIXES = {
    "deputies": "dep",
    "senators": "sen",
    "meps": "rpe",
    "regional_councillors": "cr",
    "departmental_councillors": "cd",
    "municipal_councillors": "cm",
    "community_councillors": "epci",
    "arrondissement_councillors": "ca",
    "mayors": "mai",
    "assembly_members": "ma",
    "consular_councillors": "cons",
    "afe_members": "afe",
}

# Every RNE file carries the elected official's identity block.
PERSON_COLUMNS = {
    "nom",
    "prenom",
    "code_sexe",
    "date_naissance",
    "code_csp",
    "libelle_csp",
    "date_debut_mandat",
}

SOURCE_SQL_BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _aliases(table_sql: str) -> list[str]:
    # The generated table SQL is `SELECT <expr> AS alias, ... FROM read_csv(...)`.
    select_list = table_sql[len("SELECT ") : table_sql.index(" FROM read_csv(")]
    return re.findall(r" AS ([a-z_]+)(?:,|$)", select_list)


def test_datagouv_rne_is_an_open_licence_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["categories"] == ["elections"]
    assert source["geography"] == [{"level": "country", "code": "FR"}]
    assert "Ministère de l'Intérieur" in source["authority"]
    assert "Répertoire national des élus" in source["authority"]
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence/"
    assert "Licence Ouverte" in source["attribution"]
    assert "repertoire-national-des-elus-1" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics", "coverage", "cadence"):
        assert legacy_field not in source


def test_datagouv_rne_release_resolves_the_dataset_last_modified_date() -> None:
    release = _source()["release"]

    assert release["latest"]["url"] == DATASET_API
    assert "pinned" not in release
    resolve_sql = release["latest"]["resolve_sql"]
    assert f"read_json('{DATASET_API}'" in resolve_sql
    assert "left(last_modified, 10) AS release" in resolve_sql
    assert resolve_sql.count(";") == 1
    assert not _tokens(resolve_sql) & SOURCE_SQL_BLOCKED_TOKENS


def test_datagouv_rne_discovery_lists_twelve_sql_tables_by_mandate_suffix() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert discover_sql.count(";") == 1
    assert ";" not in discover_sql.rstrip().rstrip(";")
    assert not _tokens(discover_sql) & SOURCE_SQL_BLOCKED_TOKENS
    # Resource URLs come from the dataset API; nothing is hard-coded to a timestamped upload.
    assert f"read_json('{DATASET_API}')" in discover_sql
    assert "static.data.gouv.fr" not in discover_sql
    assert "regexp_extract(lower(r.url), '-([a-z]+)[.]csv$', 1) AS mandate" in discover_sql
    for table_id, suffix in TABLE_SUFFIXES.items():
        assert f"SELECT '{table_id}' AS name," in discover_sql
        assert f"FROM files WHERE mandate = '{suffix}'" in discover_sql
    assert discover_sql.count("'sql' AS reader") == len(TABLE_SUFFIXES)
    # Every generated table SQL reads the whole CSV as VARCHAR (codes keep leading zeros).
    assert discover_sql.count("header = true, all_varchar = true") == len(TABLE_SUFFIXES)


def test_datagouv_rne_discovery_sql_parses_offline() -> None:
    discover_sql = _source()["discovery"]["discover_sql"].rstrip().rstrip(";")
    # Swap the live API read for a fixture row so the WITH/UNION shape binds without network.
    offline = discover_sql.replace(
        f"(SELECT unnest(resources) AS r FROM read_json('{DATASET_API}'))",
        "(SELECT {'url': 'https://static.data.gouv.fr/x/elus-maire-mai.csv'} AS r)",
    )
    assert offline != discover_sql
    rows = duckdb.connect().execute(offline).fetchall()

    assert [row[0] for row in rows] == ["mayors"]
    name, reader, path = rows[0]
    assert reader == "sql"
    assert path.startswith("SELECT ")
    assert "FROM read_csv('https://static.data.gouv.fr/x/elus-maire-mai.csv', header = true, all_varchar = true)" in path
    assert ";" not in path
    assert not _tokens(path) & SOURCE_SQL_BLOCKED_TOKENS
    # The nested SELECT is itself valid SQL once the outer literal unescaped its quotes:
    # bind it against an in-memory table shaped like the mayors CSV header.
    con = duckdb.connect()
    header = re.findall(r'"([^"]+)"', path[: path.index(" FROM read_csv(")])
    con.execute(
        "CREATE TABLE rne_fixture AS SELECT "
        + ", ".join(f"'' AS \"{column}\"" for column in dict.fromkeys(header))
        + " LIMIT 0"
    )
    bound = path.replace(path[path.index("read_csv("):], "rne_fixture")
    assert [column[0] for column in con.execute(f"DESCRIBE {bound}").fetchall()] == _aliases(path)


def test_datagouv_rne_tables_rename_to_snake_case_and_cast_dates() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    tables = _tables()
    assert list(tables) == list(TABLE_SUFFIXES)

    for table_id, table in tables.items():
        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert table["rows_basis"] == "full"
        assert table["rows_estimate"] > 0
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", table["rows_as_of"])
        start = discover_sql.index(f"SELECT '{table_id}' AS name,")
        table_sql_literal = discover_sql[start:].split("' AS path", 1)[0]
        table_sql = table_sql_literal[table_sql_literal.index("'SELECT ") + 1 :].replace("''", "'")
        aliases = _aliases(table_sql)
        assert PERSON_COLUMNS <= set(aliases), table_id
        assert set(table["columns_hint"]) <= set(aliases), (table_id, set(table["columns_hint"]) - set(aliases))
        assert len(aliases) == len(set(aliases)), table_id
        assert all(re.fullmatch(r"[a-z][a-z0-9_]*", alias) for alias in aliases), table_id
        assert 'CAST("Date de naissance" AS DATE) AS date_naissance' in table_sql
        assert 'CAST("Date de début du mandat" AS DATE) AS date_debut_mandat' in table_sql
        assert 'CAST("Code de la catégorie socio-professionnelle" AS INTEGER) AS code_csp' in table_sql
        if "date_debut_fonction" in aliases:
            assert 'CAST("Date de début de la fonction" AS DATE) AS date_debut_fonction' in table_sql


def test_datagouv_rne_tables_have_matching_validation_pairs() -> None:
    for table_id, table in _tables().items():
        ref = table["ref"]
        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release"] == "2026-12-16"
        assert validation["compare"] == "exact"
        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"FROM {ref}" in odd_sql
        assert "read_" not in odd_sql
        assert "SET VARIABLE rne_url = (" in direct_sql
        assert f"read_json('{DATASET_API}')" in direct_sql
        assert f"WHERE lower(r.url) LIKE '%-{TABLE_SUFFIXES[table_id]}.csv'" in direct_sql
        assert "read_csv(getvariable('rne_url'), header = true, all_varchar = true)" in direct_sql
        # Same projection, filter, order and limit on both sides.
        odd_projection = odd_sql[odd_sql.rindex("SELECT ") : odd_sql.index(f"\nFROM {ref}")]
        assert f"{odd_projection}\nFROM (SELECT " in direct_sql
        assert direct_sql[direct_sql.index("ORDER BY") :] == odd_sql[odd_sql.index("ORDER BY") :]
        if "WHERE" in odd_sql:
            odd_where = odd_sql[odd_sql.index("WHERE") : odd_sql.index("ORDER BY")]
            assert odd_where in direct_sql
        assert validation["limit"] <= 5


def test_datagouv_rne_warnings_cover_size_party_gap_and_upload_cadence() -> None:
    tables = _tables()
    municipal = "\n".join(tables["municipal_councillors"]["warnings"])
    assert "always filter code_commune or code_departement" in municipal
    assert "No party" in municipal
    assert "code_commune" in tables["mayors"]["columns_hint"]
    assert "datagouv.elections" in tables["mayors"]["columns_hint"]["code_commune"]
    for table_id in ("deputies", "senators", "meps"):
        assert "party" in "\n".join(tables[table_id]["warnings"]).lower(), table_id
    assert "2026-12-16" in "\n".join(tables["afe_members"]["warnings"])
    assert "2026-12-16" in "\n".join(tables["consular_councillors"]["warnings"])
