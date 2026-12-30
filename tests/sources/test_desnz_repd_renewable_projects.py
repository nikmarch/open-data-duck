from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import duckdb

from odd.registry import load_registry


CONTENT_API = "https://www.gov.uk/api/content/government/publications/renewable-energy-planning-database-quarterly-extract"
RELEASE = "6af42ff0a4004bdbe54e54a5/REPD_Publication_Q3_2026"
CSV_URL = f"https://assets.publishing.service.gov.uk/media/{RELEASE}.csv"
HEADER = [
    "Old Ref ID", "Ref ID", "Record Last Updated (dd/mm/yyyy)", "Operator (or Applicant)", "Site Name",
    "Technology Type", "Storage Type", "Storage Co-location REPD Ref ID", "Installed Capacity (MWelec)",
    "Share Community Scheme", "CHP Enabled", "CfD Allocation Round", "RO Banding (ROC/MWh)", "FiT Tariff (p/kWh)",
    "CfD Capacity (MW)", "Turbine Capacity (MW)", "No. of Turbines", "Height of Turbines (m)",
    "Mounting Type for Solar", "Development Status", "Development Status (short)",
    "Are they re-applying (New REPD Ref)", "Are they re-applying (Old REPD Ref)", "Address", "County", "Region",
    "Country", "Post Code", "X-coordinate", "Y-coordinate", "Planning Authority", "Planning Application Reference",
    "Appeal Reference", "Secretary of State Reference", "Type of Secretary of State Intervention", "Judicial Review",
    "Offshore Wind Round", "Planning Application Submitted", "Planning Application Withdrawn",
    "Planning Permission Refused", "Appeal Lodged", "Appeal Withdrawn", "Appeal Refused", "Appeal Granted",
    "Planning Permission  Granted", "Secretary of State - Intervened", "Secretary of State - Refusal",
    "Secretary of State - Granted", "Planning Permission Expired", "Under Construction", "Operational",
    "Heat Network Ref", "Solar Site Area (sqm)",
]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "desnz.repd.renewable-projects")


def _read(tmp_path: Path, *rows: dict[str, str]) -> list[dict]:
    """Run the facade SQL over a small CSV with the upstream header."""
    sample = tmp_path / "sample.csv"
    # ASCII only: other encodings need the encodings extension, which unit tests do not download.
    with sample.open("w", encoding="ascii", newline="") as handle:
        writer = csv.DictWriter(handle, HEADER, restval="")
        writer.writeheader()
        writer.writerows(rows)
    connection = duckdb.connect()
    [(name, reader, path, _, _)] = connection.execute(
        _source()["discovery"]["discover_sql"].replace("{release}", RELEASE)
    ).fetchall()
    assert (name, reader) == ("renewable_projects", "sql")
    assert CSV_URL in path and "encoding = 'windows-1252-2000'" in path
    sql = path.replace(CSV_URL, str(sample)).replace("windows-1252-2000", "utf-8")
    result = connection.execute(f"SELECT * FROM ({sql}) ORDER BY ref_id")
    columns = [column[0] for column in result.description]
    return [dict(zip(columns, row)) for row in result.fetchall()]


def test_latest_is_the_newest_quarter_not_the_largest_media_id() -> None:
    release = _source()["release"]
    content = " ".join(
        f"https://assets.publishing.service.gov.uk/media/{path}"
        for path in (
            "ffffffffffffffffffffffff/REPD_Publication_Q4_2025.csv",
            f"{RELEASE}.csv",
            "eeeeeeeeeeeeeeeeeeeeeeee/REPD_Publication_Q2_2026.csv",
            "6af42ffdb83b3cae0d0a21c9/REPD_Publication_Q3_2026.xlsx",
        )
    )
    sql = release["latest"]["resolve_sql"].replace(f"read_text('{CONTENT_API}')", "(SELECT $content AS content)")
    assert duckdb.connect().execute(sql, {"content": content}).fetchall() == [(RELEASE,)]
    assert release["pinned"]["example"] == RELEASE


def test_columns_hint_lists_every_facade_column_in_order(tmp_path: Path) -> None:
    [row] = _read(tmp_path, {"Ref ID": "1"})
    assert len(row) == len(HEADER)
    assert list(row) == list(_source()["tables"][0]["columns_hint"])
    assert [column for column, value in row.items() if value is not None] == ["ref_id"]


def test_messy_cells_are_cleaned_and_cast(tmp_path: Path) -> None:
    [blank, filled] = _read(
        tmp_path,
        {"Ref ID": "1", "Installed Capacity (MWelec)": "   ", "Storage Type": " ", "Operational": "NA"},
        {
            "Ref ID": "2",
            "Site Name": "\nWalney  1 ",
            "Installed Capacity (MWelec)": " 1,200.5 ",
            "CHP Enabled": "No ",
            "No. of Turbines": "3",
            "Country": "England ",
            "X-coordinate": "130871.5102\n",
            "Offshore Wind Round": "02/01/1900",
            "Solar Site Area (sqm)": "110,000.00",
        },
    )
    assert (blank["capacity_mw"], blank["storage_type"], blank["operational"]) == (None, None, None)
    assert filled["site_name"] == "Walney 1"
    assert filled["capacity_mw"] == 1200.5
    assert filled["chp_enabled"] is False
    assert filled["turbine_count"] == 3
    assert filled["country"] == "England"
    assert filled["x_coordinate"] == 130871.5102
    assert filled["offshore_wind_round"] == "2"
    assert filled["solar_site_area_sqm"] == 110000


def test_dates_are_day_first_with_a_fallback_for_month_first_submissions(tmp_path: Path) -> None:
    [day_first, month_first] = _read(
        tmp_path,
        {"Ref ID": "1", "Planning Application Submitted": "03/07/2023", "Planning Permission  Granted": "11/08/2023"},
        {"Ref ID": "2", "Planning Application Submitted": "9/14/2026"},
    )
    assert day_first["planning_application_submitted"] == date(2023, 7, 3)
    assert day_first["planning_permission_granted"] == date(2023, 8, 11)
    assert month_first["planning_application_submitted"] == date(2026, 9, 14)
