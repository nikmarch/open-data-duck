from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry
from odd.source_coverage import build_report, load_plan, registry_sources


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "ocha_cbpf.allocations-contributions"
NAMESPACE = "odd.ocha_cbpf.latest"
PROJECTS_REF = f"{NAMESPACE}.projects"
CONTRIBUTIONS_REF = f"{NAMESPACE}.contributions"
DATASET = "https://data.humdata.org/dataset/0a2bae2a-9c09-4aa8-bdf5-f66e71512cb1"
PROJECTS_URL = f"{DATASET}/resource/4f8eee3c-cea7-453d-8f46-7525f3e289d1/download/global_cbpf_project_summary.csv"
CONTRIBUTIONS_URL = f"{DATASET}/resource/16c04ace-6236-482c-af15-6a14007f5c87/download/global_cbpf_contributions.csv"
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Upstream CSV headers, in file order (the facade keeps every non-empty one).
PROJECT_COLUMNS = (
    "PooledFundName, PooledFundId, AllocationTypeId, ChfId, ChfProjectCode, ExternalProjectCode, AllocationType,"
    " AllocationYear, AllocationSourceID, AllocationSourceName, OrganizationName, OrganizationType, ProjectTitle,"
    " ProjectStartDate, ProjectEndDate, ProjectDuration, Budget, TotalDirectCost, TotalSupportCost, DateSubmitted,"
    " Men, Women, Boys, Girls, ProjectSummary, IndirectBeneficiaries, CatchmentPopulation, AllocationStrategy,"
    " HumanitarianContext, GrantRequestJustification, DescriptionOfBeneficiaries, NeedsAssessment, Activities,"
    " ImplementationPlan, Monitoring_Eval, CrossCuttingIssues, EnvironmentMarker, GenderMarker, GenderTheme,"
    " FieldSecurity, Access, ActualStartDate, ActualEndDate, ProjectStatus, ProjectStatusId, ProjectStatusCode,"
    " ProcessStatus, ProcessStatusId, PartnerCode, AllocationTypeCategoryId, AllocationTypeCategory, ApprovedDate"
)
PROJECT_OMITTED = {
    "ProjectSummary", "IndirectBeneficiaries", "CatchmentPopulation", "AllocationStrategy", "HumanitarianContext",
    "GrantRequestJustification", "DescriptionOfBeneficiaries", "NeedsAssessment", "Activities", "ImplementationPlan",
    "Monitoring_Eval", "CrossCuttingIssues", "GenderTheme", "FieldSecurity", "Access",
}
CONTRIBUTION_COLUMNS = (
    "PooledFundId, PooledFundName, PooledFundCodeAbbrv, ContributionCode, FiscalYear, DonorName, DonorCode,"
    " GMSDonorID, GMSDonorName, CountryCode, PledgeDate, PledgeAmt, PipeLineDate, PaidDate, PaidAmt, ExpectedDate,"
    " PledgeAmtLocalCurrency, PledgeAmtCurrencyExchangeRate, PaidAmtLocalCurrency, PaidAmtCurrencyExchangeRate,"
    " PledgeAmtLocal, PaidAmtLocal, IsTransfer"
)
CONTRIBUTION_OMITTED = {"ExpectedDate"}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _discovery_rows() -> dict[str, tuple[str, str]]:
    discover_sql = _source()["discovery"]["discover_sql"]
    rows = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return {name: (reader, path) for name, reader, path in rows}


def _tokens(sql: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))


def _local_facade(path: str, sample_values: str, columns: str) -> str:
    return path[: path.index("FROM read_csv(")] + f"FROM (VALUES {sample_values}) AS t({columns})"


def test_ocha_cbpf_is_a_keyless_cc_by_hdx_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "ckan"
    assert source["categories"][0] == "conflict-humanitarian"
    assert source["authority"].startswith("UN OCHA Country-Based Pooled Funds (CBPF)")
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "CC BY 4.0" in source["attribution"]
    assert "data.humdata.org/dataset/cbpf-allocations-and-contributions" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"] == "https://data.humdata.org/dataset/cbpf-allocations-and-contributions"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["projects", "contributions"]


def test_ocha_cbpf_namespace_is_unique_and_classified_global() -> None:
    registry = load_registry(REGISTRY_PATH)
    namespaces = [source.get("discovery", {}).get("namespace") for source in registry["sources"]]
    assert namespaces.count(NAMESPACE) == 1

    plan = load_plan(Path("docs/source-coverage.yml"))
    assert plan.classify["ocha_cbpf."] == "global"
    report = build_report(registry_sources(Path("registry/sources")), plan)
    assert SOURCE_ID not in report.unclassified


def test_ocha_cbpf_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert not _tokens(discover_sql) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    rows = _discovery_rows()
    assert set(rows) == {"projects", "contributions"}
    for name, url, columns, omitted in (
        ("projects", PROJECTS_URL, PROJECT_COLUMNS, PROJECT_OMITTED),
        ("contributions", CONTRIBUTIONS_URL, CONTRIBUTION_COLUMNS, CONTRIBUTION_OMITTED),
    ):
        reader, path = rows[name]
        assert reader == "sql"
        assert ";" not in path
        assert not _tokens(path) & BLOCKED_TOKENS
        # Stable HDX resource URL only, never the short-lived signed S3 redirect target.
        assert f"FROM read_csv('{url}', header = true, all_varchar = true)" in path
        assert "amazonaws" not in path
        select_list = path[: path.index("FROM read_csv(")]
        for column in columns.split(", "):
            if column in omitted:
                assert column not in select_list, column
            else:
                assert column in select_list, column


def test_ocha_cbpf_projects_facade_casts_types_and_nulls_date_sentinels() -> None:
    _, path = _discovery_rows()["projects"]
    sample = (
        "('Afghanistan', '23', '1', '213', 'AFG-14/S1/CCS/UN/213', NULL, '2014 1st Standard Allocation', '2014',"
        " '2', 'Standard', 'United Nations Office for the Coordination of Humanitarian Affairs', 'UN Agency',"
        " 'Afghanistan CHF - 2014 HFU Proposal', '2014-01-01T00:00:00', '2014-12-31T00:00:00', '12 Months',"
        " '1535993.56', '1259088.0', '176420.0', '2014-02-10T07:09:49.697', '75', '0', '0', '0',"
        " NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,"
        " 'A+: Neutral Impact on environment with mitigation or enhancement', '4- Not applicable', NULL, NULL, NULL,"
        " '2014-01-01T00:00:00', '2014-12-31T00:00:00', 'Project Closed', '249', 'PRJ_PRJ_CLS', 'Project Closure',"
        " '16', '32692.8992', '4', 'HFU Management Cost', '2017-11-30T23:02:00'),"
        " ('Ukraine', '81', '0', '34793', 'CBPF-UKR-25-S-NGO-34793', NULL, '2025 First Standard Allocation', '2025',"
        " '1', 'Standard', 'ICF Caritas Ukraine', 'National NGO', 'Multi-sectoral assistance',"
        " '0001-01-01T00:00:00', '0001-01-01T00:00:00', '9 Months', '6475506.76', '6000000.0', '475506.76',"
        " '2025-03-01T00:00:00', '1200', '1800', '900', '950',"
        " NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,"
        " NULL, '4- Likely to contribute to gender equality, including across age groups', NULL, NULL, NULL,"
        " '0001-01-01T00:00:00', '0001-01-01T00:00:00', 'Implementation & Reporting', '10163', 'PRJ_IMP_REP',"
        " 'Implementation', '3', '118250.9120', '0', NULL, '0001-01-01T00:00:00')"
    )
    local_sql = _local_facade(path, sample, PROJECT_COLUMNS)
    con = duckdb.connect()
    rows = con.execute(
        "SELECT ChfProjectCode, PooledFundId, AllocationYear, Budget, Men + Women + Boys + Girls,"
        " ProjectStartDate::VARCHAR, ActualEndDate::VARCHAR, ApprovedDate::VARCHAR, DateSubmitted::VARCHAR"
        f" FROM ({local_sql}) ORDER BY AllocationYear"
    ).fetchall()
    assert rows == [
        ("AFG-14/S1/CCS/UN/213", 23, 2014, 1535993.56, 75, "2014-01-01", "2014-12-31", "2017-11-30 23:02:00",
         "2014-02-10 07:09:49.697"),
        # GMS 0001-01-01 sentinels become NULL on every date column.
        ("CBPF-UKR-25-S-NGO-34793", 81, 2025, 6475506.76, 4850, None, None, None, "2025-03-01 00:00:00"),
    ]
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE ({local_sql})").fetchall()}
    assert not PROJECT_OMITTED & set(types)
    assert types["PooledFundId"] == "INTEGER"
    assert types["ChfId"] == "INTEGER"
    assert types["AllocationYear"] == "INTEGER"
    assert types["Budget"] == "DOUBLE"
    assert types["TotalDirectCost"] == "DOUBLE"
    assert types["PartnerCode"] == "DOUBLE"
    assert types["Men"] == "BIGINT"
    assert types["Girls"] == "BIGINT"
    assert types["ProjectStartDate"] == "DATE"
    assert types["ProjectEndDate"] == "DATE"
    assert types["ActualStartDate"] == "DATE"
    assert types["ActualEndDate"] == "DATE"
    assert types["DateSubmitted"] == "TIMESTAMP"
    assert types["ApprovedDate"] == "TIMESTAMP"
    assert types["ProjectStatusCode"] == "VARCHAR"


def test_ocha_cbpf_contributions_facade_casts_types_trims_currency_and_nulls_sentinels() -> None:
    _, path = _discovery_rows()["contributions"]
    sample = (
        "('23', 'Afghanistan', 'AFG23', 'CHF/000555/HAF10/3-2014/2517', '2014', 'Sida', '20', '22', 'Sweden', 'SE',"
        " '2014-04-22T00:00:00', '12093951.65', '0001-01-01T00:00:00', '2014-05-23T00:00:00', '11970374.6',"
        " '0001-01-01T00:00:00', 'SEK ', '6.49', 'SEK ', '6.56', '78489746.0', '78489746.0', '0'),"
        " ('15', 'Sudan', 'SUD15', 'ERF/SUHF/00001/00001/2006', '2006', 'Government of Norway', '7', '31', 'Norway',"
        " 'NO', '1900-01-01T00:00:00', '973360.66', '0001-01-01T00:00:00', '0001-01-01T00:00:00', '0.0',"
        " '0001-01-01T00:00:00', 'USD', '1.0', 'USD', '0.0', '973360.66', '0.0', '0')"
    )
    local_sql = _local_facade(path, sample, CONTRIBUTION_COLUMNS)
    con = duckdb.connect()
    rows = con.execute(
        "SELECT ContributionCode, PooledFundId, FiscalYear, PledgeAmt, PaidAmt, PledgeDate::VARCHAR,"
        " PipeLineDate::VARCHAR, PaidDate::VARCHAR, PledgeAmtLocalCurrency, PaidAmtLocalCurrency, IsTransfer"
        f" FROM ({local_sql}) ORDER BY FiscalYear"
    ).fetchall()
    assert rows == [
        # 1900-01-01 (PledgeDate) and 0001-01-01 (PipeLineDate, PaidDate) sentinels become NULL.
        ("ERF/SUHF/00001/00001/2006", 15, 2006, 973360.66, 0.0, None, None, None, "USD", "USD", 0),
        ("CHF/000555/HAF10/3-2014/2517", 23, 2014, 12093951.65, 11970374.6, "2014-04-22", None, "2014-05-23",
         "SEK", "SEK", 0),
    ]
    types = {row[0]: row[1] for row in con.execute(f"DESCRIBE ({local_sql})").fetchall()}
    assert "ExpectedDate" not in types
    assert types["PooledFundId"] == "INTEGER"
    assert types["FiscalYear"] == "INTEGER"
    assert types["DonorCode"] == "INTEGER"
    assert types["GMSDonorID"] == "INTEGER"
    assert types["PledgeDate"] == "DATE"
    assert types["PipeLineDate"] == "DATE"
    assert types["PaidDate"] == "DATE"
    assert types["PledgeAmt"] == "DOUBLE"
    assert types["PaidAmt"] == "DOUBLE"
    assert types["PledgeAmtLocal"] == "DOUBLE"
    assert types["PaidAmtCurrencyExchangeRate"] == "DOUBLE"
    assert types["IsTransfer"] == "INTEGER"


def test_ocha_cbpf_tables_have_matching_validation_pairs() -> None:
    projects, contributions = _source()["tables"]
    for table, ref, url, columns, omitted, order_by in (
        (projects, PROJECTS_REF, PROJECTS_URL, PROJECT_COLUMNS, PROJECT_OMITTED, ["Budget", "ChfProjectCode"]),
        (contributions, CONTRIBUTIONS_REF, CONTRIBUTIONS_URL, CONTRIBUTION_COLUMNS, CONTRIBUTION_OMITTED,
         ["PaidAmt", "ContributionCode"]),
    ):
        assert table["ref"] == ref
        assert table["rows_basis"] == "full"
        for column in columns.split(", "):
            assert (column in table["columns_hint"]) is (column not in omitted), column

        (validation,) = table["validations"]
        assert validation["id"] == ref
        assert validation["release"] == "latest"
        assert validation["source_release_floats"] is True
        assert validation["compare"] == "exact"
        assert validation["order_by"] == order_by
        assert validation["limit"] == 5

        direct_sql = validation["direct_sql"]
        odd_sql = validation["odd_sql"]
        assert f"read_csv('{url}', all_varchar = true)" in direct_sql
        assert f"FROM {ref}\n" in odd_sql
        assert "read_csv" not in odd_sql
        tail = lambda sql: sql[sql.index("ORDER BY") :]
        assert tail(direct_sql) == tail(odd_sql)


def test_ocha_cbpf_warnings_cover_data_quality_quirks() -> None:
    projects, contributions = _source()["tables"]
    project_warnings = "\n".join(projects["warnings"])
    assert "ChfId repeats" in project_warnings
    assert "0001-01-01" in project_warnings
    assert "not a disbursement" in project_warnings
    assert "planned direct beneficiaries" in project_warnings
    assert "narrative columns" in project_warnings
    assert "ProjectStatusCode" in project_warnings
    assert "cerf.allocations" in project_warnings and "ocha_fts.flows" in project_warnings

    contribution_warnings = "\n".join(contributions["warnings"])
    assert "0001-01-01" in contribution_warnings and "1900-01-01" in contribution_warnings
    assert "IsTransfer = 1" in contribution_warnings
    assert "multi-year pledges" in contribution_warnings
    assert "GMSDonorName" in contribution_warnings
    assert "trailing space" in contribution_warnings
