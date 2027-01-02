from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry
from odd.source_sql_policy import check_source_sql


SOURCE_ID = "worldbank.deep-trade-agreements"
NAMESPACE = "odd.worldbank_deep_trade_agreements.v2"
HORIZONTAL = (
    "https://datacatalogfiles.worldbank.org/ddh-published/0065624/2/DR0093615/"
    "DTA%201.0%20-%20Horizontal%20Content%20(v2).xlsx"
)
VERTICAL = (
    "https://datacatalogfiles.worldbank.org/ddh-published/0065624/2/DR0093616/"
    "DTA%202.0%20-%20Vertical%20Content%20(v2).xlsx"
)
TABLES = ["agreements", "country_pairs", "policy_areas", "provisions"]
TYPES = {
    "agreements": {
        "wb_id": "INTEGER", "signed_goods": "DATE", "signed_services": "DATE", "notified_goods": "DATE",
        "notified_services": "DATE", "in_force_goods": "DATE", "in_force_services": "DATE", "inactive_date": "DATE",
        "implementation_end_goods": "INTEGER", "implementation_end_services": "INTEGER", "accession": "BOOLEAN",
        "cross_regional": "BOOLEAN", "all_parties_wto_members": "BOOLEAN",
    },
    "country_pairs": {"wb_id": "INTEGER", "year": "INTEGER"},
    "policy_areas": {"wb_id": "INTEGER", "wto_plus": "BOOLEAN", "covered": "INTEGER", "enforceability": "INTEGER"},
    "provisions": {"wb_id": "INTEGER"},
}  # fmt: skip
# Words the native source SQL policy rejects, also inside string literals.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}  # fmt: skip

AGREEMENT_HEADERS = [
    "Index", "Agreement", "WB ID", "RTA ID", "Coverage", "Type", "Status", "Date of Signature (G)",
    "Date of Signature (S)", "Date of Notification (G)", "Date of Notification (S)", "Date of Entry into Force (G)",
    "Date of Entry into Force (S)", "Inactive Date", "Accession?", "RTA Composition", "Region", "Cross-regional",
    "All Parties WTO members?", "Current signatories", "Original signatories", "Specific Entry/Exit dates",
    "End of implementation period (G)", "End of implementation period (S)",
]  # fmt: skip
NAFTA = {
    "Agreement": "North American Free Trade Agreement (NAFTA)", "WB ID": "27", "RTA ID": "122", "Coverage": "Goods & Services",
    "Type": "FTA & EIA", "Status": "Inactive", "Date of Signature (G)": "33955", "Date of Signature (S)": "33955",
    "Date of Notification (G)": "34367", "Date of Notification (S)": "34759", "Date of Entry into Force (G)": "34335",
    "Date of Entry into Force (S)": "34335", "Inactive Date": "44013", "Accession?": "No", "RTA Composition": "Plurilateral",
    "Region": "North America", "Cross-regional": " No", "All Parties WTO members?": "Yes",
    "Current signatories": "Canada; Mexico; United States of America", "Original signatories": "Canada; Mexico; United States of America",
    "Specific Entry/Exit dates": "", "End of implementation period (G)": "2008", "End of implementation period (S)": "",
}  # fmt: skip
POLICY_HEADERS = ["RTAID", "WBID", "Agreement"]
WTO_PLUS_AREAS = ["FTAIndustrial", "SPS"]
WTO_X_AREAS = ["EnvironmentalLaws", "LabourMarketRegulation"]


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table(name: str) -> dict:
    return next(table for table in _source()["tables"] if table["id"] == name)


def _facade_sql() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert [(name, reader) for name, reader, _path in rows] == [(name, "sql") for name in TABLES]
    return {name: path for name, _reader, path in rows}


def _values(headers: list[str], *rows: Mapping[str, str | None]) -> str:
    """A VALUES relation with the given headers, every cell VARCHAR, standing in for read_xlsx."""
    cells = ", ".join(f'CAST(NULL AS VARCHAR) AS "{header}"' for header in headers)
    body = " UNION ALL ".join(
        "SELECT " + ", ".join(f"CAST({_literal(row.get(header))} AS VARCHAR) AS \"{header}\"" for header in headers)
        for row in rows
    )
    return f"(SELECT {cells} WHERE false UNION ALL {body})"


def _literal(value: str | None) -> str:
    return "NULL" if value is None else "'" + value.replace("'", "''") + "'"


def _facade_over(name: str, sheets: dict[str, str]) -> duckdb.DuckDBPyRelation:
    """Run one table's facade SQL with each read_xlsx(<url>, sheet = '<sheet>', ...) swapped for a fixture relation."""
    sql = _facade_sql()[name]

    def swap(match: re.Match[str]) -> str:
        sheet = match.group(2)
        assert sheet in sheets, f"{name} reads sheet {sheet!r} without a fixture"
        return sheets[sheet]

    swapped = re.sub(r"read_xlsx\('([^']+)', sheet = '([^']+)', header = true, all_varchar = true\)", swap, sql)
    assert "read_xlsx" not in swapped
    return duckdb.connect().sql(swapped)


def _agreements_sheet(*rows: dict[str, str]) -> str:
    return _values(AGREEMENT_HEADERS, *rows)


def _policy_sheet(areas: list[str], *rows: tuple[str, str, str, list[str]]) -> str:
    headers = POLICY_HEADERS + areas
    return _values(headers, *[dict(zip(headers, [rta, wb, name, *values])) for rta, wb, name, values in rows])


def _provisions_sheet(agreements: list[int], *rows: tuple[str, str, str, list[str | None]]) -> str:
    headers = ["Area", "Coding", "Provision", *[f"agree_{n}" for n in agreements]]
    return _values(headers, *[dict(zip(headers, [area, coding, text, *answers])) for area, coding, text, answers in rows])


def test_source_is_a_cc_by_world_bank_workbook_pair() -> None:
    source = _source()
    assert source["status"] == "candidate"
    assert source["categories"] == ["trade"]
    assert source["geography"] == [{"level": "global"}]
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    for part in ("Version 2, January 2024", "CC BY 4.0", "Changes:"):
        assert part in source["attribution"]
    assert source["requirements"]["duckdb_extensions"] == ["httpfs", "excel"]
    assert source["discovery"]["namespace"] == NAMESPACE
    # Range reads of the World Bank file host do not finish.
    assert source["discovery"]["force_download"] is True
    assert source["release"]["latest"]["source_release"] == "2"
    assert [table["id"] for table in source["tables"]] == ["agreements", "policy_areas", "country_pairs", "provisions"]
    for table in source["tables"]:
        assert table["ref"] == f"{NAMESPACE}.{table['id']}"
        assert table["rows_basis"] == "full"
        [validation] = table["validations"]
        assert validation["id"] == table["ref"]
        assert validation["compare"] == "exact"
        assert "SET force_download = true;" in validation["direct_sql"]
        assert f"FROM {table['ref']}\n" in validation["odd_sql"]
        assert "read_xlsx" not in validation["odd_sql"]


def test_source_sql_is_allowed_and_reads_only_the_two_workbooks() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]
    assert discover_sql.count(";") == 1
    facades = _facade_sql()
    for sql in (discover_sql, *facades.values()):
        assert not set(re.findall(r"[a-z0-9_]+", sql.lower())) & BLOCKED_TOKENS
    for name, sql in facades.items():
        assert check_source_sql(SOURCE_ID, sql) is True
        assert set(re.findall(r"read_xlsx\('([^']+)'", sql)) <= {HORIZONTAL, VERTICAL}
    assert VERTICAL in facades["provisions"] and HORIZONTAL not in facades["provisions"]
    assert facades["policy_areas"].count("read_xlsx(") == 5


def test_facade_columns_match_the_hints_and_types() -> None:
    fixtures = {
        "agreements": {"Agreements": _agreements_sheet(NAFTA)},
        "country_pairs": {
            "Bilateral Information": _values(
                ["iso1", "iso2", "rta_name", "WBID", "year", "Economy1", "Economy2", "type", "entry"],
                {"iso1": "CAN", "iso2": "USA", "rta_name": NAFTA["Agreement"], "WBID": "27", "year": "1994",
                 "Economy1": "Canada", "Economy2": "United States", "type": "FTA & EIA", "entry": "1994"},
            )
        },
        "policy_areas": {
            "Agreements": _agreements_sheet(NAFTA),
            "WTO+ AC": _policy_sheet(WTO_PLUS_AREAS, ("122", "27", NAFTA["Agreement"], ["1", "1"])),
            "WTO-X AC": _policy_sheet(WTO_X_AREAS, ("122", "27", NAFTA["Agreement"], ["1", "1"])),
            "WTO+ LE": _policy_sheet(WTO_PLUS_AREAS, ("122", "27", NAFTA["Agreement"], ["2", "2"])),
            "WTO-X LE": _policy_sheet(WTO_X_AREAS, ("122", "27", NAFTA["Agreement"], ["2", "2"])),
        },
        "provisions": {"STATA": _provisions_sheet([27], ("Environmental Laws", "Environmental Laws - prov_02", "Q", ["1"]))},
    }  # fmt: skip
    for name in TABLES:
        result = _facade_over(name, fixtures[name])
        assert result.columns == list(_table(name)["columns_hint"]), name
        for column, column_type in zip(result.columns, map(str, result.types)):
            assert column_type == TYPES[name].get(column, "VARCHAR"), (name, column)
        assert len(result.fetchall()) >= 1, name


def test_agreements_convert_excel_days_flags_and_blanks() -> None:
    services_only = NAFTA | {
        "Agreement": "European Economic Area (EEA) ", "WB ID": "283", "Coverage": "Services", "Status": "In Force",
        "Date of Signature (G)": "", "Date of Signature (S)": "33726", "Date of Entry into Force (G)": "",
        "Date of Entry into Force (S)": "34335", "Inactive Date": "", "Accession?": "Yes", "Cross-regional": " Yes",
        "All Parties WTO members?": None, "Specific Entry/Exit dates": "Croatia(01-Jul-2013 - )",
        "End of implementation period (G)": "", "End of implementation period (S)": "1994",
    }  # fmt: skip
    rows = _facade_over("agreements", {"Agreements": _agreements_sheet(NAFTA, services_only)}).project(
        "wb_id, agreement, signed_goods, signed_services, in_force_goods, inactive_date, implementation_end_goods, "
        "implementation_end_services, accession, cross_regional, all_parties_wto_members, entry_exit_dates"
    )
    assert rows.fetchall() == [
        (27, "North American Free Trade Agreement (NAFTA)", _date(1992, 12, 17), _date(1992, 12, 17), _date(1994, 1, 1),
         _date(2020, 7, 1), 2008, None, False, False, True, None),
        (283, "European Economic Area (EEA)", None, _date(1992, 5, 2), None, None, None, 1994, True, True, None,
         "Croatia(01-Jul-2013 - )"),
    ]  # fmt: skip


def test_a_text_date_fails_instead_of_becoming_null() -> None:
    broken = NAFTA | {"Date of Signature (G)": "17 Dec 1992"}
    with pytest.raises(duckdb.ConversionException):
        _facade_over("agreements", {"Agreements": _agreements_sheet(broken)}).fetchall()


def test_policy_areas_unpivot_four_sheets_and_join_on_the_wto_id() -> None:
    efta_old = NAFTA | {"Agreement": "EFTA - Türkiye", "WB ID": "23", "RTA ID": "129"}
    efta_new = NAFTA | {"Agreement": "EFTA - Türkiye", "WB ID": "393", "RTA ID": "1176"}
    # The workbook writes WBID 23 on both EFTA - Türkiye rows; only RTAID tells them apart.
    sheets = {
        "Agreements": _agreements_sheet(NAFTA, efta_old, efta_new),
        "WTO+ AC": _policy_sheet(WTO_PLUS_AREAS, ("122", "27", "NAFTA", ["1", "0"]), ("129", "23", "EFTA - Türkiye", ["1", "1"]), ("1176", "23", "EFTA - Türkiye", ["1", "0"])),
        "WTO-X AC": _policy_sheet(WTO_X_AREAS, ("122", "27", "NAFTA", ["1", "1"]), ("129", "23", "EFTA - Türkiye", ["0", "0"]), ("1176", "23", "EFTA - Türkiye", ["1", "0"])),
        "WTO+ LE": _policy_sheet(WTO_PLUS_AREAS, ("122", "27", "NAFTA", ["2", "0"]), ("129", "23", "EFTA - Türkiye", ["2", "1"]), ("1176", "23", "EFTA - Türkiye", ["2", "0"])),
        "WTO-X LE": _policy_sheet(WTO_X_AREAS, ("122", "27", "NAFTA", ["2", "2"]), ("129", "23", "EFTA - Türkiye", ["0", "0"]), ("1176", "23", "EFTA - Türkiye", ["1", "0"])),
    }  # fmt: skip
    rows = _facade_over("policy_areas", sheets).order("wb_id, rta_id, wto_plus DESC, policy_area")
    assert rows.project("wb_id, rta_id, agreement, wto_plus, policy_area, covered, enforceability").fetchall() == [
        (23, "129", "EFTA - Türkiye", True, "FTAIndustrial", 1, 2),
        (23, "129", "EFTA - Türkiye", True, "SPS", 1, 1),
        (23, "129", "EFTA - Türkiye", False, "EnvironmentalLaws", 0, 0),
        (23, "129", "EFTA - Türkiye", False, "LabourMarketRegulation", 0, 0),
        (27, "122", "North American Free Trade Agreement (NAFTA)", True, "FTAIndustrial", 1, 2),
        (27, "122", "North American Free Trade Agreement (NAFTA)", True, "SPS", 0, 0),
        (27, "122", "North American Free Trade Agreement (NAFTA)", False, "EnvironmentalLaws", 1, 2),
        (27, "122", "North American Free Trade Agreement (NAFTA)", False, "LabourMarketRegulation", 1, 2),
        (393, "1176", "EFTA - Türkiye", True, "FTAIndustrial", 1, 2),
        (393, "1176", "EFTA - Türkiye", True, "SPS", 0, 0),
        (393, "1176", "EFTA - Türkiye", False, "EnvironmentalLaws", 1, 1),
        (393, "1176", "EFTA - Türkiye", False, "LabourMarketRegulation", 0, 0),
    ]


def test_country_pairs_keep_both_directions_and_null_years() -> None:
    headers = ["iso1", "iso2", "rta_name", "WBID", "year", "Economy1", "Economy2", "type", "entry"]
    sheet = _values(
        headers,
        dict(zip(headers, ["CAN", "USA", "NAFTA", "27", "1994", "Canada", "United States", "FTA & EIA", "1994"])),
        dict(zip(headers, ["USA", "CAN", "NAFTA", "27", "1994", "United States", "Canada", "FTA & EIA", "1994"])),
        dict(zip(headers, ["ARG", "AUT", "EU - MERCOSUR Trade Agreement (EUMETA)", "397", None, "Argentina", "Austria", "FTA & EIA", None])),
    )
    rows = _facade_over("country_pairs", {"Bilateral Information": sheet}).order("iso1")
    assert rows.project("iso1, iso2, economy1, wb_id, agreement, year").fetchall() == [
        ("ARG", "AUT", "Argentina", 397, "EU - MERCOSUR Trade Agreement (EUMETA)", None),
        ("CAN", "USA", "Canada", 27, "NAFTA", 1994),
        ("USA", "CAN", "United States", 27, "NAFTA", 1994),
    ]


def test_provisions_unpivot_the_agreement_columns_and_drop_blank_cells() -> None:
    sheet = _provisions_sheet(
        [1, 27, 291, 400],
        ("Environmental Laws", "Environmental Laws - prov_02", "Does the agreement specify an objective of environmental protection?", ["0", "1", "1", ""]),
        ("Services", "Services - s_lib_app", " Positive or negative list? \n", ["", "A", "B or C", None]),
        ("Rules of Origin", "Rules of Origin - roo_cer_rec", "What is the length of the record keeping period? ", ["", "5 years", "1500", ""]),
    )  # fmt: skip
    rows = _facade_over("provisions", {"STATA": sheet}).order("code, wb_id")
    assert rows.project("area, code, question, wb_id, answer").fetchall() == [
        ("Environmental Laws", "Environmental Laws - prov_02", "Does the agreement specify an objective of environmental protection?", 1, "0"),
        ("Environmental Laws", "Environmental Laws - prov_02", "Does the agreement specify an objective of environmental protection?", 27, "1"),
        ("Environmental Laws", "Environmental Laws - prov_02", "Does the agreement specify an objective of environmental protection?", 291, "1"),
        ("Rules of Origin", "Rules of Origin - roo_cer_rec", "What is the length of the record keeping period?", 27, "5 years"),
        ("Rules of Origin", "Rules of Origin - roo_cer_rec", "What is the length of the record keeping period?", 291, "1500"),
        ("Services", "Services - s_lib_app", "Positive or negative list?", 27, "A"),
        ("Services", "Services - s_lib_app", "Positive or negative list?", 291, "B or C"),
    ]


def test_warnings_cover_the_easy_misreadings() -> None:
    agreements = "\n".join(_table("agreements")["warnings"])
    assert "January 2024" in agreements
    assert "names a bloc as one member" in agreements
    assert "wb_id 23" in agreements and "393" in agreements
    policy = "\n".join(_table("policy_areas")["warnings"])
    assert "do not sum enforceability" in policy
    assert "covered = 0 and enforceability = 2" in policy
    assert "no rows here but do in provisions" in policy
    pairs = "\n".join(_table("country_pairs")["warnings"])
    assert "both directions" in pairs and "iso1 < iso2" in pairs
    assert "Count DISTINCT (iso1, iso2)" in pairs
    assert "NAFTA rows end in 2020 and USMCA rows start in 2020" in pairs
    provisions = "\n".join(_table("provisions")["warnings"])
    assert "answer is VARCHAR" in provisions
    assert "a missing row is not a 'no'" in provisions
    assert "Filter on code, not question" in provisions
    for name in TABLES:
        assert "copy it into a local table first" in "\n".join(_table(name)["warnings"])


def _date(year: int, month: int, day: int):
    import datetime

    return datetime.date(year, month, day)
