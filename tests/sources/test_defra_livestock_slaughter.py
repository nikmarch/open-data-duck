from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry


CONTENT_API = "https://www.gov.uk/api/content/government/statistics/cattle-sheep-and-pig-slaughter"
MEDIA_BASE = "https://assets.publishing.service.gov.uk/media/"
RELEASE = "6b19405303ce23c9c0f8b24b/livestockslaughter-machine-readable-20261210"


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "defra.livestock.slaughter")


def test_source_is_ogl_and_shares_the_defra_namespace() -> None:
    source = _source()
    [table] = source["tables"]
    assert source["license_url"] == "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
    assert "Open Government Licence v3.0" in source["attribution"]
    assert source["discovery"]["namespace"] == "odd.defra.latest"
    assert table["ref"] == "odd.defra.latest.livestock_slaughter"


def test_latest_is_the_newest_date_stamp_not_the_largest_media_id() -> None:
    content = " ".join(
        MEDIA_BASE + path
        for path in (
            "ffffffffffffffffffffffff/livestockslaughter-machine-readable-20261112.csv",
            f"{RELEASE}.csv",
            "6b1940439155be4b7811ec3e/livestockslaughter-20261210.ods",
        )
    )
    resolve_sql = _source()["release"]["latest"]["resolve_sql"]
    offline_sql = resolve_sql.replace(f"read_text('{CONTENT_API}')", "(SELECT $content AS content)")
    assert offline_sql != resolve_sql
    assert duckdb.connect().execute(offline_sql, {"content": content}).fetchall() == [(RELEASE,)]


def test_reader_parses_months_and_turns_na_into_null(tmp_path: Path) -> None:
    source = _source()
    con = duckdb.connect()
    [(name, reader, sql, _layer, _options)] = con.execute(
        source["discovery"]["discover_sql"].replace("{release}", RELEASE)
    ).fetchall()
    assert (name, reader) == ("livestock_slaughter", "sql")

    sample = tmp_path / "sample.csv"
    sample.write_bytes(
        b'"month","category","value","data_type","country","unit"\r\n'
        b'"Jan-73","adult_bulls",NA,"slaughterings","United Kingdom","thousand head"\r\n'
        b'"Jan-73","steers",141.7,"slaughterings","United Kingdom","thousand head"\r\n'
        b'"Nov-26","pigmeat",83.4541612390049,"meat_production","United Kingdom","thousand tonnes"\r\n'
    )
    url = f"{MEDIA_BASE}{RELEASE}.csv"
    assert url in sql
    result = con.execute(f"SELECT * FROM ({sql.replace(url, str(sample))}) ORDER BY month, category")

    [table] = source["tables"]
    assert [column[0] for column in result.description] == list(table["columns_hint"])
    assert result.fetchall() == [
        (date(1973, 1, 1), "adult_bulls", "slaughterings", "United Kingdom", "thousand head", None),
        (date(1973, 1, 1), "steers", "slaughterings", "United Kingdom", "thousand head", 141.7),
        (date(2026, 11, 1), "pigmeat", "meat_production", "United Kingdom", "thousand tonnes", 83.4541612390049),
    ]
