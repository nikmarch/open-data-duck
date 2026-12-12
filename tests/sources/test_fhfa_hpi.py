from __future__ import annotations

import json
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
MASTER_URL = "https://www.fhfa.gov/hpi/download/monthly/hpi_master.csv"
SELECTED_COLUMNS = [
    "hpi_type",
    "hpi_flavor",
    "frequency",
    "level",
    "place_name",
    "place_id",
    "yr",
    "period",
    "index_nsa",
    "index_sa",
]
ALL_COLUMNS = SELECTED_COLUMNS + ["rstderr", "note"]
SERIES_FILTER = (
    "WHERE hpi_type = 'traditional' AND hpi_flavor = 'purchase-only' AND frequency = 'quarterly'\n"
    "  AND level = 'State' AND place_id = 'AK' AND yr = 2025"
)


def _load_source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == "fhfa.hpi")


def test_fhfa_hpi_declares_master_csv_facade() -> None:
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
    assert source["license_url"] == "https://catalog.data.gov/dataset/fhfa-house-price-index"
    assert "registered trademarks" in source["attribution"]
    assert source["release"]["latest"]["method"] == "static-master-csv"
    assert source["release"]["latest"]["url"] == MASTER_URL
    assert "resolve_sql" not in source["release"]["latest"]
    assert source["discovery"]["namespace"] == "odd.fhfa_hpi.latest"
    assert "'read_csv' AS reader" in source["discovery"]["discover_sql"]
    assert f"'{MASTER_URL}' AS path" in source["discovery"]["discover_sql"]
    assert len(source["tables"]) == 1
    assert table["id"] == "hpi_master"
    assert table["ref"] == "odd.fhfa_hpi.latest.hpi_master"
    assert any(item.startswith("index flavor") for item in table["ask_for"])
    assert any(item.startswith("geography level and place_id") for item in table["ask_for"])
    assert any(warning.startswith("Always filter on hpi_type, hpi_flavor, frequency") for warning in table["warnings"])
    assert any("not dollar prices and not inflation-adjusted" in warning for warning in table["warnings"])
    assert any("revises the whole back history" in warning for warning in table["warnings"])
    assert any("187,213 rows" in warning for warning in table["warnings"])
    assert any("CC0 1.0" in warning for warning in table["warnings"])
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["yr", "period"]
    assert validation["limit"] == 5
    assert f"read_csv('{MASTER_URL}', header = true)" in validation["direct_sql"]
    assert "FROM odd.fhfa_hpi.latest.hpi_master" in validation["odd_sql"]
    assert "read_csv(" not in validation["odd_sql"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert ", ".join(SELECTED_COLUMNS) in sql
        assert SERIES_FILTER in sql
        assert "ORDER BY yr, period" in sql
        assert "LIMIT 5" in sql
    for fragment in [
        "house price index",
        "purchase-only",
        "all-transactions",
        "expanded-data",
        "seasonally",
        "base period = 100",
        "cbsa",
    ]:
        assert fragment in metadata


def test_fhfa_hpi_reader_options_are_valid_json() -> None:
    source = _load_source()
    discover_sql = source["discovery"]["discover_sql"]
    start = discover_sql.index("'{") + 1
    end = discover_sql.index("}'", start) + 1
    options = json.loads(discover_sql[start:end])
    assert options == {"header": True}


def test_fhfa_hpi_columns_hint_cover_every_master_column() -> None:
    source = _load_source()
    columns_hint = source["tables"][0]["columns_hint"]
    assert list(columns_hint) == ALL_COLUMNS
    assert "TRY_CAST(rstderr AS DOUBLE)" in columns_hint["rstderr"]
    assert "NULL" in columns_hint["index_sa"]
    assert "text" in columns_hint["place_id"]


def test_fhfa_hpi_warnings_are_not_split_on_commas() -> None:
    source = _load_source()
    table = source["tables"][0]
    assert len(table["warnings"]) == 7
    assert len(table["ask_for"]) == 6
    for item in table["warnings"] + table["ask_for"]:
        assert isinstance(item, str)
        # A YAML inline-list split leaves bare column-name fragments behind.
        assert item not in {"hpi_flavor", "frequency", "and level or place_id together", "all-transactions"}, item
    for warning in table["warnings"]:
        assert len(warning) > 60, warning
