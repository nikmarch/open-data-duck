from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ucdp.conflict-issues"
NAMESPACE = "odd.ucdp_issues.x23_2"
BASE_URL = "https://ucdp.uu.se/downloads/cid/ucdp_issues_dataset"
PATHS = {
    "dyad_issue_years": f"{BASE_URL}_dyadissueyear_232.csv",
    "dyad_years": f"{BASE_URL}_dyadyear_232.csv",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _tables() -> dict[str, dict]:
    return {table["id"]: table for table in _source()["tables"]}


def _discovery_rows() -> dict[str, tuple]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {row[0]: row for row in rows}


def _read_local(table_id: str, path: Path, rows: list[dict[str, str]]) -> list[dict]:
    """Run the facade SQL on a small file written the way UCDP writes it."""
    sql = _discovery_rows()[table_id][2]
    header = re.findall(r"'(\w+)': '(?:BIGINT|VARCHAR)'", sql)
    lines = [";".join(f'"{name}"' for name in header)]
    lines += [";".join(row.get(name, "0") for name in header) for row in rows]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("windows-1252"))

    con = duckdb.connect()
    try:
        con.execute("INSTALL encodings")
        con.execute("LOAD encodings")
    except duckdb.Error as error:
        pytest.skip(f"encodings extension unavailable: {error}")
    result = con.execute(sql.replace(PATHS[table_id], str(path)))
    names = [column[0] for column in result.description]
    return [dict(zip(names, row)) for row in result.fetchall()]


def test_ucdp_issues_is_a_pinned_cc_by_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "version 23.2" in source["attribution"]
    assert "Brosché" in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs", "encodings"]}
    assert source["release"]["latest"]["url"] == PATHS["dyad_issue_years"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert list(_tables()) == list(PATHS)


def test_ucdp_issues_validation_pairs_read_the_same_files_as_the_facade() -> None:
    for table_id, table in _tables().items():
        [validation] = table["validations"]

        assert table["ref"] == f"{NAMESPACE}.{table_id}"
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert f"'{PATHS[table_id]}'" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]


def test_ucdp_issues_discovery_reads_windows_1252_without_semicolons() -> None:
    assert _source()["discovery"]["discover_sql"].count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == set(PATHS)
    for name, (_, reader, path) in rows.items():
        assert reader == "sql"
        assert f"'{PATHS[name]}'" in path
        assert "delim = chr(59)" in path
        assert "encoding = 'windows-1252'" in path


def test_ucdp_issues_facade_cleans_text_and_keeps_codes(tmp_path: Path) -> None:
    [row] = _read_local(
        "dyad_issue_years",
        tmp_path / "issues.csv",
        [
            {
                "year": "1000",
                "side_b": '"Military faction (forces of Hugo Chávez) "',
                "insurgent_subgroup": '""',
                "tier4": "1101",
                "issue_text": '"Independence"',
                "source": '"\r\n1945 (“Manifesto”; pg. 225)\r\n"',
                "ethnicity_1": '"NA"',
                "ideology_1": '"NA"',
                "religion_1": '"1000"',
                "version": "23,2",
            }
        ],
    )

    assert list(row) == list(_tables()["dyad_issue_years"]["columns_hint"])
    assert (row["year"], row["tier4"], row["religion_1"]) == (1000, 1101, 1000)
    assert row["side_b"] == "Military faction (forces of Hugo Chávez)"
    assert row["source"] == "1945 (“Manifesto”; pg. 225)"
    assert (row["insurgent_subgroup"], row["ethnicity_1"], row["ideology_1"]) == (None, None, None)
    assert row["version"] == "23.2"


def test_ucdp_issues_wide_facade_keeps_issue_codes_as_columns(tmp_path: Path) -> None:
    [row] = _read_local(
        "dyad_years",
        tmp_path / "years.csv",
        [{"side_b": '"PKK"', "year": "1995", "ethnicity_2": "NA", "1101": "2", "version": "23,2"}],
    )

    assert list(row) == list(_tables()["dyad_years"]["columns_hint"])
    assert len([name for name in row if name.isdigit()]) == 121
    assert (row["1101"], row["1301"], row["ethnicity_2"], row["version"]) == (2, 0, None, "23.2")


def test_ucdp_issues_warns_about_traps() -> None:
    tables = _tables()
    issue_warnings = "\n".join(tables["dyad_issue_years"]["warnings"])
    for trap in ("year <> 1000", "dropped = 0", "tier4 <> 9999", "not unique", "active_year = 0", "LRA"):
        assert trap in issue_warnings
    wide_warnings = "\n".join(tables["dyad_years"]["warnings"])
    for trap in ('"1101"', "gave up", "> 0", "year <> 1000", "9999", "no country column"):
        assert trap in wide_warnings
