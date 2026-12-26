from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "energinet.eds.production-consumption-settlement"
NAMESPACE = "odd.energinet.latest"
TABLE_REF = f"{NAMESPACE}.production_consumption_settlement"
DOWNLOAD_BASE = "https://api.energidataservice.dk/dataset/ProductionConsumptionSettlement/download?format=csv"
META_URL = "https://api.energidataservice.dk/meta/dataset/ProductionConsumptionSettlement"
# Native ValidateSourceControlledSql tokenizes on non-alphanumerics and rejects these.
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}
# Header exactly as Energi Data Service publishes it (dataset metadata, dbColumn order).
COLUMNS = [
    "HourUTC", "HourDK", "PriceArea",
    "CentralPowerMWh", "LocalPowerMWh", "CommercialPowerMWh", "LocalPowerSelfConMWh",
    "OffshoreWindLt100MW_MWh", "OffshoreWindGe100MW_MWh", "OnshoreWindLt50kW_MWh", "OnshoreWindGe50kW_MWh",
    "HydroPowerMWh",
    "SolarPowerLt10kW_MWh", "SolarPowerGe10Lt40kW_MWh", "SolarPowerGe40kW_MWh", "SolarPowerSelfConMWh",
    "UnknownProdMWh",
    "ExchangeNO_MWh", "ExchangeSE_MWh", "ExchangeGE_MWh", "ExchangeNL_MWh", "ExchangeGB_MWh", "ExchangeGreatBelt_MWh",
    "GrossConsumptionMWh", "GridLossTransmissionMWh", "GridLossInterconnectorsMWh", "GridLossDistributionMWh",
    "PowerToHeatMWh",
]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    (table,) = _source()["tables"]
    return table


def _discovery_row(release: str) -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"].replace("{release}", release)
    (row,) = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _select_list(sql: str) -> str:
    start = sql.index("\nSELECT ")
    return sql[start : sql.index("\nFROM ", start)]


def _after_from(sql: str) -> str:
    match = re.search(r"\n(WHERE|GROUP BY) ", sql)
    assert match is not None
    return sql[match.start() :]


def test_energinet_is_a_cc_by_yearly_release_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["license_url"] == "https://www.energidataservice.dk/terms-and-conditions"
    assert "CC BY 4.0" in source["attribution"]
    assert "Energinet" in source["attribution"]
    # The price datasets are the CC BY exclusions on Energi Data Service; say so.
    assert "excluded from CC BY" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["discovery"]["namespace"] == NAMESPACE
    assert source["release"]["pinned"] == {"duckdb_setting": "energinet_release", "example": "2024"}
    assert source["release"]["latest"]["url"] == META_URL

    table = _table()
    assert table["id"] == "production_consumption_settlement"
    assert table["ref"] == TABLE_REF
    assert table["rows_basis"] == "full"
    assert table["rows_estimate"] > 0


def test_energinet_discovery_needs_force_download_and_is_safe() -> None:
    """The API answers HEAD with 404, so ODD's own discovery / resolve connection
    must run with force_download, and the source-controlled SQL must pass the
    native validator (single statement, no blocked tokens, no semicolons in the
    nested reader SQL)."""
    source = _source()
    assert source["discovery"]["force_download"] is True

    for sql in (source["discovery"]["discover_sql"], source["release"]["latest"]["resolve_sql"]):
        assert sql.count(";") == 1
        assert not set(re.findall(r"[A-Za-z0-9_]+", sql.lower())) & BLOCKED_TOKENS

    resolve_sql = source["release"]["latest"]["resolve_sql"]
    assert f"read_json_auto('{META_URL}')" in resolve_sql
    assert "year(CAST(dataTo AS TIMESTAMP))" in resolve_sql


def test_energinet_discovery_builds_one_calendar_year_window_per_release() -> None:
    for release, next_year, in (("2024", "2025"), ("2005", "2006"), ("2026", "2027")):
        name, reader, path = _discovery_row(release)
        assert name == "production_consumption_settlement"
        assert reader == "sql"
        assert ";" not in path
        assert len(duckdb.connect().extract_statements(path)) == 1
        assert f"read_csv('{DOWNLOAD_BASE}&start={release}-01-01&end={next_year}-01-01'" in path
        assert "delim = chr(59)" in path
        assert "decimal_separator = ','" in path
        assert "header = true" in path
        # Early years have entirely empty columns that would otherwise infer as
        # VARCHAR; every energy column is pinned to DOUBLE and both hours to TIMESTAMP.
        for column in COLUMNS[3:]:
            assert f"'{column}': 'DOUBLE'" in path
        assert "'HourUTC': 'TIMESTAMP'" in path
        assert "'HourDK': 'TIMESTAMP'" in path
        assert "'PriceArea': 'VARCHAR'" in path


def test_energinet_resolve_sql_reads_the_year_of_the_newest_settled_hour(tmp_path: Path) -> None:
    source = _source()
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    fixture = tmp_path / "meta.json"
    fixture.write_text(
        '{"datasetId": 57, "datasetName": "ProductionConsumptionSettlement", '
        '"dataFrom": "2005-01-01T00:00:00", "dataTo": "2026-12-13T00:00:00", "active": true}',
        encoding="utf-8",
    )
    local_sql = resolve_sql.replace(META_URL, fixture.as_posix())
    with duckdb.connect() as connection:
        assert connection.execute(local_sql).fetchone() == ("2026",)


def test_energinet_validation_pair_pins_2024_and_downloads_whole_files_without_a_user_set() -> None:
    table = _table()
    (validation,) = table["validations"]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release"] == "2024"
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["PriceArea"]
    assert validation["limit"] == 10

    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert "INSTALL httpfs;" in direct_sql
    assert "SET force_download = true;" in direct_sql
    assert "force_download" not in odd_sql
    assert "SET VARIABLE energinet_release = '2024';" in odd_sql
    assert f"read_csv('{DOWNLOAD_BASE}&start=2024-01-01&end=2024-01-02'" in direct_sql
    assert "decimal_separator = ','" in direct_sql
    assert f"FROM {TABLE_REF}\n" in odd_sql
    assert "read_" not in odd_sql
    assert _select_list(direct_sql) == _select_list(odd_sql)
    assert _after_from(direct_sql) == _after_from(odd_sql)
    assert "WHERE HourUTC = TIMESTAMP '2024-01-01 12:00:00'" in odd_sql


def test_energinet_columns_hint_uses_published_header_names() -> None:
    """The source-contract canary checks every columns_hint key against the live
    schema, so the keys must be the exact upstream dbColumn names."""
    table = _table()
    assert list(table["columns_hint"]) == COLUMNS

    warnings = "\n".join(table["warnings"])
    assert "force_download" not in warnings
    assert "downloads the yearly window whole" in warnings
    assert "SET VARIABLE energinet_release = '2024';" in warnings
    assert 'odd.energinet."2024".production_consumption_settlement' in warnings
    assert "DK1 + DK2" in warnings
    assert "ExchangeGreatBelt_MWh" in warnings
    assert "9-15 day lag" in warnings
    assert "from 2020" in warnings
    assert "from 2021" in warnings
    assert "ember.electricity" in warnings
    assert "eia.eia930.balance" in warnings

    ask_for = "\n".join(table["ask_for"])
    assert "energinet_release" in ask_for
    assert "DK1" in ask_for and "DK2" in ask_for
