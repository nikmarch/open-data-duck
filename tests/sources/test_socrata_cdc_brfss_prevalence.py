from __future__ import annotations

from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "socrata.cdc.brfss-prevalence"
SELECTED_COLUMNS = [
    "year",
    "locationabbr",
    "locationdesc",
    "class",
    "topic",
    "question",
    "questionid",
    "response",
    "responseid",
    "break_out",
    "break_out_category",
    "sample_size",
    "data_value",
    "confidence_limit_low",
    "confidence_limit_high",
    "data_value_type",
    "data_value_footnote_symbol",
    "data_value_footnote",
    "locationid",
]
API_TEMPLATE = (
    "https://data.cdc.gov/resource/dttw-5yxu.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where={where}&$order=:id"
)
DIRECT_SAMPLE_URL = (
    "https://data.cdc.gov/resource/dttw-5yxu.csv"
    f"?$select={','.join(SELECTED_COLUMNS)}"
    "&$where=year=%272024%27%20AND%20break_out=%27Overall%27"
    "&$order=locationabbr,questionid,responseid&$limit=20000"
)
FINGERPRINT_FRAGMENTS = [
    "count(*) AS row_count",
    "count(DISTINCT locationabbr) AS locations",
    "count(DISTINCT questionid) AS questions",
    "count(*) FILTER (WHERE data_value IS NULL) AS suppressed",
    "round(sum(TRY_CAST(sample_size AS DOUBLE)), 0) AS sample_size_sum",
    "min(locationabbr) AS first_location",
    "max(locationabbr) AS last_location",
]


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_cdc_brfss_prevalence_is_a_public_domain_socrata_source() -> None:
    source = _load_source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "socrata"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["license_url"] == "https://www.cdc.gov/other/agencymaterials.html"
    assert "Behavioral Risk Factor Surveillance System" in source["authority"]
    assert "data.cdc.gov" in source["attribution"]
    assert "do not imply CDC endorsement" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["release"]["latest"]["url"] == "https://data.cdc.gov/resource/dttw-5yxu.csv"


def test_cdc_brfss_prevalence_declares_api_backed_soda_facade() -> None:
    source = _load_source()
    table = source["tables"][0]
    validation = table["validations"][0]

    assert len(source["tables"]) == 1
    assert table["id"] == "brfss_prevalence"
    assert table["ref"] == "odd.cdc.latest.brfss_prevalence"
    assert source["discovery"]["namespace"] == "odd.cdc.latest"
    assert "'open_data_api_query' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{API_TEMPLATE}' AS path" in source["discovery"]["discover_sql"]
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["row_count"]
    assert validation["limit"] == 1
    assert "LOAD httpfs;" in validation["direct_sql"]
    assert "read_csv_auto(" in validation["direct_sql"]
    assert f"'{DIRECT_SAMPLE_URL}'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert "header = true" in validation["direct_sql"]
    # The sample filter moved from the discovery URL into the validation pair's WHERE.
    assert "FROM odd.cdc.latest.brfss_prevalence\nWHERE year = 2024\n  AND break_out = 'Overall';" in validation["odd_sql"]
    for fragment in FINGERPRINT_FRAGMENTS:
        assert fragment in validation["direct_sql"], fragment
        assert fragment in validation["odd_sql"], fragment


def test_cdc_brfss_prevalence_api_block_requires_year() -> None:
    table = _load_source()["tables"][0]
    api = table["api"]

    assert api["dialect"] == "socrata"
    assert api["path"] == API_TEMPLATE
    assert api["filters"]["year"] == {"type": "integer", "required": True}
    assert [name for name, spec in api["filters"].items() if spec.get("required")] == ["year"]
    assert {spec["type"] for name, spec in api["filters"].items() if name != "year"} == {"text"}
    assert list(api["columns"]) == SELECTED_COLUMNS
    assert api["columns"]["year"] == "BIGINT"
    assert {kind for name, kind in api["columns"].items() if name != "year"} == {"VARCHAR"}
    assert table["pushed_filter"]["narrow"].startswith(table["pushed_filter"]["wide"])
    assert "questionid = '_RFSMOK3'" in table["pushed_filter"]["narrow"]
    # The upstream geolocation WKT embeds newlines, so the facade never selects it.
    assert "geolocation" not in api["path"]


def test_cdc_brfss_prevalence_discover_sql_yields_one_facade_row() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"].rstrip().rstrip(";")
    rows = duckdb.connect().execute(discover_sql).fetchall()

    assert rows == [
        (
            "brfss_prevalence",
            "open_data_api_query",
            API_TEMPLATE,
        )
    ]


def test_cdc_brfss_prevalence_columns_hint_cover_selected_columns() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == SELECTED_COLUMNS
    for column, hint in columns_hint.items():
        assert hint.strip(), column


def test_cdc_brfss_prevalence_metadata_warns_about_the_analytic_traps() -> None:
    source = _load_source()
    table = source["tables"][0]
    warnings = "\n".join(table["warnings"]).casefold()
    ask_for = "\n".join(table["ask_for"]).casefold()

    assert "3.2 million rows" in warnings
    assert "sum to about 100" in warnings
    assert "medians across states" in warnings
    assert "suppressed" in warnings
    assert "2011" in warnings
    assert "all_varchar" in warnings
    assert "geolocation" in warnings
    assert "filters sent to the api" in warnings
    assert "refuses to run without a year filter" in warnings
    assert "parameterized socrata paging" not in warnings
    assert any("row_count=9075" in warning for warning in table["warnings"])
    for questionid in ("_rfsmok3", "_bmi5cat", "diabete4", "_totinda", "_hlthpl2", "checkup1"):
        assert questionid in ask_for, questionid
    assert "response level" in ask_for
    assert "break-out category" in ask_for


def test_cdc_brfss_prevalence_shares_cdc_namespace_without_table_collision() -> None:
    registry = load_registry(REGISTRY_PATH)
    cdc_tables = [
        table["ref"]
        for source in registry["sources"]
        if source.get("discovery", {}).get("namespace") == "odd.cdc.latest"
        for table in source.get("tables", [])
    ]
    assert "odd.cdc.latest.brfss_prevalence" in cdc_tables
    assert len(cdc_tables) == len(set(cdc_tables))
