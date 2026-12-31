from __future__ import annotations

import datetime
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

CSV_URL = (
    "https://data.humdata.org/dataset/bbda5fe5-0cd5-4865-9ff4-a07a8f55e87b/resource/"
    "6f7be431-5484-484e-a4a1-40ed1c0e9fd9/download/dppa-article51.csv"
)
HEADER = (
    "id,year,datesent,documentsymbol,documenturl,title,mainauthor,"
    "hasmultipleauthors,additionalauthors_if_applicable,last_update"
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "un_peacesecurity.article-51")


def _read(tmp_path: Path, *lines: str) -> list[dict]:
    """Run the facade SQL on a local CSV and check its columns against the hints."""
    source = _source()
    con = duckdb.connect()
    [(name, reader, path)] = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("article51_letters", "sql")
    assert path.count(CSV_URL) == 1
    sample = tmp_path / "letters.csv"
    sample.write_bytes("\r\n".join([HEADER, *lines, ""]).encode())
    result = con.execute(f"SELECT * FROM ({path.replace(CSV_URL, str(sample))}) ORDER BY id")
    columns = [column[0] for column in result.description]
    assert columns == list(source["tables"][0]["columns_hint"])
    return [dict(zip(columns, row)) for row in result.fetchall()]


def test_source_is_cc_by_igo_from_the_un_data_hub() -> None:
    source = _source()
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert source["release"]["latest"]["url"] == CSV_URL
    assert [table["ref"] for table in source["tables"]] == ["odd.un_peacesecurity.latest.article51_letters"]


def test_stray_whitespace_does_not_split_countries_or_symbols(tmp_path: Path) -> None:
    rows = _read(
        tmp_path,
        "1,1993,1993-07-15,S/26092,https://a.example,Letter  one ,Tajikistan ,False,,2026-12-21",
        '2,2026,2026-04-02,"\nS/2026/279",https://b.example,"\nLetter\u00a0two",Tajikistan,False,,2026-12-21',
    )
    assert {row["main_author"] for row in rows} == {"Tajikistan"}
    assert [row["document_symbol"] for row in rows] == ["S/26092", "S/2026/279"]
    assert [row["title"] for row in rows] == ["Letter one", "Letter two"]
    assert rows[0]["date_sent"] == datetime.date(1993, 7, 15)
    assert (rows[0]["has_multiple_authors"], rows[0]["additional_authors"]) == (False, [])


def test_joint_letters_list_the_other_authors(tmp_path: Path) -> None:
    (row,) = _read(
        tmp_path,
        '709,1998,1998-10-15,S/1998/958,https://a.example,Letter,Russian Federation,True,"Tajikistan, Uzbekistan",2026-12-21',
    )
    assert row["has_multiple_authors"] is True
    assert row["additional_authors"] == ["Tajikistan", "Uzbekistan"]


def test_a_broken_date_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, "1,1993,unknown,S/26092,https://a.example,Letter,Tajikistan,False,,2026-12-21")


def test_warnings_say_a_letter_is_a_claim() -> None:
    warnings = " ".join(_source()["tables"][0]["warnings"])
    assert "A letter is a claim" in warnings
    assert "not conflicts or strikes" in warnings
    assert "list_contains(additional_authors" in warnings
