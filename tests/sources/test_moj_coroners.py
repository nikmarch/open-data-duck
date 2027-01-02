from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

SOURCE_ID = "moj.coroners"
NAMESPACE = "odd.moj_coroners.latest"
COLLECTION_URL = "https://www.gov.uk/api/content/government/collections/coroners-and-burials-statistics"
RELEASE_URL = "https://www.gov.uk/api/content/government/statistics/coroners-statistics-{release}"
ZIP_URL = "https://example.test/media/abc/coroners-statistics-2025-csvs.zip"
# The 206 columns of the real file, with 1 in every count the facade does not read.
HEADER = (
    "Year,Coroner_area,Region,Country,Country2,PM_NIQ_M,PM_NIQ_F,PM_NIQ_T,PM_IQ_M,PM_IQ_F,PM_IQ_T,PM_PIQ_M,PM_PIQ_F,"
    "PM_PIQ_T,PM_TDR_M,PM_TDR_F,PM_TDR_T,WPM_NIQ_M,WPM_NIQ_F,WPM_NIQ_T,WPM_IQ_M,WPM_IQ_F,WPM_IQ_T,WPM_PIQ_M,WPM_PIQ_F,"
    "WPM_PIQ_T,WPM_TDR_M,WPM_TDR_F,WPM_TDR_T,TDR_NIQ_M,TDR_NIQ_F,TDR_NIQ_T,TDR_IQ_M,TDR_IQ_F,TDR_IQ_T,TDR_PIQ_M,TDR_PIQ_F,"
    "TDR_PIQ_T,TDR_TDR_M,TDR_TDR_F,TDR_TDR_T,Transferred,Sex_unknown,PM_Standard,PM_NonStandard,PM_Hist,PM_Tox,Out_Eng,"
    "Elsewhere,Custody_prison,Custody_police,Custody_imm,Custody_MHA,Custody_probation,Custody_STC,Custody_SCH,Custody_ROTL,"
    "Custody_prison7,CUSTODY_DOLS,Custody_Total,KUL_M,KUL_F,KUL_T,KL_M,KL_F,KL_T,Suicide_M,Suicide_F,Suicide_T,Abor_M,Abor_F,"
    "Abor_T,Negl_M,Negl_F,Negl_T,D_Drugs_M,D_Drugs_F,D_Drugs_T,ND_Drugs_M,ND_Drugs_F,ND_Drugs_T,DRUGS_ALC_M,DRUGS_ALC_F,"
    "DRUGS_ALC_T,COLLISION_M,COLLISION_F,COLLISION_T,WAB_M,WAB_F,WAB_T,IND_M,IND_F,IND_T,DBMIS_M,DBMIS_F,DBMIS_T,Still_M,"
    "Still_F,Still_T,DBNC_M,DBNC_F,DBNC_T,Open_M,Open_F,Open_T,Dis_M,Dis_F,Dis_T,Unclass_M,Unclass_F,Unclass_T,"
    "Total_Verdicts_M,Total_Verdicts_F,Total_Verdicts_T,Age_0_1_years,Age_1_14_years,Age_15_24_years,Age_25_44_years,"
    "Age_45_64_years,Age_over65_years,Age_not_known,Murder_T,Manslaughter_T,Infanticide_T,RTA_T,Aid_suicide_T,"
    "Corp_Manslaughter_T,Other_Charges_T,Disaster_T,All_Charges_T,Inq_with_juries,Inq_without_juries,Inq_Total,Inq_held_HC,"
    "Inq_quashed_HC,Inq_Total_treasure_tr,TA96_Finds,TA96_Inq,TA96_Verdicts,Exhumations,Cases_NIQ_1_week_or_less,"
    "Cases_NIQ_up_to_1_month,Cases_NIQ_over_1_month,Cases_NIQ_certs_total,Cases_NIQ_no_certs_total,Cases_IQ_1_week_or_less,"
    "Cases_IQ_up_to_1_month,Cases_IQ_over_1_month,Cases_IQ_certs_total_EW,Cases_IQ_certs_total_AB,Cases_PIQ_1_week_or_less,"
    "Cases_PIQ_up_to_1_month,Cases_PIQ_over_1_month,Cases_PIQ_certs_total,Cases_PIQ_no_certs_total,Cases_1_month_or_less_EW,"
    "Cases_1_to_3_months_EW,Cases_3_to_6_months_EW,Cases_6_to_12_months_EW,Cases_over_12_months_EW,Cases_Total_EW,"
    "Cases_Total_AB,Cases_Total,Inq_op_6_months_or_less_EW,Inq_op_6_to_12_months_EW,Inq_op_1_to_2_years_EW,"
    "Inq_op_over_2_years_EW,Inq_op_Total_EW,Inq_op_6_months_or_less_AB,Inq_op_6_to_12_months_AB,Inq_op_1_to_2_years_AB,"
    "Inq_op_over_2_years_AB,Inq_op_Total_AB,Inq_op_Total,WPM_NIQ_TDR,WPM_TDR_TDR,TDR_NIQ_TDR,TDR_TDR_TDR,Grouped_Verdicts_M,"
    "Grouped_Verdicts_F,Grouped_Verdicts_T,Inq_op_6_months_or_less_T,Inq_op_6_to_12_months_T,Inq_op_1_to_2_years_T,"
    "Inq_op_over_2_years_T,PM_less_inv,PM_less_invasive_only,PM_HO_forensic_pathologist,PM_defence_lawyer_request,Murder_S"
    "uspended_T,Manslaughter_Suspended_T,Infanticide_Suspended_T,RTA_Suspended_T,Aid_suicide_Suspended_T,"
    "Corp_Manslaughter_Suspended_T,Other_Charges_Suspended_T,Inquiry_Suspended_IA2005_T,General_Power_Suspended_T,"
    "All_Charges_Suspended_T,PFD_reports,Discontinued_with_PM,Discontinued_without_PM,Inq_writing,Inq_r23,"
    "Cases_12_to_24_months_EW,Cases_over_24_months_EW"
).split(",")
# Source column -> value, for the columns the facade reads. Everything else is 1.
ROWS = [
    # A 2025 row with every measure collected.
    {"Year": "2025", "Coroner_area": "Kent and Medway", "Region": "South East", "Country": "England",
     "TDR_TDR_TDR": "4897", "TDR_TDR_M": "2900", "TDR_TDR_F": "1990", "PM_TDR_T": "2500", "TDR_IQ_T": "1200",
     "Inq_with_juries": "20", "Total_Verdicts_T": "1300", "DBNC_T": "100", "DBMIS_T": "300", "Suicide_T": "150",
     "DRUGS_ALC_T": "140", "D_Drugs_T": "0", "ND_Drugs_T": "0", "COLLISION_T": "30", "IND_T": "60", "KUL_T": "5",
     "KL_T": "1", "Negl_T": "2", "Still_T": "0", "Open_T": "40", "Unclass_T": "470", "Abor_T": "0", "WAB_T": "1",
     "Dis_T": "1", "Custody_Total": "15", "CUSTODY_DOLS": "0", "Custody_prison": "9", "Inq_op_Total": "700",
     "PFD_reports": "12", "TA96_Finds": "90"},
    # A 2013 row: capitals with a double space, old drug categories, no PFD reports yet, region spelt differently.
    {"Year": "2013", "Coroner_area": "EAST RIDING  AND HULL", "Region": "Yorkshire and Humber", "Country": "England",
     "TDR_TDR_TDR": "3000", "TDR_TDR_M": "1600", "TDR_TDR_F": "1399", "PM_TDR_T": "1500", "TDR_IQ_T": "600",
     "Inq_with_juries": "8", "Total_Verdicts_T": "620", "DBNC_T": "90", "DBMIS_T": "150", "Suicide_T": "70",
     "DRUGS_ALC_T": "0", "D_Drugs_T": "12", "ND_Drugs_T": "9", "COLLISION_T": "0", "IND_T": "40", "KUL_T": "2",
     "KL_T": "0", "Negl_T": "1", "Still_T": "1", "Open_T": "30", "Unclass_T": "200", "Abor_T": "0", "WAB_T": "0",
     "Dis_T": "0", "Custody_Total": "4", "CUSTODY_DOLS": "0", "Custody_prison": "3", "Inq_op_Total": "250",
     "PFD_reports": "0", "TA96_Finds": "20"},
    # A 1995 row: nothing of the later series collected, and the one area without a region.
    {"Year": "1995", "Coroner_area": "The Queen's Household", "Region": "-", "Country": "-",
     "TDR_TDR_TDR": "0", "TDR_TDR_M": "0", "TDR_TDR_F": "0", "PM_TDR_T": "0", "TDR_IQ_T": "0",
     "Inq_with_juries": "0", "Total_Verdicts_T": "0", "DBNC_T": "0", "DBMIS_T": "0", "Suicide_T": "0",
     "DRUGS_ALC_T": "0", "D_Drugs_T": "0", "ND_Drugs_T": "0", "COLLISION_T": "0", "IND_T": "0", "KUL_T": "0",
     "KL_T": "0", "Negl_T": "0", "Still_T": "0", "Open_T": "0", "Unclass_T": "0", "Abor_T": "0", "WAB_T": "0",
     "Dis_T": "0", "Custody_Total": "0", "CUSTODY_DOLS": "0", "Custody_prison": "0", "Inq_op_Total": "0",
     "PFD_reports": "0", "TA96_Finds": "0"},
]
MAP_CSV = "Code,Coroner area,Map 1: Postmortem held as a proportion of deaths reported\r\n1001,South Wales Central,42.93%\r\n"
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
}  # fmt: skip


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _path(tmp_path: Path) -> str:
    fixture = tmp_path / "release.json"
    attachments = [
        {"title": "Coroners statistics 2025: England and Wales (statistical tables)", "url": "https://example.test/media/abb/Tables.ods"},
        {"title": "Coroners statistics 2025: England and Wales (CSV zip)", "url": ZIP_URL},
    ]
    fixture.write_text(json.dumps({"details": {"attachments": attachments}}), encoding="utf-8")
    sql = _source()["discovery"]["discover_sql"]
    assert sql.count(RELEASE_URL) == 1
    rows = duckdb.connect().execute(sql.replace(RELEASE_URL, str(fixture))).fetchall()
    assert [row[:2] for row in rows] == [("by_area", "sql")]
    return rows[0][2]


def _wide_csv() -> str:
    lines = [",".join(HEADER)]
    for row in ROWS:
        lines.append(",".join(row.get(column, "1") for column in HEADER))
    return "\r\n".join(lines) + "\r\n"


def _read(tmp_path: Path) -> list[tuple]:
    """Run the facade SQL on a folder that stands in for the ZIP."""
    archive = tmp_path / "archive" / "coroners-statistics-2025-csvs"
    archive.mkdir(parents=True)
    (archive / "coroners-statistics-2025-csv-inc-less-inv.csv").write_text(_wide_csv(), encoding="utf-8", newline="")
    (archive / "coroners-statistics-2025-map-csv.csv").write_text(MAP_CSV, encoding="utf-8", newline="")
    (archive / "Coroners statistics CSV metadata 2025.pdf").write_bytes(b"%PDF-1.4 not a csv")
    path = _path(tmp_path)
    glob = f"zip://{ZIP_URL}/*/*inc-less-inv.csv"
    assert path.count(glob) == 1
    result = duckdb.connect().execute(path.replace(glob, f"{archive.parent}/*/*inc-less-inv.csv"))
    assert [column[0] for column in result.description] == list(_table()["columns_hint"])
    return sorted(result.fetchall())


def test_source_metadata() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["crime-justice", "health"]
    assert [area["code"] for area in source["geography"]] == ["GB-ENG", "GB-WLS"]
    for part in ("Ministry of Justice", "Open Government Licence v3.0", "Changes:"):
        assert part in source["attribution"]
    assert "open-government-licence/version/3" in source["license_url"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", {"name": "zipfs", "repository": "community"}]
    assert source["discovery"]["namespace"] == NAMESPACE


def test_validation_pair_uses_facade() -> None:
    table = _table()
    [validation] = table["validations"]
    assert table["id"] == "by_area"
    assert table["ref"] == validation["id"] == f"{NAMESPACE}.by_area"
    assert validation["compare"] == "exact"
    # The ZIP address changes every year, so the control looks it up too.
    assert COLLECTION_URL in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]


def test_latest_is_the_newest_year(tmp_path: Path) -> None:
    pages = [f"/government/statistics/coroners-statistics-{year}" for year in (2019, 2025, 2024, 2013)]
    # Pages without a year are older releases and a guide; they must not win.
    pages += ["/government/statistics/coroners-statistics", "/government/statistics/coroners-statistics-ns",
              "/government/statistics/guide-to-civil-and-administrative-justice-statistics"]
    fixture = tmp_path / "collection.json"
    fixture.write_text(json.dumps({"links": {"documents": [{"base_path": page} for page in pages]}}), encoding="utf-8")
    release = _source()["release"]
    sql = release["latest"]["resolve_sql"]
    assert sql.count(COLLECTION_URL) == 1
    assert duckdb.connect().execute(sql.replace(COLLECTION_URL, str(fixture))).fetchall() == [("2025",)]
    assert release["pinned"] == {"duckdb_setting": "moj_coroners_release", "example": "2025"}


def test_source_sql_is_allowed(tmp_path: Path) -> None:
    source = _source()
    path = _path(tmp_path)
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
    assert ";" not in path
    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"], path):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS


def test_facade_reads_the_wide_csv_only(tmp_path: Path) -> None:
    rows = _read(tmp_path)
    assert [row[:4] for row in rows] == [
        (1995, "The Queen's Household", None, None),
        (2013, "East Riding and Hull", "Yorkshire and the Humber", "England"),
        (2025, "Kent and Medway", "South East", "England"),
    ]
    columns = list(_table()["columns_hint"])
    by_year = {row[0]: dict(zip(columns, row)) for row in rows}
    kent = by_year[2025]
    assert kent["deaths_reported"] == 4897 and kent["post_mortems"] == 2500 and kent["inquests_opened"] == 1200
    assert kent["suicide"] == 150 and kent["drugs_alcohol"] == 140 and kent["road_traffic_collision"] == 30
    assert kent["drug_dependence"] is None and kent["non_dependent_drugs"] is None
    assert kent["other_conclusions"] == 2 and kent["unclassified"] == 470
    assert kent["deaths_in_state_detention"] == 15 and kent["deaths_in_prison"] == 9 and kent["deaths_under_dols"] == 0
    assert kent["inquests_open_at_year_end"] == 700 and kent["pfd_reports"] == 12 and kent["treasure_finds"] == 90
    hull = by_year[2013]
    assert hull["drug_dependence"] == 12 and hull["non_dependent_drugs"] == 9
    assert hull["drugs_alcohol"] is None and hull["road_traffic_collision"] is None and hull["pfd_reports"] is None
    assert hull["deaths_in_state_detention"] == 4 and hull["inquests_open_at_year_end"] == 250
    household = by_year[1995]
    # Zero means not collected in 1995, so the later series are NULL; the real counts stay zero.
    assert household["deaths_reported"] == 0 and household["suicide"] == 0
    for column in ("drugs_alcohol", "road_traffic_collision", "deaths_in_state_detention", "deaths_under_dols",
                   "deaths_in_prison", "inquests_open_at_year_end", "pfd_reports", "treasure_finds"):
        assert household[column] is None, column
    assert household["drug_dependence"] == 0


def test_warnings_cover_pitfalls() -> None:
    table = _table()
    warnings = " ".join(table["warnings"])
    for part in (
        "year the coroner acted",
        "Medical Examiner",
        "Drug deaths change category in 2014",
        "Subtract deaths_under_dols",
        "NULL, not zero",
        "Names are not a stable key",
        "Blackburn, Hyndburn and Ribble Valley",
        "Unclassified is not a residual",
        "SET VARIABLE moj_coroners_release = '2025'",
    ):
        assert part in warnings
    assert set(table["columns_hint"]) >= {"deaths_reported", "suicide", "drugs_alcohol", "pfd_reports", "unclassified"}
