from __future__ import annotations

import csv
import datetime
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


URL = (
    "https://data.humdata.org/dataset/877d6c83-070a-4a83-8253-71f74a2f9f6f/resource/"
    "8e85ac3a-376c-4ffc-a5d8-7113d07908ef/download/dppadpo-ucpre2010.csv"
)
# A subset of the upstream header, with one of the ~60 columns the facade drops.
HEADER = [
    "ID", "Date", "Contributor", "Contributor_ISO-3", "Contributor_Capital", "Mission", "Mission_Country",
    "Mission_Country_ISO-3", "Mission_HQ", "Experts_on_Mission", "Formed_Police_Units", "Individual_Police",
    "Civilian_Police", "Troops", "Observers",
]
URUGUAY = ["1", "2009-12-31", "Uruguay", "URY", "Montevideo", "MONUC", "DR Congo", "COD", "Kinshasa", "46", "", "", "", "1310.0", "46"]
ITALY = ["2", "2009-12-31", "Italy", "ITA", "Rome", "UNMIK", "Serbia", "SRB", "Pristina", "", "", "1", "1.0", "", ""]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "un_peacekeeping.uniformed_personnel_pre2010")


def _read(tmp_path: Path, *rows: list[str]) -> list[tuple]:
    """Run the facade SQL on a local CSV and check its columns against the hints."""
    source = _source()
    con = duckdb.connect()
    ((name, reader, path),) = con.execute(source["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("uniformed_personnel_pre2010", "sql")
    assert URL in path
    sample = tmp_path / "sample.csv"
    with sample.open("w", newline="") as handle:
        csv.writer(handle).writerows([HEADER, *rows])
    result = con.execute(f"SELECT * FROM ({path.replace(URL, str(sample))}) ORDER BY id")
    assert [column[0] for column in result.description] == list(source["tables"][0]["columns_hint"])
    return result.fetchall()


def test_source_is_cc_by_igo_from_the_un_data_hub() -> None:
    source = _source()
    assert source["license_url"] == "https://creativecommons.org/licenses/by/3.0/igo/legalcode"
    assert "CC BY-IGO 3.0" in source["attribution"]
    assert source["release"]["latest"]["url"] == URL
    assert [table["ref"] for table in source["tables"]] == ["odd.un_peacekeeping.latest.uniformed_personnel_pre2010"]


def test_counts_are_integers_and_blanks_stay_null(tmp_path: Path) -> None:
    day = datetime.date(2009, 12, 31)
    assert _read(tmp_path, URUGUAY, ITALY) == [
        (1, day, "Uruguay", "URY", "MONUC", "DR Congo", "COD", "Kinshasa", 1310, 46, None, None, None, 46),
        (2, day, "Italy", "ITA", "UNMIK", "Serbia", "SRB", "Pristina", None, None, 1, 1, None, None),
    ]


def test_a_non_numeric_count_fails_instead_of_becoming_null(tmp_path: Path) -> None:
    with pytest.raises(duckdb.ConversionException):
        _read(tmp_path, [*URUGUAY[:-1], "n/a"])
