from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "insee.sirene.unite-legale"
NAMESPACE = "odd.insee_sirene.latest"
DATASET_API = (
    "https://www.data.gouv.fr/api/1/datasets/base-sirene-des-entreprises-et-de-leurs-etablissements-siren-siret/"
)
RESOURCE_PREFIX = "https://static.data.gouv.fr/resources/base-sirene-des-entreprises-et-de-leurs-etablissements-siren-siret/"
SELECTED_COLUMNS = (
    "siren, denominationUniteLegale, categorieJuridiqueUniteLegale, activitePrincipaleUniteLegale, "
    "etatAdministratifUniteLegale, dateCreationUniteLegale"
)
BLOCKED_SOURCE_SQL_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def test_sirene_unite_legale_is_open_licence_parquet_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "parquet"
    assert source["license_url"] == "https://www.etalab.gouv.fr/licence-ouverte-open-licence"
    assert "INSEE" in source["authority"]
    assert "Licence Ouverte v2.0" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["url"] == DATASET_API
    assert source["release"]["pinned"]["duckdb_setting"] == "insee_sirene_release"
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == ["unite_legale"]


def test_sirene_release_resolves_timestamped_resource_from_dataset_api() -> None:
    source = _source()
    resolve_sql = source["release"]["latest"]["resolve_sql"]
    discover_sql = source["discovery"]["discover_sql"]

    assert f"read_json_auto('{DATASET_API}')" in resolve_sql
    assert "r.title LIKE 'Sirene : Fichier StockUniteLegale -%'" in resolve_sql
    pattern = re.search(r"regexp_extract\(r\.url, '([^']+)', 1\)", resolve_sql).group(1)
    # data.gouv.fr has used both layouts; {release} must carry every path segment before the file name.
    for release in ("20261201-075253", "350182c9-148a-46e0-8389-76c2ec1374a3/20261231-080944"):
        url = f"{RESOURCE_PREFIX}{release}/stock-stockunitelegale-parquet.parquet"
        assert re.search(pattern, url).group(1) == release
    assert "'read_parquet' AS reader" in discover_sql
    assert f"'{RESOURCE_PREFIX}{{release}}/stock-stockunitelegale-parquet.parquet' AS path" in discover_sql

    # The native source-SQL validator tokenizes on non-alphanumerics, ignoring string literals.
    for sql in (resolve_sql, discover_sql):
        assert sql.strip().rstrip(";").count(";") == 0
        tokens = set(re.findall(r"[A-Za-z0-9_]+", sql.lower()))
        assert not tokens & BLOCKED_SOURCE_SQL_TOKENS


def test_sirene_unite_legale_validation_pair_matches_issue() -> None:
    table = _source()["tables"][0]
    validation = table["validations"][0]

    assert table["ref"] == f"{NAMESPACE}.unite_legale"
    assert validation["id"] == table["ref"]
    assert validation["release"] == "latest"
    assert re.fullmatch(r"(?:[0-9a-f-]{36}/)?[0-9]{8}-[0-9]{6}", validation["source_release"])
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["siren"]
    assert validation["limit"] == 5
    assert "read_parquet(getvariable('sirene_ul_url'))" in validation["direct_sql"]
    assert f"FROM {table['ref']}" in validation["odd_sql"]
    assert "read_parquet" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert SELECTED_COLUMNS in sql
        assert "WHERE siren IN ('552032534', '542051180', '552120222')" in sql
        assert "ORDER BY siren" in sql


def test_sirene_warnings_cover_size_and_partial_diffusion() -> None:
    table = _source()["tables"][0]
    warnings = "\n".join(table["warnings"]).casefold()

    assert "30 million rows" in warnings
    assert "re-identification" in warnings
    assert "insee_sirene_release" in warnings
    for column in ("siren", "statutDiffusionUniteLegale", "nicSiegeUniteLegale", "etatAdministratifUniteLegale"):
        assert column in table["columns_hint"]
