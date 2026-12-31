from __future__ import annotations

import datetime
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


HDX = "https://data.humdata.org/dataset/"
URLS = {
    "members": HDX + "86674601-e457-4831-b16b-608cc1d24ed6/resource/40821cfc-2013-46ae-b449-88c4ed7be7ad/download/dppa-scmembership.csv",
    "presidencies": HDX + "29db8e66-f111-47c7-9ef2-3501aef906a4/resource/60cd5b90-13d7-4023-81f9-a700022561b1/download/dppa-scelectedpresidents.csv",
}
HEADERS = {
    "members": "id,year,security_council_member,comment,category,last_update",
    "presidencies": "id,country,term,presidency_begins,years_on_council,presidency_number_in_term,membership_type,number_of_total_presidencies,last_update",
}
UPDATED = datetime.date(2026, 12, 9)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "un_peacesecurity.security-council.membership")


def _read(table_id: str, tmp_path: Path, *lines: str) -> list[tuple]:
    """Run the facade SQL on a local CSV and check its columns against the hints."""
    source = _source()
    con = duckdb.connect()
    paths = {name: path for name, _reader, path in con.execute(source["discovery"]["discover_sql"]).fetchall()}
    assert set(paths) == set(URLS)
    assert URLS[table_id] in paths[table_id]
    sample = tmp_path / f"{table_id}.csv"
    sample.write_bytes("\r\n".join([HEADERS[table_id], *lines, ""]).encode())
    result = con.execute(f"SELECT * FROM ({paths[table_id].replace(URLS[table_id], str(sample))}) ORDER BY id")
    table = next(table for table in source["tables"] if table["id"] == table_id)
    assert [column[0] for column in result.description] == list(table["columns_hint"])
    return result.fetchall()


def test_source_is_cc_by_igo_from_the_un_data_hub() -> None:
    source = _source()
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert [table["ref"] for table in source["tables"]] == [f"odd.un_peacesecurity.latest.{name}" for name in URLS]


def test_members_are_typed_and_keep_comments(tmp_path: Path) -> None:
    assert _read(
        "members",
        tmp_path,
        "1,2027,Austria,,Elected,2026-12-09",
        "2,2014,Jordan,Saudi Arabia declined,Elected,2026-12-09",
    ) == [
        (1, 2027, "Austria", "Elected", None, UPDATED),
        (2, 2014, "Jordan", "Elected", "Saudi Arabia declined", UPDATED),
    ]


def test_presidency_dates_work_before_and_after_1970(tmp_path: Path) -> None:
    assert _read(
        "presidencies",
        tmp_path,
        "1,Australia,1946-1947,-756000000000,2,1,Elected,1,2026-12-09",
        "983,France,2026-2027,1827619200000,2,1,Permanent,71,2026-12-09",
    ) == [
        (1, "Australia", datetime.date(1946, 1, 17), "1946-1947", 2, 1, "Elected", 1, UPDATED),
        (983, "France", datetime.date(2027, 12, 1), "2026-2027", 2, 1, "Permanent", 71, UPDATED),
    ]


def test_a_new_date_format_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read("presidencies", tmp_path, "1,Australia,1946-1947,1946-01-17,2,1,Elected,1,2026-12-09")
