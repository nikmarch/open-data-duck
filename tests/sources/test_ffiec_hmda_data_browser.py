from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SAMPLE_URL = "https://ffiec.cfpb.gov/v2/data-browser-api/view/csv?states=WY&years=2023&actions_taken=1&loan_purposes=1"
SELECTED_COLUMNS = [
    "activity_year",
    "lei",
    "state_code",
    "county_code",
    "census_tract",
    "action_taken",
    "loan_type",
    "loan_purpose",
    "loan_amount",
    "interest_rate",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "ffiec.hmda.data-browser")


def test_ffiec_hmda_declares_bounded_csv_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            validation["direct_sql"],
            validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://ffiec.cfpb.gov/documentation/"
    # The scout noted a `.cpfb.` hostname typo fails DNS; guard against it anywhere in the source.
    assert "ffiec.cpfb.gov" not in json.dumps(source)
    assert source["release"]["latest"]["method"] == "static-data-browser-api-csv-sample"
    assert source["release"]["latest"]["url"] == SAMPLE_URL
    assert source["discovery"]["namespace"] == "odd.ffiec_hmda.latest"
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{SAMPLE_URL}' AS path" in source["discovery"]["discover_sql"]
    assert table["id"] == "lar"
    assert table["ref"] == "odd.ffiec_hmda.latest.lar"
    assert any("activity year" in item for item in table["ask_for"])
    assert any("6,348 rows" in warning for warning in table["warnings"])
    assert any("nationwide" in warning for warning in table["warnings"])
    assert any("NA or Exempt" in warning for warning in table["warnings"])
    assert any("hyphens" in warning for warning in table["warnings"])
    assert table["columns_hint"]["loan_amount"].startswith("Loan amount in U.S. dollars")
    assert validation["id"] == table["ref"]
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["lei", "census_tract", "loan_amount"]
    assert validation["limit"] == 5
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{SAMPLE_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert "FROM odd.ffiec_hmda.latest.lar" in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert "ORDER BY lei, census_tract, loan_amount" in sql
    for fragment in [
        "hmda",
        "loan/application register",
        "census_tract",
        "action_taken",
        "regulation c",
    ]:
        assert fragment in metadata


def test_ffiec_hmda_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True, "all_varchar": True}


def test_ffiec_hmda_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    for column in SELECTED_COLUMNS:
        assert column in columns_hint
    for hyphenated in ["derived_msa-md", "denial_reason-1"]:
        assert hyphenated in columns_hint
        assert "double-quoted" in columns_hint[hyphenated]
