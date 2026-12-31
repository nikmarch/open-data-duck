from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry

SOURCE_ID = "cbp.seizures"
NAMESPACE = "odd.cbp_seizures.latest"
SITE = "https://www.cbp.gov"
PAGES = {
    "drug_seizures": f"{SITE}/document/stats/nationwide-drug-seizures",
    "weapon_seizures": f"{SITE}/document/stats/weapons-and-ammunition-seizures",
}
STEMS = {"drug_seizures": "nationwide-drugs", "weapon_seizures": "weapons-ammunition-seizures"}
# Newest first. The last two folders do not sort by date, so the fiscal years must decide.
FILES = [
    "/sites/default/files/2026-12/{stem}-fy24-fy27-nov.csv",
    "/sites/default/files/2026-11/{stem}-fy24-fy27-oct_0.csv",
    "/sites/default/files/2025-11/{stem}-fy22-fy25.csv",
    "/sites/default/files/assets/documents/2023-Oct/{stem}-fy20-fy23.csv",
]
ROWS = {
    "drug_seizures": {
        "FY": "2025", "Month (abbv)": "OCT", "Component": "Office of Field Operations", "Region": "Southwest Border",
        "Land Filter": "Land Only", "Area of Responsibility": "SAN DIEGO FIELD OFFICE", "Drug Type": "Fentanyl",
        "Count of Event": "3", "Sum Qty (lbs)": "12.5",
    },
    "weapon_seizures": {
        "Fiscal Year": "2025", "Month (abbv)": "OCT", "Component": "Office of Field Operations",
        "Region": "Southwest Border", "Area of Responsibility": "Laredo Field Office", "Inbound/Outbound": "OUTBOUND",
        "Mode of Transportation": "Land", "Seizure Type": "Weapons", "Category": "Handgun",
        "Event ID": "3460425857.0", "Quantity Seized": "9.0",
    },
}  # fmt: skip
YEAR = {"drug_seizures": "FY", "weapon_seizures": "Fiscal Year"}
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _paths(tmp_path: Path) -> dict[str, str]:
    """Run discovery on saved pages. Links are repeated and out of order, as on the real pages."""
    sql = _source()["discovery"]["discover_sql"]
    for table, page in PAGES.items():
        links = [link.format(stem=STEMS[table]) for link in reversed(FILES)] * 2
        html = tmp_path / f"{table}.html"
        html.write_text(
            '<a href="/sites/default/files/dictionary.pdf">pdf</a>' + "".join(f'<a href="{link}">x</a>' for link in links),
            encoding="utf-8",
        )
        assert sql.count(f"'{page}'") == 1
        sql = sql.replace(page, str(html))
    rows = duckdb.connect().execute(sql).fetchall()
    assert {reader for _, reader, _ in rows} == {"sql"}
    return {name: path for name, _, path in rows}


def _read(tmp_path: Path, table: str, files: dict[int, list[dict[str, str | None]]]) -> list[dict]:
    """Run the facade SQL on local CSV files. Keys of files are positions in FILES."""
    path = _paths(tmp_path)[table]
    for position, link in enumerate(FILES):
        rows = [ROWS[table] | row for row in files.get(position, [])]
        csv = tmp_path / f"{table}-{position}.csv"
        lines = [",".join(ROWS[table])] + [",".join(value or "" for value in row.values()) for row in rows]
        csv.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        path = path.replace(SITE + link.format(stem=STEMS[table]), str(csv))
    assert SITE not in path
    result = duckdb.connect().execute(path)
    names = [column[0] for column in result.description]
    return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


def test_cbp_seizures_source_contract() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.cbp.gov/site-policy-notices/copyright-notice"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["discovery"]["force_download"] is True
    assert [table["id"] for table in source["tables"]] == list(PAGES)
    for table in source["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert table["rows_estimate"] > 0
        (validation,) = table["validations"]
        assert validation["id"] == table["ref"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]


def test_cbp_seizures_discovery_sql_is_allowed(tmp_path: Path) -> None:
    sql = _source()["discovery"]["discover_sql"]
    for text in (sql, *_paths(tmp_path).values()):
        assert not set(re.findall(r"[a-z0-9_]+", text.lower())) & BLOCKED_TOKENS


@pytest.mark.parametrize("table", list(PAGES))
def test_cbp_seizures_lists_each_file_once_newest_first(tmp_path: Path, table: str) -> None:
    path = _paths(tmp_path)[table]
    file_list = re.search(r"read_csv\(\[(.*?)\]", path).group(1)
    assert re.findall(r"'([^']+)'", file_list) == [SITE + link.format(stem=STEMS[table]) for link in FILES]


@pytest.mark.parametrize("table", list(PAGES))
def test_cbp_seizures_takes_each_fiscal_year_from_the_newest_file_that_has_it(tmp_path: Path, table: str) -> None:
    year = YEAR[table]
    measure = "Count of Event" if table == "drug_seizures" else "Quantity Seized"
    # The fy22-fy25 file (position 2) has no 2022, like the real drug file, so 2022 comes from position 3.
    files = {
        0: [{year: "2027 (FYTD)", measure: "10"}, {year: "2027 (FYTD)", measure: "11"}, {year: "2025", measure: "12"}],
        1: [{year: "2027 (FYTD)", measure: "20"}, {year: "2025", measure: "21"}],
        2: [{year: "2025", measure: "30"}, {year: "2023", measure: "31"}],
        3: [{year: "2023", measure: "40"}, {year: "2022", measure: "41"}],
    }
    column = "seizure_events" if table == "drug_seizures" else "quantity"
    rows = sorted((row["fiscal_year"], row[column]) for row in _read(tmp_path, table, files))
    assert rows == [(2022, 41), (2023, 31), (2025, 12), (2027, 10), (2027, 11)]


@pytest.mark.parametrize("table", list(PAGES))
@pytest.mark.parametrize(
    ("label", "month", "year", "start"),
    [
        ("2025", "OCT", 2025, "2024-10-01"),
        ("2025", "DEC", 2025, "2024-12-01"),
        ("2025", "JAN", 2025, "2025-01-01"),
        ("2025", "SEP", 2025, "2025-09-01"),
        ("2027 (FYTD)", "NOV", 2027, "2026-11-01"),
    ],
)
def test_cbp_seizures_month_start(tmp_path: Path, table: str, label: str, month: str, year: int, start: str) -> None:
    (row,) = _read(tmp_path, table, {0: [{YEAR[table]: label, "Month (abbv)": month}]})
    assert (row["fiscal_year"], row["fiscal_year_label"], str(row["month_start"])) == (year, label, start)


def test_cbp_seizures_drug_names_and_columns(tmp_path: Path) -> None:
    drugs = ["Lsd", "Other Drugs**", "Khat (Catha Edulis)"]
    rows = _read(tmp_path, "drug_seizures", {0: [{"Drug Type": drug} for drug in drugs]})
    assert [row["drug_type"] for row in rows] == ["LSD", "Other Drugs", "Khat (Catha Edulis)"]
    assert rows[0]["area_of_responsibility"] == "San Diego Field Office"
    assert (rows[0]["seizure_events"], rows[0]["quantity_lbs"]) == (3, 12.5)
    assert list(rows[0]) == list(_source()["tables"][0]["columns_hint"])


def test_cbp_seizures_weapon_values_and_columns(tmp_path: Path) -> None:
    changes = [
        {},
        {"Mode of Transportation": "AIR", "Event ID": "6517355402", "Quantity Seized": "1025200"},
        {"Mode of Transportation": "OTHER / NONE", "Event ID": "-2147483648.0", "Quantity Seized": None},
    ]
    rows = _read(tmp_path, "weapon_seizures", {0: changes})
    assert [(row["transport_mode"], row["event_id"], row["quantity"]) for row in rows] == [
        ("Land", 3460425857, 9),
        ("Air", 6517355402, 1025200),
        ("Other", None, None),
    ]
    assert list(rows[0]) == list(_source()["tables"][1]["columns_hint"])


def test_cbp_seizures_keeps_identical_weapon_rows(tmp_path: Path) -> None:
    assert len(_read(tmp_path, "weapon_seizures", {0: [{}, {}]})) == 2
