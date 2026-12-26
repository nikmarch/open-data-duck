from __future__ import annotations

import re
from pathlib import Path

import pytest

from odd import source_sql_policy as policy
from odd.registry_validation import _validate_extensions, _validate_source_sql

CPP_POLICY = Path("src/source_sql_policy.cpp")
URL = "https://example.com/a.csv"


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM read_csv('{URL}', header = true, delim := ',')",
        f"FROM read_csv(['{URL}', 'https://example.com/b.csv'])",
        "SELECT * FROM read_json('https://example.com/api?year=' || (SELECT max(y) FROM (VALUES (2025)) v(y)))",
        f"SELECT * FROM read_csv(CASE WHEN true THEN '{URL}' ELSE 's3://bucket/b.csv' END)",
        "SELECT * FROM read_csv(list_transform(range(3), lambda i: 'https://example.com/' || i || '.csv'))",
        "SELECT * FROM st_read('/vsizip/vsicurl/https://example.com/a.zip/a.shp')",
        f"WITH a AS (SELECT * FROM read_csv('{URL}')), b AS (SELECT * FROM a) SELECT * FROM b JOIN A USING (id)",
        "WITH RECURSIVE t AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM t WHERE n < 3) SELECT * FROM t",
        "SELECT unnest([1, 2]), row_number() OVER () FROM generate_series(1, 3)",
    ],
)
def test_allows_remote_reads_and_ctes(sql: str) -> None:
    policy.check_source_sql("example.source", sql)


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("SELECT * FROM private_table", "not a CTE"),
        ("SELECT * FROM main.private_table", "not a CTE"),
        ("SELECT * FROM '/etc/passwd'", "not a CTE"),
        ("WITH t AS (SELECT 1) SELECT * FROM main.t", "not a CTE"),
        ("WITH t AS (SELECT * FROM t) SELECT * FROM t", "not a CTE"),
        ("WITH a AS (SELECT * FROM b), b AS (SELECT 1) SELECT * FROM a", "not a CTE"),
        ("SELECT * FROM (WITH t AS (SELECT 1) SELECT * FROM t) x, t", "not a CTE"),
        ("SELECT (SELECT max(x) FROM private_table)", "not a CTE"),
        ("SELECT 1 WHERE EXISTS (SELECT 1 FROM private_table)", "not a CTE"),
        ("SELECT 1 UNION ALL SELECT x FROM private_table", "not a CTE"),
        ("SELECT 1 ORDER BY (SELECT x FROM private_table)", "not a CTE"),
        ("SELECT 1 LIMIT (SELECT x FROM private_table)", "not a CTE"),
        ("SELECT * FROM (VALUES ((SELECT x FROM private_table))) v(y)", "not a CTE"),
        ("SELECT * FROM (SELECT 1 a) l JOIN (SELECT 1 a) r ON l.a = (SELECT x FROM private_table)", "not a CTE"),
        ("SELECT * FROM read_csv('/etc/passwd')", "literal remote URL"),
        ("SELECT * FROM read_text('../secret')", "literal remote URL"),
        ("SELECT * FROM read_text('file:///etc/passwd')", "literal remote URL"),
        ("SELECT * FROM read_csv('http://example.com/a.csv')", "literal remote URL"),
        ("SELECT * FROM read_csv(['https://example.com/a.csv', '/etc/passwd'])", "literal remote URL"),
        ("SELECT * FROM read_csv(['https://example.com/a.csv'] || ['/etc/passwd'])", "literal remote URL"),
        ("SELECT * FROM read_csv('https://' || 'example.com/a.csv')", "literal remote URL"),
        ("SELECT * FROM read_csv(CASE WHEN true THEN '/etc/passwd' ELSE 'https://example.com/a' END)", "literal remote URL"),
        ("SELECT * FROM read_csv(replace('https://example.com/a', 'https://example.com', '/etc'))", "literal remote URL"),
        ("SELECT * FROM st_read('/vsizip//etc/secret.zip')", "literal remote URL"),
        ("SELECT * FROM read_csv('test/fixtures/a.csv')", "literal remote URL"),
        (f"SELECT * FROM read_csv('{URL}', store_rejects = true)", "option 'store_rejects'"),
        (f"SELECT * FROM read_csv('{URL}', store_rejects := true)", "option 'store_rejects'"),
        ("SELECT * FROM duckdb_secrets()", "table function 'duckdb_secrets'"),
        ("SELECT * FROM DuckDB_Settings()", "table function 'duckdb_settings'"),
        ("SELECT * FROM query('SELECT 1')", "table function 'query'"),
        ("SELECT * FROM query_table('private_table')", "table function 'query_table'"),
        ("SELECT * FROM sqlite_scan('a.db', 't')", "table function 'sqlite_scan'"),
        ("SELECT getvariable('token')", "may not call 'getvariable'"),
        ("SELECT CURRENT_SETTING('s3_secret_access_key')", "may not call 'current_setting'"),
        ("SELECT main.my_macro()", "schema-qualified"),
        ("SELECT 1; SELECT 2", "single statement"),
        ("CREATE TABLE t AS SELECT 1", "does not parse as a SELECT"),
    ],
)
def test_refuses_everything_else(sql: str, message: str) -> None:
    with pytest.raises(policy.SourceSqlError, match=re.escape(message)):
        policy.check_source_sql("example.source", sql)


@pytest.mark.parametrize(
    ("source_id", "url", "allowed"),
    [
        ("example.source", "https://example.com:8443/a", True),
        ("example.source", "zip://https://example.com/a.zip/b.csv", True),
        ("example.source", "https://example.com", False),
        ("example.source", "https://user@example.com/a", False),
        ("example.source", "https:///etc/passwd", False),
        ("gdelt.events", "http://data.gdeltproject.org/events/a.zip", True),
        ("gdelt.events", "http://example.com/a.zip", False),
        ("example.source", "http://data.gdeltproject.org/events/a.zip", False),
        (policy.FIXTURE_SOURCE_ID, "test/fixtures/a.csv", True),
        (policy.FIXTURE_SOURCE_ID, "test/fixtures/../../secret", False),
    ],
)
def test_url_rules(source_id: str, url: str, allowed: bool) -> None:
    assert policy.is_allowed_url(source_id, url) is allowed


def test_validate_checks_the_rows_that_constant_discovery_returns() -> None:
    def messages(reader: str, path: str) -> list[str]:
        literal = path.replace("'", "''")
        sql = f"SELECT 'first' AS name, '{reader}' AS reader, '{literal}' AS path"
        source = {"id": "example.source", "discovery": {"discover_sql": sql}}
        return [error.message for error in _validate_source_sql(source, "sources[0]")]

    assert messages("read_csv", URL) == []
    assert messages("sql", f"SELECT * FROM read_csv('{URL}')") == []
    assert "remote URL" in messages("read_csv", "/etc/passwd")[0]
    assert "listed reader" in messages("sqlite_scan", URL)[0]
    assert "not a CTE" in messages("sql", "SELECT * FROM private_table")[0]


def test_validate_checks_resolve_sql_and_extensions() -> None:
    source = {
        "id": "example.source",
        "release": {"latest": {"resolve_sql": "SELECT * FROM private_table"}},
        "requirements": {"duckdb_extensions": ["httpfs", {"name": "shellfs", "repository": "community"}]},
    }

    assert [error.path for error in _validate_source_sql(source, "s")] == ["s.release.latest.resolve_sql"]
    assert [error.path for error in _validate_extensions(source, "s")] == ["s.requirements.duckdb_extensions[1]"]


@pytest.mark.parametrize("sql_field", ["resolve_sql", "discover_sql"])
def test_validate_requires_httpfs_when_release_or_discovery_sql_reads_a_url(sql_field: str) -> None:
    def paths(extensions: list, url: str = URL) -> list[str]:
        sql = f"SELECT content FROM read_text('{url}')"
        block = {"release": {"latest": {"resolve_sql": sql}}}
        if sql_field == "discover_sql":
            block = {"discovery": {"discover_sql": sql}}
        source = {"id": "example.source", "requirements": {"duckdb_extensions": extensions}, **block}
        return [error.path for error in _validate_source_sql(source, "s") if "must include httpfs" in error.message]

    assert len(paths(["spatial"])) == 1
    assert paths(["spatial"])[0].endswith(sql_field)
    assert paths(["httpfs", "spatial"]) == []
    assert paths([{"name": "zipfs", "repository": "community"}], "zip://https://example.org/a.zip/a.csv") == []


@pytest.mark.parametrize(
    "name", ["REMOTE_READERS", "PURE_TABLE_FUNCTIONS", "READER_OPTIONS", "BLOCKED_FUNCTIONS", "ALLOWED_EXTENSIONS"]
)
def test_extension_and_validator_share_the_same_lists(name: str) -> None:
    match = re.search(rf"{name} = \{{(.*?)\}};", CPP_POLICY.read_text(encoding="utf-8"), re.DOTALL)

    assert match is not None
    assert set(re.findall(r'"([^"]+)"', match.group(1))) == getattr(policy, name)
