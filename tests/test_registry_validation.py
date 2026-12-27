from __future__ import annotations

import copy
from pathlib import Path
import argparse
import importlib
import re

import pytest
import yaml

from odd.arcgis import plan_offset_pages
from odd.cli import build_parser, main
from odd.registry import (
    find_source,
    load_registry,
    load_sources,
    render_ai_catalog_json,
    render_index_json,
    render_index_markdown,
    render_index_text,
    render_source_detail,
    render_source_sql,
    search_sources,
    validate_registry,
    write_index_artifacts,
)




def split_odd_reference(value: str) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    quoted = False
    index = 0
    while index < len(value):
        char = value[index]
        if char == '"':
            if quoted and index + 1 < len(value) and value[index + 1] == '"':
                current.append('"')
                index += 2
                continue
            quoted = not quoted
            index += 1
            continue
        if char == "." and not quoted:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
        index += 1
    if quoted:
        return []
    parts.append("".join(current))
    return parts


def valid_odd_reference(value: str) -> bool:
    parts = split_odd_reference(value)
    return (
        len(parts) == 4
        and parts[0] == "odd"
        and re.fullmatch(r"[a-z0-9_]+", parts[1]) is not None
        and re.fullmatch(r"[a-z0-9_]+", parts[3]) is not None
        and bool(parts[2])
    )


VALID_REGISTRY = {
    "sources": [
        {
            "id": "example.source",
            "name": "Example source",
            "status": "candidate",
            "source_type": "parquet",
            "categories": ["science-culture"],
            "geography": [{"level": "global"}],
            "authority": "Example Authority",
            "license_url": "https://example.com/license",
            "attribution": "Credit Example Authority.",
            "requirements": {"duckdb_extensions": ["httpfs"]},
            "discovery": {
                "namespace": "odd.example.latest",
                "discover_sql": "SELECT 'rows' AS name, 'read_parquet' AS reader, 'https://example.com/data.parquet' AS path",
            },
            "tables": [
                {
                    "id": "rows",
                    "ref": "odd.example.latest.rows",
                    "description": "Example rows. One row per fixture record.",
                    "columns_hint": {"id": "Stable fixture row id."},
                    "ask_for": ["limit"],
                    "warnings": ["Fixture only."],
                    "schema_org": {
                        "@type": "Dataset",
                        "spatialCoverage": "fixture space",
                        "temporalCoverage": "2026",
                        "variableMeasured": [{"@type": "PropertyValue", "name": "fixture value", "unitText": "count"}],
                        "measurementTechnique": "fixture generation",
                    },
                    "ai_capabilities": {
                        "grain": "one fixture row",
                        "geography_level": "none",
                        "join_keys": [{"field": "id", "description": "Fixture row id."}],
                        "time": {"field": "created_at", "grain": "instant"},
                        "metrics": [{"name": "fixture value", "field": "id", "unit": "count"}],
                        "dimensions": [{"name": "fixture id", "field": "id"}],
                        "safe_operations": ["rank", "compare"],
                        "caveats": ["Fixture only."],
                        "example_questions": ["Which fixture rows exist?"],
                        "missing_for_questions": [
                            {
                                "question": "Can fixtures explain production data?",
                                "missing_source_families": ["production source"],
                                "missing_metrics": ["production metric"],
                            }
                        ],
                    },
                    "validations": [
                        {
                            "id": "odd.example.latest.rows",
                            "description": "Compare the ODD facade against the direct reader.",
                            "release": "latest",
                            "source_release": "2026-01",
                            "direct_sql": "SELECT id FROM read_parquet('https://example.com/data.parquet') ORDER BY id LIMIT 5;",
                            "odd_sql": "SELECT id FROM odd.example.latest.rows ORDER BY id LIMIT 5;",
                            "compare": "exact",
                            "order_by": ["id"],
                            "limit": 5,
                        }
                    ],
                }
            ],
        }
    ]
}


MINIMAL_REGISTRY = {
    "sources": [
        {
            "id": "minimal.source",
            "name": "Minimal source",
            "status": "candidate",
            "source_type": "parquet",
            "categories": ["science-culture"],
            "geography": [{"level": "global"}],
            "authority": "Minimal Authority",
            "license_url": "https://example.com/license",
            "attribution": "Credit Minimal Authority.",
            "discovery": {
                "namespace": "odd.minimal.latest",
                "discover_sql": "SELECT 'rows' AS name, 'read_parquet' AS reader, 'https://example.com/data.parquet' AS path",
            },
            "tables": [
                {
                    "id": "rows",
                    "ref": "odd.minimal.latest.rows",
                    "description": "Minimal rows.",
                    "validations": [
                        {
                            "id": "odd.minimal.latest.rows",
                            "direct_sql": "SELECT id FROM read_parquet('https://example.com/data.parquet') ORDER BY id LIMIT 5;",
                            "odd_sql": "SELECT id FROM odd.minimal.latest.rows ORDER BY id LIMIT 5;",
                        }
                    ],
                }
            ],
        }
    ]
}


def write_registry(tmp_path: Path, registry: dict) -> tuple[Path, Path]:
    registry_path = tmp_path / "sources.yml"
    schema_path = tmp_path / "source.schema.json"
    registry_path.write_text(yaml.safe_dump(registry), encoding="utf-8")
    schema_path.write_text(Path("schema/source.schema.json").read_text(encoding="utf-8"), encoding="utf-8")
    return registry_path, schema_path


def load_project_registry() -> dict:
    return load_registry(Path("registry/sources.yml"))


def all_validation_sql(source: dict) -> str:
    return "\n".join(
        f"{validation.get('direct_sql', '')}\n{validation.get('odd_sql', '')}"
        for table in source.get("tables", [])
        for validation in table.get("validations", [])
    ).casefold()


def test_validate_registry_accepts_valid_source(tmp_path: Path) -> None:
    registry_path, schema_path = write_registry(tmp_path, VALID_REGISTRY)

    assert validate_registry(registry_path, schema_path) == []


def test_validate_registry_accepts_minimal_validation_pair_source(tmp_path: Path) -> None:
    registry_path, schema_path = write_registry(tmp_path, MINIMAL_REGISTRY)

    assert validate_registry(registry_path, schema_path) == []
    source = find_source(registry_path, "minimal.source")
    assert source is not None
    assert source.requirements == {}


def test_schema_source_required_fields_are_small_core_without_duckdb() -> None:
    schema = yaml.safe_load(Path("schema/source.schema.json").read_text(encoding="utf-8"))

    assert schema["$defs"]["source"]["required"] == [
        "id",
        "name",
        "status",
        "source_type",
        "categories",
        "geography",
        "authority",
        "license_url",
        "attribution",
        "tables",
    ]
    assert "duckdb" not in schema["$defs"]["source"]["properties"]
    assert "auth" in schema["$defs"]["source"]["properties"]
    assert "description" not in schema["$defs"]["source"]["properties"]
    assert "validations" not in schema["$defs"]["source"]["properties"]
    validation_properties = schema["$defs"]["validation"]["properties"]
    assert validation_properties["source_release"]["type"] == "string"
    assert validation_properties["source_release_floats"]["type"] == "boolean"
    assert "validations" in schema["$defs"]["table"]["properties"]
    assert "schema_org" in schema["$defs"]["table"]["properties"]
    assert "ai_capabilities" in schema["$defs"]["table"]["properties"]
    assert schema["$defs"]["ai_capabilities"]["required"] == ["grain", "safe_operations", "example_questions"]
    assert schema["$defs"]["validation"]["required"] == ["id", "direct_sql", "odd_sql"]
    assert schema["$defs"]["source"]["additionalProperties"] is False


def test_validate_registry_accepts_api_key_auth_source(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    source = registry["sources"][0]
    source["auth"] = {
        "type": "api_key",
        "required": True,
        "duckdb_setting": "example_api_key",
        "env_var": "EXAMPLE_API_KEY",
        "placeholder": "{api_key}",
        "query_parameter": "api_key",
        "url": "https://example.com/api-key",
        "custom_user_agent": "open-data-duck/dev",
    }
    source["discovery"] = {
        "namespace": "odd.example.latest",
        "discover_sql": "SELECT 'rows' AS name, 'read_json' AS reader, 'https://example.com/api?api_key={api_key}' AS path",
    }
    registry_path, schema_path = write_registry(tmp_path, registry)

    assert validate_registry(registry_path, schema_path) == []
    source_obj = find_source(registry_path, "example.source")
    assert source_obj is not None
    rendered = render_source_detail(source_obj)
    assert "Auth: api_key" in rendered
    assert "SET example_api_key = '<secret>';" in rendered
    assert "Key URL: https://example.com/api-key" in rendered


def test_validate_registry_rejects_incomplete_api_key_auth(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["auth"] = {"type": "api_key", "placeholder": "{api_key}"}
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("auth.duckdb_setting" in error.path for error in errors)
    assert any("auth.env_var" in error.path for error in errors)
    assert any("auth.query_parameter" in error.path for error in errors)


def test_validate_registry_accepts_http_identify_source(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["http"] = {"identify": True, "scopes": ["https://data.cms.gov/"]}
    registry_path, schema_path = write_registry(tmp_path, registry)

    assert validate_registry(registry_path, schema_path) == []
    source_obj = find_source(registry_path, "example.source")
    assert source_obj is not None
    assert source_obj.http == {"identify": True, "scopes": ["https://data.cms.gov/"]}
    assert source_obj.to_ai_dict()["http"] == {"identify": True, "scopes": ["https://data.cms.gov/"]}


@pytest.mark.parametrize(
    "http",
    [
        {"identify": False, "scopes": ["https://data.cms.gov/"]},
        {"identify": True},
        {"identify": True, "scopes": []},
        {"identify": True, "scopes": ["http://data.cms.gov/"]},
        {"identify": True, "scopes": ["https://data.cms.gov"]},
        {"identify": True, "scopes": ["https://data.cms.gov/provider-data/"]},
        {"identify": True, "scopes": ["https://user:pw@data.cms.gov/"]},
        {"identify": True, "scopes": ["https://data.cms.gov/"], "user_agent": "curl/8.0"},
        {"identify": True, "scopes": ["https://data.cms.gov/"], "headers": {"User-Agent": "curl/8.0"}},
    ],
)
def test_validate_registry_rejects_unsafe_http_identity(tmp_path: Path, http: dict) -> None:
    """Sources may only opt in to ODD's own User-Agent for whole https hosts; no custom strings or headers."""
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["http"] = http
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert errors, http
    assert any(".http" in error.path for error in errors), [error.path for error in errors]


def test_http_identity_fixture_source_is_embedded_for_native_tests() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "aaa.open-data-duck-http-identity-fixture")

    assert source["http"] == {"identify": True, "scopes": ["https://http-identity-fixture.invalid/"]}
    assert source["tables"][0]["ref"] == "odd.http_identity_fixture.latest.identified_numbers"


def test_validate_registry_accepts_expiring_discovery_with_force_download(tmp_path: Path) -> None:
    """Sources behind a GET-only signer that hands out short-lived URLs (FBI CDE) declare a
    discovery cache TTL and ask ODD to run discovery with force_download on its own connection."""
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["discovery"]["cache_ttl_seconds"] = 600
    registry["sources"][0]["discovery"]["force_download"] = True
    registry_path, schema_path = write_registry(tmp_path, registry)

    assert validate_registry(registry_path, schema_path) == []
    source_obj = find_source(registry_path, "example.source")
    assert source_obj is not None
    assert source_obj.discovery["cache_ttl_seconds"] == 600
    assert source_obj.discovery["force_download"] is True


@pytest.mark.parametrize(
    "discovery_extra",
    [
        {"cache_ttl_seconds": 0},
        {"cache_ttl_seconds": -1},
        {"cache_ttl_seconds": 86401},
        {"cache_ttl_seconds": "600"},
        {"cache_ttl_seconds": True},
        {"force_download": False},
        {"force_download": "true"},
        {"http_head": False},
    ],
)
def test_validate_registry_rejects_unsafe_discovery_options(tmp_path: Path, discovery_extra: dict) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["discovery"].update(discovery_extra)
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert errors, discovery_extra
    assert any(".discovery" in error.path for error in errors), [error.path for error in errors]


@pytest.mark.parametrize("legacy_field", ["duckdb", "description", "homepage", "tags", "topics", "coverage", "cadence", "ai"])
def test_validate_registry_rejects_legacy_source_junk_drawer_fields(tmp_path: Path, legacy_field: str) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0][legacy_field] = {} if legacy_field in {"duckdb", "coverage", "ai"} else "legacy"
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any(legacy_field in error.message for error in errors)


def test_validate_registry_rejects_source_level_validations(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    source = registry["sources"][0]
    source["validations"] = [source["tables"][0]["validations"][0].copy()]
    source["tables"][0].pop("validations")
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("validations" in error.path or "validations" in error.message for error in errors)


def test_validate_registry_accepts_metadata_only_status_for_non_queryable_cards(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(MINIMAL_REGISTRY))
    source = registry["sources"][0]
    source["status"] = "metadata-only"
    source.pop("discovery")
    table = source["tables"][0]
    table.pop("ref")
    table.pop("validations")
    registry_path, schema_path = write_registry(tmp_path, registry)

    assert validate_registry(registry_path, schema_path) == []


def test_validate_registry_rejects_queryable_candidate_without_facade(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(MINIMAL_REGISTRY))
    source = registry["sources"][0]
    source.pop("discovery")
    table = source["tables"][0]
    table.pop("ref")
    table.pop("validations")
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("candidate/verified sources must expose" in error.message for error in errors)


def test_validate_registry_rejects_metadata_only_facade_fields(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(MINIMAL_REGISTRY))
    registry["sources"][0]["status"] = "metadata-only"
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any(error.path.endswith(".discovery") and "must be absent" in error.message for error in errors)
    assert any("metadata-only sources must not declare odd.* table refs" == error.message for error in errors)
    assert any("metadata-only sources must not declare validation pairs" == error.message for error in errors)


def test_validate_registry_accepts_connector_blocked_status(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["status"] = "connector-blocked"
    registry_path, schema_path = write_registry(tmp_path, registry)

    assert validate_registry(registry_path, schema_path) == []


@pytest.mark.parametrize(
    ("field_path", "expected_path"),
    [
        (("authority",), "authority"),
        (("license_url",), "license_url"),
        (("attribution",), "attribution"),
        (("tables", 0, "validations", 0, "direct_sql"), "tables[0](rows).validations[0](odd.example.latest.rows).direct_sql"),
        (("tables", 0, "validations", 0, "odd_sql"), "tables[0](rows).validations[0](odd.example.latest.rows).odd_sql"),
    ],
)
def test_validate_registry_rejects_blank_required_text(
    tmp_path: Path,
    field_path: tuple[str | int, ...],
    expected_path: str,
) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    target = registry["sources"][0]
    for key in field_path[:-1]:
        target = target[key]
    target[field_path[-1]] = "   "
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any(expected_path in error.path for error in errors)
    assert any("non-blank" in error.message for error in errors)


def test_validate_registry_rejects_duplicate_ids(tmp_path: Path) -> None:
    registry = {"sources": [VALID_REGISTRY["sources"][0], VALID_REGISTRY["sources"][0]]}
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("duplicate source id" == error.message for error in errors)


def test_validate_registry_requires_validations_for_odd_refs(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(MINIMAL_REGISTRY))
    registry["sources"][0]["tables"][0].pop("validations")
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("validations" in error.path for error in errors)
    assert any("must be present for ref: odd.* tables" == error.message for error in errors)


def test_non_queryable_tables_do_not_need_validation_pairs(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(MINIMAL_REGISTRY))
    source = registry["sources"][0]
    source["status"] = "metadata-only"
    source.pop("discovery")
    table = source["tables"][0]
    table.pop("ref")
    table.pop("validations")
    registry_path, schema_path = write_registry(tmp_path, registry)

    assert validate_registry(registry_path, schema_path) == []


def test_validate_registry_rejects_duplicate_validation_ids(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    table = registry["sources"][0]["tables"][0]
    table["validations"].append(table["validations"][0].copy())
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("duplicate validation id" == error.message for error in errors)


def test_validate_registry_rejects_duplicate_validation_ids_across_table_metadata(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    source = registry["sources"][0]
    duplicate_table = yaml.safe_load(yaml.safe_dump(source["tables"][0]))
    duplicate_table["id"] = "rows_copy"
    source["tables"].append(duplicate_table)
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("duplicate validation id odd.example.latest.rows" == error.message for error in errors)


def test_validate_registry_rejects_non_odd_validation_sql(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["tables"][0]["validations"][0]["odd_sql"] = "SELECT id FROM direct_table;"
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("must query an odd.* facade" == error.message for error in errors)


def test_validate_registry_rejects_odd_facade_inside_direct_sql(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["tables"][0]["validations"][0]["direct_sql"] = "SELECT id FROM odd.example.latest.rows;"
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("direct DuckDB control" in error.message for error in errors)


def test_validate_registry_accepts_quoted_release_ids(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    validation = registry["sources"][0]["tables"][0]["validations"][0]
    validation["id"] = 'odd.example."2026-12-16.0".rows'
    validation["release"] = "2026-12-16.0"
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert not errors


def test_validate_registry_rejects_ambiguous_dynamic_latest_validation(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["release"] = {
        "latest": {
            "method": "fixture-listing",
            "url": "https://example.com/releases/",
            "resolve_sql": "SELECT '2026-01' AS release;\n",
        }
    }
    registry["sources"][0]["tables"][0]["validations"][0].pop("source_release")
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("dynamic latest validations must declare source_release" in error.message for error in errors)


def test_validate_registry_accepts_dynamic_latest_source_release_metadata(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["release"] = {
        "latest": {
            "method": "fixture-listing",
            "url": "https://example.com/releases/",
            "resolve_sql": "SELECT '2026-01' AS release;\n",
        }
    }
    registry["sources"][0]["tables"][0]["validations"][0]["source_release"] = "2026-01"
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert not errors


def test_validate_registry_accepts_explicitly_floating_dynamic_latest_validation(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["release"] = {
        "latest": {
            "method": "fixture-listing",
            "url": "https://example.com/releases/",
            "resolve_sql": "SELECT 'latest' AS release;\n",
        }
    }
    registry["sources"][0]["tables"][0]["validations"][0].pop("source_release")
    registry["sources"][0]["tables"][0]["validations"][0]["source_release_floats"] = True
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert not errors


def test_validate_registry_rejects_quoted_release_metadata(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    validation = registry["sources"][0]["tables"][0]["validations"][0]
    validation["release"] = '"2026-12-16.0"'
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("raw upstream release string" in error.message for error in errors)


def test_validate_registry_rejects_key_columns_missing_from_columns_hint(tmp_path: Path) -> None:
    registry = copy.deepcopy(VALID_REGISTRY)
    table = registry["sources"][0]["tables"][0]
    table["columns_hint"] = {"id": "Row id."}
    table["key_columns"] = ["id"]
    registry_path, schema_path = write_registry(tmp_path, registry)
    assert validate_registry(registry_path, schema_path) == []

    table["key_columns"] = ["id", "nmae"]
    registry_path, schema_path = write_registry(tmp_path, registry)
    messages = [error.format() for error in validate_registry(registry_path, schema_path)]
    assert any("key_columns: nmae is not in columns_hint" in message for message in messages)


def test_validate_registry_reports_schema_errors(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    del registry["sources"][0]["name"]
    registry_path, schema_path = write_registry(tmp_path, registry)

    errors = validate_registry(registry_path, schema_path)

    assert any("name" in error.message for error in errors)


def test_build_parser_exposes_expected_top_level_commands() -> None:
    parser = build_parser()
    subparser_action = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))

    assert set(subparser_action.choices) >= {
        "validate",
        "index",
        "ai-catalog",
        "show",
        "generate-index",
        "generate-site",
        "generate-extension-registry",
        "search",
        "sql",
        "schema",
    }


def test_cli_validate_exits_zero_for_valid_registry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registry_path, schema_path = write_registry(tmp_path, VALID_REGISTRY)

    exit_code = main(["validate", "--registry", str(registry_path), "--schema", str(schema_path)])

    assert exit_code == 0
    assert "validation passed" in capsys.readouterr().out


def test_cli_validate_exits_nonzero_for_invalid_registry(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY))
    registry["sources"][0]["attribution"] = ""
    registry_path, schema_path = write_registry(tmp_path, registry)

    exit_code = main(["validate", "--registry", str(registry_path), "--schema", str(schema_path)])

    assert exit_code == 1
    assert "Registry validation failed" in capsys.readouterr().out


def test_project_registry_is_valid() -> None:
    errors = validate_registry(Path("registry/sources.yml"), Path("schema/source.schema.json"))

    assert [error.format() for error in errors] == []


def test_project_registry_index_points_to_split_source_files() -> None:
    index = yaml.safe_load(Path("registry/sources.yml").read_text(encoding="utf-8"))

    assert index == {"sources_dir": "sources"}
    assert Path("registry/sources/overture.maps.release.yml").exists()
    assert not isinstance(index.get("sources"), list)


def test_split_registry_loads_from_index_or_directory_in_deterministic_order(tmp_path: Path) -> None:
    source_a = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY["sources"][0]))
    source_b = yaml.safe_load(yaml.safe_dump(MINIMAL_REGISTRY["sources"][0]))
    source_dir = tmp_path / "sources"
    source_dir.mkdir()
    (source_dir / "z.yml").write_text(yaml.safe_dump(source_b), encoding="utf-8")
    (source_dir / "a.yml").write_text(yaml.safe_dump(source_a), encoding="utf-8")
    index = tmp_path / "sources.yml"
    index.write_text("sources_dir: sources\n", encoding="utf-8")

    assert [source.id for source in load_sources(index)] == ["example.source", "minimal.source"]
    assert [source.id for source in load_sources(source_dir)] == ["example.source", "minimal.source"]
    assert [source["id"] for source in load_registry(index)["sources"]] == ["example.source", "minimal.source"]


def test_split_registry_detects_duplicate_source_ids_across_files(tmp_path: Path) -> None:
    source_dir = tmp_path / "sources"
    source_dir.mkdir()
    source = yaml.safe_load(yaml.safe_dump(VALID_REGISTRY["sources"][0]))
    (source_dir / "one.yml").write_text(yaml.safe_dump(source), encoding="utf-8")
    (source_dir / "two.yml").write_text(yaml.safe_dump(source), encoding="utf-8")
    registry_path = tmp_path / "sources.yml"
    schema_path = tmp_path / "source.schema.json"
    registry_path.write_text("sources_dir: sources\n", encoding="utf-8")
    schema_path.write_text(Path("schema/source.schema.json").read_text(encoding="utf-8"), encoding="utf-8")

    errors = validate_registry(registry_path, schema_path)

    assert any(error.message == "duplicate source id" for error in errors)


def test_index_generator_renders_from_split_sources(tmp_path: Path) -> None:
    sources = load_sources(Path("registry/sources.yml"))
    output_dir = tmp_path / "docs"

    paths = write_index_artifacts(Path("registry/sources.yml"), output_dir)

    assert paths == [output_dir / "index.md"]
    assert (output_dir / "index.md").read_text(encoding="utf-8") == render_index_markdown(sources)
    assert not Path("docs/index.json").exists()


def test_project_registry_meets_seed_source_targets() -> None:
    registry = load_project_registry()
    sources = registry["sources"]
    source_types = [source["source_type"] for source in sources]
    source_ids = [source["id"] for source in sources]

    assert "overture.maps.release" in source_ids
    assert source_types.count("stac") >= 3
    assert source_types.count("arcgis") >= 3
    assert source_types.count("ckan") >= 1
    assert source_types.count("socrata") >= 1
    assert sum(source_id.startswith("aws.") for source_id in source_ids) >= 3


def test_overture_discovery_declares_s3_region_for_facade_tables() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "overture.maps.release")
    discover_sql = source["discovery"]["discover_sql"]

    assert "'{\"s3_region\":\"us-west-2\"}' AS table_options" in discover_sql
    assert "NULL AS reader_options" in discover_sql
    assert "s3://\\1/" in discover_sql


def test_census_acs_api_source_exposes_keyed_flattened_facade_validation() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "census.acs-api")

    assert source["source_type"] == "other"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["auth"] == {
        "type": "api_key",
        "required": True,
        "duckdb_setting": "odd_census_api_key",
        "env_var": "CENSUS_API_KEY",
        "placeholder": "{api_key}",
        "query_parameter": "key",
        "url": "https://api.census.gov/data/key_signup.html",
        "custom_user_agent": "open-data-duck/dev",
    }
    assert source["release"]["latest"]["source_release"] == "2022"
    assert source["discovery"]["namespace"] == "odd.census_acs.x2022"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert "key={api_key}" in source["discovery"]["discover_sql"]
    assert "TRY_CAST(row[2] AS BIGINT) AS DP05_0001E" in source["discovery"]["discover_sql"]

    table = source["tables"][0]
    assert table["id"] == "acs5_profile_state"
    assert table["ref"] == "odd.census_acs.x2022.acs5_profile_state"
    assert "ACS year" in table["ask_for"]
    assert any("array-of-arrays" in warning for warning in table["warnings"])
    assert table["columns_hint"]["DP05_0001E"].startswith("ACS profile total population")
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "read_json('https://api.census.gov/data/2022/acs/acs5/profile" in validation["direct_sql"]
    assert "FROM odd.census_acs.x2022.acs5_profile_state" in validation["odd_sql"]
    assert "TRY_CAST(row[2] AS BIGINT)" in validation["direct_sql"]


def test_cdc_nchs_leading_causes_source_exposes_api_backed_socrata_facade_validation() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "socrata.cdc.nchs-leading-causes-of-death")

    assert source["source_type"] == "socrata"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["discovery"]["namespace"] == "odd.cdc.latest"
    assert "'open_data_api_query' AS reader" in source["discovery"]["discover_sql"]
    assert "bi63-dtpu.csv?$select=year,_113_cause_name,cause_name,state,deaths,aadr&$where={where}" in source["discovery"]["discover_sql"]
    assert "$limit" not in source["discovery"]["discover_sql"]
    table = source["tables"][0]
    assert table["id"] == "leading_causes_of_death"
    assert table["ref"] == "odd.cdc.latest.leading_causes_of_death"
    assert "state" in table["ask_for"]
    assert any("row_count=209" in warning for warning in table["warnings"])
    assert any("Filters sent to the API" in warning for warning in table["warnings"])
    assert table["api"]["filters"] == {"year": {"type": "integer"}, "state": {"type": "text"}, "cause_name": {"type": "text"}}
    assert table["pushed_filter"] == {"wide": "state = 'Alaska'", "narrow": "state = 'Alaska' AND year = 2017"}
    assert table["columns_hint"]["cause_name"].startswith("Cause-of-death grouping")
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('https://data.cdc.gov/resource/bi63-dtpu.csv" in validation["direct_sql"]
    assert "FROM odd.cdc.latest.leading_causes_of_death" in validation["odd_sql"]
    assert "ranked_deaths_2017" in validation["odd_sql"]


def test_cdc_chronic_disease_indicators_source_exposes_api_backed_socrata_facade_validation() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "socrata.cdc.chronic-disease-indicators")

    assert source["source_type"] == "socrata"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["license_url"] == "https://opendatacommons.org/licenses/odbl/1.0/"
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["discovery"]["namespace"] == "odd.cdc.latest"
    assert "'open_data_api_query' AS reader" in source["discovery"]["discover_sql"]
    assert "hksd-2xuw.csv?$select=yearstart,locationabbr,topic,question,datavalue,datavalueunit&$where={where}" in source["discovery"]["discover_sql"]
    assert "$limit" not in source["discovery"]["discover_sql"]
    table = source["tables"][0]
    assert table["id"] == "chronic_disease_indicators"
    assert table["ref"] == "odd.cdc.latest.chronic_disease_indicators"
    assert table["api"]["dialect"] == "socrata"
    assert table["api"]["filters"]["yearstart"] == {"type": "integer", "required": True}
    assert table["api"]["filters"]["locationabbr"] == {"type": "text"}
    assert table["api"]["columns"]["datavalue"] == "DOUBLE"
    assert table["pushed_filter"]["wide"] == "yearstart = 2023 AND locationabbr = 'AK'"
    assert table["pushed_filter"]["narrow"].startswith(table["pushed_filter"]["wide"])
    assert "location abbreviation or geography" in table["ask_for"]
    assert any("row_count=983" in warning for warning in table["warnings"])
    assert any("Filters sent to the API" in warning for warning in table["warnings"])
    assert not any("parameterized Socrata paging" in warning for warning in table["warnings"])
    assert table["columns_hint"]["datavalue"].startswith("Indicator value")
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('https://data.cdc.gov/resource/hksd-2xuw.csv" in validation["direct_sql"]
    assert "$where=yearstart=2023%20AND%20locationabbr=%27AK%27" in validation["direct_sql"]
    assert "FROM odd.cdc.latest.chronic_disease_indicators" in validation["odd_sql"]
    assert "WHERE yearstart = 2023" in validation["odd_sql"]
    assert "count(DISTINCT topic)" in validation["odd_sql"]


def test_cfpb_consumer_complaints_source_uses_official_api_instead_of_broken_socrata_host() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "cfpb.consumer-complaints")

    assert source["source_type"] == "other"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["release"]["latest"]["method"] == "static-official-api-csv-sample"
    assert source["release"]["latest"]["url"] == (
        "https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/"
    )
    assert source["discovery"]["namespace"] == "odd.cfpb.latest"
    assert "data.consumerfinance.gov" not in source["discovery"]["discover_sql"]
    assert "www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/" in source["discovery"][
        "discover_sql"
    ]
    assert "all_varchar = true" in source["discovery"]["discover_sql"]
    table = source["tables"][0]
    assert table["id"] == "consumer_complaints"
    assert table["ref"] == "odd.cfpb.latest.consumer_complaints"
    assert "date range" in table["ask_for"]
    assert any("incomplete TLS certificate chain" in warning for warning in table["warnings"])
    assert any("row_count=1136" in warning for warning in table["warnings"])
    assert table["columns_hint"]["complaint_id"] == "CFPB complaint identifier."
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "data.consumerfinance.gov" not in validation["direct_sql"]
    assert "read_csv_auto('https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/" in validation[
        "direct_sql"
    ]
    assert "FROM odd.cfpb.latest.consumer_complaints" in validation["odd_sql"]
    assert '"Complaint ID" AS complaint_id' in validation["direct_sql"]
    assert "submitted_via" in validation["odd_sql"]
    assert validation["order_by"] == ["complaint_id"]
    assert validation["limit"] == 25
    assert "all_varchar = true" in validation["direct_sql"]


def test_treasury_daily_treasury_statement_uses_bounded_fiscaldata_csv_facade() -> None:
    registry = load_project_registry()
    source = next(
        source for source in registry["sources"] if source["id"] == "treasury.fiscaldata.daily-treasury-statement"
    )

    assert source["source_type"] == "other"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["license_url"] == (
        "https://fiscaldata.treasury.gov/datasets/daily-treasury-statement/operating-cash-balance"
    )
    assert source["release"]["latest"]["method"] == "static-fiscaldata-api-csv-sample"
    assert "accounting/dts/operating_cash_balance" in source["release"]["latest"]["url"]
    assert source["discovery"]["namespace"] == "odd.treasury_fiscaldata.latest"
    assert "page%5Bsize%5D=8" in source["discovery"]["discover_sql"]
    assert '"compression":"gzip"' in source["discovery"]["discover_sql"]
    assert '"all_varchar":true' in source["discovery"]["discover_sql"]
    table = source["tables"][0]
    assert table["id"] == "operating_cash_balance"
    assert table["ref"] == "odd.treasury_fiscaldata.latest.operating_cash_balance"
    assert "record date window" in table["ask_for"]
    assert any("fixed 8-row Fiscal Data API CSV smoke sample" in warning for warning in table["warnings"])
    assert any("open_today_bal sum 3625010" in warning for warning in table["warnings"])
    assert table["columns_hint"]["src_line_nbr"].startswith("Source display line number")
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "read_csv_auto(" in validation["direct_sql"]
    assert "accounting/dts/operating_cash_balance" in validation["direct_sql"]
    assert "compression = 'gzip'" in validation["direct_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert "FROM odd.treasury_fiscaldata.latest.operating_cash_balance" in validation["odd_sql"]
    assert "open_today_balance_sum" in validation["odd_sql"]


def test_fdic_bankfind_institutions_source_exposes_bounded_csv_facade_validation() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "fdic.bankfind-institutions")

    assert source["source_type"] == "other"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["license_url"] == "https://www.fdic.gov/about/website-policies"
    assert source["release"]["latest"] == {
        "method": "static-bankfind-institutions-api-csv-sample",
        "url": "https://api.fdic.gov/banks/institutions",
    }
    assert source["discovery"]["namespace"] == "odd.fdic_bankfind.latest"
    assert "https://api.fdic.gov/banks/institutions?filters=ACTIVE%3A1" in source["discovery"][
        "discover_sql"
    ]
    assert "all_varchar = true" in source["discovery"]["discover_sql"]
    assert "NAME AS name" in source["discovery"]["discover_sql"]
    table = source["tables"][0]
    assert table["id"] == "institutions"
    assert table["ref"] == "odd.fdic_bankfind.latest.institutions"
    assert "active institutions only or historical/all institutions" in table["ask_for"]
    assert any("row_count=5" in warning for warning in table["warnings"])
    assert any("optional API keys" in warning for warning in table["warnings"])
    assert table["columns_hint"]["cert"] == "FDIC certificate number."
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('https://api.fdic.gov/banks/institutions?filters=ACTIVE%3A1" in validation[
        "direct_sql"
    ]
    assert "FROM odd.fdic_bankfind.latest.institutions" in validation["odd_sql"]
    assert "SELECT name," in validation["odd_sql"]
    assert "asset_thousands" in validation["odd_sql"]
    assert "row_count" not in validation["odd_sql"]
    assert "all_varchar = true" in validation["direct_sql"]


def test_education_college_scorecard_source_exposes_zip_download_facade_validation() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "education.college-scorecard")

    assert source["source_type"] == "other"
    assert source["requirements"]["duckdb_extensions"] == [{"name": "zipfs", "repository": "community"}]
    assert source["license_url"] == "https://www.opendefinition.org/licenses/cc-by"
    assert source["release"]["latest"]["method"] == "static-college-scorecard-most-recent-institution-zip"
    assert "Most-Recent-Cohorts-Institution_11022026.zip" in source["release"]["latest"]["url"]
    assert source["release"]["pinned"] == {
        "duckdb_setting": "college_scorecard_release_date",
        "example": "2026-11-02",
    }
    assert source["discovery"]["namespace"] == "odd.college_scorecard.latest"
    assert "zip://https://ed-public-download.scorecard.network/downloads/Most-Recent-Cohorts-Institution_11022026.zip" in source[
        "discovery"
    ]["discover_sql"]
    assert '"all_varchar":true' in source["discovery"]["discover_sql"]
    table = source["tables"][0]
    assert table["id"] == "institutions"
    assert table["ref"] == "odd.college_scorecard.latest.institutions"
    assert any("UNITID, state, control, predominant degree" in ask for ask in table["ask_for"])
    assert any("very wide" in warning for warning in table["warnings"])
    assert any("JSON API requires an API key" in warning for warning in table["warnings"])
    assert table["columns_hint"]["UNITID"] == "IPEDS unit identifier for the institution."
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "read_csv('zip://https://ed-public-download.scorecard.network/downloads/Most-Recent-Cohorts-Institution_11022026.zip" in validation[
        "direct_sql"
    ]
    assert "LOAD open_data_duck;" in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    assert "FROM odd.college_scorecard.latest.institutions" in validation["odd_sql"]
    assert "CONTROL, PREDDEG, UGDS" in validation["direct_sql"]
    assert "CONTROL, PREDDEG, UGDS" in validation["odd_sql"]
    assert "UNITID IN ('100654', '100663', '100690')" in validation["direct_sql"]


def test_fema_openfema_ihp_valid_registrations_uses_bounded_api_csv_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "fema.openfema.ihp-valid-registrations")

    assert source["source_type"] == "other"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["license_url"] == "https://www.fema.gov/about/openfema/terms-conditions"
    assert source["release"]["latest"] == {
        "method": "static-openfema-api-csv-sample",
        "url": "https://www.fema.gov/api/open/v2/IndividualsAndHouseholdsProgramValidRegistrations.csv?%24top=100",
        "resolve_sql": "SELECT 'v2' AS release;\n",
    }
    assert source["release"]["pinned"] == {
        "duckdb_setting": "fema_ihp_valid_registrations_release",
        "example": "v2",
    }
    assert source["discovery"]["namespace"] == "odd.fema.latest"
    assert "IndividualsAndHouseholdsProgramValidRegistrations.csv?%24top=100" in source["discovery"][
        "discover_sql"
    ]
    assert "'{\"all_varchar\":false}' AS reader_options" in source["discovery"]["discover_sql"]
    table = source["tables"][0]
    assert table["id"] == "ihp_valid_registrations"
    assert table["ref"] == "odd.fema.latest.ihp_valid_registrations"
    assert "state or territory" in table["ask_for"]
    assert any("100-row OpenFEMA API CSV smoke sample" in warning for warning in table["warnings"])
    assert any("100 rows across 11 damaged states" in warning for warning in table["warnings"])
    assert table["columns_hint"]["ihpAmount"].startswith("Individuals and Households Program amount")
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "read_csv('https://www.fema.gov/api/open/v2/IndividualsAndHouseholdsProgramValidRegistrations.csv" in validation[
        "direct_sql"
    ]
    assert "FROM odd.fema.latest.ihp_valid_registrations" in validation["odd_sql"]
    assert "all_varchar = false" in validation["direct_sql"]


def test_chicago_building_permits_source_exposes_api_backed_socrata_facade_validation() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "socrata.chicago.building-permits")

    assert source["source_type"] == "socrata"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["license_url"] == "https://www.chicago.gov/city/en/narr/foia/data_disclaimer.html"
    assert source["release"]["latest"]["method"] == "static-soda-export"
    assert source["discovery"]["namespace"] == "odd.chicago.latest"
    assert "'open_data_api_query' AS reader" in source["discovery"]["discover_sql"]
    assert "ydr8-5enu.csv?$select=id,permit_,permit_type" in source["discovery"]["discover_sql"]
    assert "&$where={where}&$order=id' AS path" in source["discovery"]["discover_sql"]
    assert "$limit" not in source["discovery"]["discover_sql"]
    table = source["tables"][0]
    assert table["id"] == "building_permits"
    assert table["ref"] == "odd.chicago.latest.building_permits"
    assert table["api"]["dialect"] == "socrata"
    assert table["api"]["filters"]["issue_date"] == {"type": "timestamp", "required": True}
    assert table["api"]["filters"]["community_area"] == {"type": "integer"}
    assert table["api"]["columns"]["issue_date"] == "TIMESTAMP"
    assert table["api"]["columns"]["reported_cost"] == "DOUBLE"
    assert table["api"]["columns"]["community_area"] == "BIGINT"
    assert "community_area = 32" in table["pushed_filter"]["wide"]
    assert "issue_date < TIMESTAMP '2024-02-01'" in table["pushed_filter"]["narrow"]
    assert "community area or ward/geography filter" in table["ask_for"]
    assert any("row_count=277" in warning for warning in table["warnings"])
    assert any("Filters sent to the API" in warning for warning in table["warnings"])
    assert any("City disclaimer" in warning for warning in table["warnings"])
    assert table["columns_hint"]["permit_"] == "City permit number."
    validation = table["validations"][0]
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('https://data.cityofchicago.org/resource/ydr8-5enu.csv" in validation["direct_sql"]
    assert "FROM odd.chicago.latest.building_permits" in validation["odd_sql"]
    assert "WHERE issue_date >= TIMESTAMP '2024-01-01'" in validation["odd_sql"]
    assert "reported_cost_sum" in validation["odd_sql"]


def test_nyc_tlc_trip_records_source_exposes_complete_month_parquet_facades() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "nyc.tlc.trip-records")

    assert source["source_type"] == "parquet"
    assert source["requirements"]["duckdb_extensions"] == ["httpfs"]
    assert source["license_url"] == "https://www.nyc.gov/home/terms-of-use.page"
    assert source["release"]["latest"]["method"] == "tlc-trip-record-page"
    assert source["release"]["pinned"]["duckdb_setting"] == "nyc_tlc_trip_month"
    assert "HAVING count(DISTINCT kind) = 4" in source["release"]["latest"]["resolve_sql"]
    assert source["discovery"]["namespace"] == "odd.nyc_tlc.latest"
    assert "tripdata_{release}\\.parquet" in source["discovery"]["discover_sql"]
    assert "d37ci6vzurychx.cloudfront.net/trip-data/" in source["discovery"]["discover_sql"]

    tables = {table["id"]: table for table in source["tables"]}
    assert set(tables) == {"yellow_tripdata", "green_tripdata", "fhv_tripdata", "fhvhv_tripdata"}
    assert tables["yellow_tripdata"]["ref"] == "odd.nyc_tlc.latest.yellow_tripdata"
    assert "year-month release, or latest complete month" in tables["yellow_tripdata"]["ask_for"]
    assert any("cbd_congestion_fee" in warning for warning in tables["yellow_tripdata"]["warnings"])
    assert tables["fhv_tripdata"]["columns_hint"]["dispatching_base_num"].startswith("TLC license number")

    for table in tables.values():
        validation = table["validations"][0]
        assert validation["id"] == table["ref"]
        assert "d37ci6vzurychx.cloudfront.net/trip-data/" in validation["direct_sql"]
        assert f"FROM {table['ref']}" in validation["odd_sql"]
        assert "SET VARIABLE nyc_tlc_trip_month = '2024-01'" in validation["odd_sql"]


def test_cdc_places_source_has_schema_org_ai_capability_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "socrata.cdc.places-county-2025")
    table = source["tables"][0]
    source_obj = find_source(Path("registry/sources.yml"), source["id"])
    assert source_obj is not None
    catalog = yaml.safe_load(render_ai_catalog_json([source_obj]))
    rendered_docs = render_index_markdown([source_obj]).casefold()

    assert table["schema_org"]["@type"] == "Dataset"
    assert table["schema_org"]["spatialCoverage"] == "United States counties"
    assert table["schema_org"]["variableMeasured"][0]["name"] == "PLACES measure estimate"
    assert table["ai_capabilities"]["grain"] == "one county, measure, and data-value type estimate row"
    assert table["ai_capabilities"]["geography_level"] == "county"
    assert table["ai_capabilities"]["join_keys"][0]["field"] == "locationid"
    assert table["ai_capabilities"]["join_keys"][0]["references"] == "odd.census.latest.county_20m.GEOID"
    assert "correlate" in table["ai_capabilities"]["safe_operations"]
    assert any("Alaska housing insecurity" in question for question in table["ai_capabilities"]["example_questions"])
    assert table["ai_capabilities"]["missing_for_questions"][0]["missing_source_families"] == [
        "county mortality or death-rate source",
        "county real-estate price or assessment source",
    ]
    table_dataset = catalog["dataset"][0]["hasPart"][0]
    assert table_dataset["odd:aiCapabilities"]["metrics"][0]["field"] == "data_value"
    assert "alaska housing insecurity" in rendered_docs
    assert "death rate vs real estate" in rendered_docs


def test_project_registry_has_no_redundant_source_attributes_or_duckdb_junk_drawer() -> None:
    registry = load_project_registry()
    redundant = {"description", "homepage", "tags", "topics", "coverage", "cadence", "ai", "duckdb"}

    for source in registry["sources"]:
        assert not redundant & set(source), source["id"]
        assert source["license_url"].startswith("https://"), source["id"]
        assert source["attribution"].strip(), source["id"]
        assert source["tables"], source["id"]
        for table in source["tables"]:
            assert table["id"].strip(), source["id"]
            assert table["description"].strip(), f"{source['id']}:{table.get('id')}"


def test_project_registry_separates_metadata_only_sources_from_queryable_facades() -> None:
    registry = load_project_registry()

    for source in registry["sources"]:
        has_discovery = "discovery" in source
        has_ref = any(table.get("ref") for table in source["tables"])
        has_validations = any(table.get("validations") for table in source["tables"])
        if source["status"] in {"candidate", "verified"}:
            assert has_discovery and has_ref, source["id"]
        if source["status"] == "metadata-only":
            assert not has_discovery, source["id"]
            assert not has_ref, source["id"]
            assert not has_validations, source["id"]


def test_non_commercial_sources_stay_metadata_only_until_license_review() -> None:
    registry = load_project_registry()
    sources = {source["id"]: source for source in registry["sources"]}

    source_expectations = {
        "gbif.occurrence": ["cc-by-nc", "license-policy review", "metadata-only"],
        "obis.occurrence": ["cc-by-nc", "license-policy review", "metadata-only"],
        "ookla.performance-tiles": ["cc by-nc-sa", "non-commercial", "share-alike", "metadata-only"],
    }

    for source_id, expected_warning_fragments in source_expectations.items():
        source = sources[source_id]
        table = source["tables"][0]
        warnings = "\n".join(table.get("warnings", [])).casefold()

        assert source["status"] == "metadata-only"
        assert source["source_type"] == "parquet"
        assert "discovery" not in source
        assert "release" not in source
        assert "ref" not in table
        assert "validations" not in table
        for fragment in expected_warning_fragments:
            assert fragment in warnings


def test_seed_validation_pairs_use_odd_ids_and_direct_sql_contract() -> None:
    registry = load_project_registry()
    assert all("freshness" not in source for source in registry["sources"])
    assert all("validations" not in source for source in registry["sources"])
    validations = [
        validation
        for source in registry["sources"]
        for table in source["tables"]
        for validation in table.get("validations", [])
    ]

    assert "odd.overturemaps.latest.place" in {validation["id"] for validation in validations}
    assert 'odd.overturemaps."2026-12-16.0".place' in {validation["id"] for validation in validations}
    assert "odd.noaa.latest.storm_events_details" in {validation["id"] for validation in validations}
    assert "odd.noaa_nclimgrid.latest.epinoaa_daily_county" in {validation["id"] for validation in validations}
    table_refs = {
        table["ref"]
        for source in registry["sources"]
        for table in source["tables"]
        if table.get("ref")
    }
    validated_refs = {
        validation["id"]
        if validation["id"] in table_refs
        else f"odd.{split_odd_reference(validation['id'])[1]}.latest.{split_odd_reference(validation['id'])[3]}"
        for validation in validations
    }
    assert table_refs <= validated_refs

    for validation in validations:
        assert valid_odd_reference(validation["id"]), validation["id"]
        validation_parts = split_odd_reference(validation["id"])
        latest_ref = f"odd.{validation_parts[1]}.latest.{validation_parts[3]}"
        assert validation["id"] in table_refs or latest_ref in table_refs
        assert validation["direct_sql"].strip(), validation["id"]
        assert validation["odd_sql"].strip(), validation["id"]
        assert validation["id"] in validation["odd_sql"], validation["id"]
        assert "odd." not in validation["direct_sql"].casefold(), validation["id"]
        assert validation.get("compare") == "exact", validation["id"]


def test_dynamic_latest_validations_declare_concrete_or_floating_source_releases() -> None:
    registry = load_project_registry()
    examples = {
        "date release": ("overture.maps.release", "odd.overturemaps.latest.building", "2026-12-16.0"),
        "year/month release": (
            "wikimedia.pageviews",
            "odd.wikimedia.latest.pageviews_hourly",
            "2024/2024-01/pageviews-20240101-000000.gz",
        ),
        "static non-date release": ("naturalearth.admin0-countries", "odd.naturalearth.latest.countries_110m", "110m"),
    }
    validations = {
        (source["id"], validation["id"]): validation
        for source in registry["sources"]
        for table in source["tables"]
        for validation in table.get("validations", [])
    }

    for _pattern, key in examples.items():
        source_id, validation_id, expected_source_release = key
        validation = validations[(source_id, validation_id)]
        assert validation["release"] == "latest"
        assert validation["source_release"] == expected_source_release

    floating = validations[("overture.maps.release", "odd.overturemaps.latest.place")]
    assert floating["release"] == "latest"
    assert floating["source_release_floats"] is True


def test_known_table_validation_queries_preserve_direct_readers_and_facades() -> None:
    registry = load_project_registry()
    by_id = {source["id"]: source for source in registry["sources"]}

    overture_sql = all_validation_sql(by_id["overture.maps.release"])
    assert "read_parquet" in overture_sql
    assert "from odd.overturemaps.latest.place" in overture_sql
    assert "bbox.xmin <= 66.981" in overture_sql
    assert "bbox.xmin <= -149" not in overture_sql

    natural_earth_sql = all_validation_sql(by_id["naturalearth.admin0-countries"])
    assert "st_read" in natural_earth_sql
    assert "from odd.naturalearth.latest.countries_110m" in natural_earth_sql

    natural_earth_rivers_sql = all_validation_sql(by_id["naturalearth.rivers-lake-centerlines"])
    assert "st_read" in natural_earth_rivers_sql
    assert "from odd.naturalearth_rivers_lake_centerlines.latest.rivers_lake_centerlines" in natural_earth_rivers_sql

    natural_earth_admin1_sql = all_validation_sql(by_id["naturalearth.admin1-states-provinces"])
    assert "st_read" in natural_earth_admin1_sql
    assert "from odd.naturalearth_admin1_states_provinces.latest.admin1_states_provinces" in natural_earth_admin1_sql
    assert "usa-3563" in natural_earth_admin1_sql

    noaa_sql = all_validation_sql(by_id["noaa.ncei.storm-events"])
    assert "read_csv_auto" in noaa_sql
    assert "from odd.noaa.latest.storm_events_details" in noaa_sql

    nclimgrid_sql = all_validation_sql(by_id["noaa.nclimgrid-epinoaa"])
    assert "noaa-nclimgrid-daily-pds.s3.amazonaws.com" in nclimgrid_sql
    assert "from odd.noaa_nclimgrid.latest.epinoaa_daily_county" in nclimgrid_sql

    fema_public_assistance_sql = all_validation_sql(by_id["fema.openfema.public-assistance-funded-projects"])
    assert "read_csv" in fema_public_assistance_sql
    assert "publicassistancefundedprojectsdetails.csv?%24select=" in fema_public_assistance_sql
    assert "from odd.fema.latest.public_assistance_funded_projects" in fema_public_assistance_sql
    assert "federalshareobligated" in fema_public_assistance_sql

    fema_ihp_sql = all_validation_sql(by_id["fema.openfema.ihp-valid-registrations"])
    assert "read_csv" in fema_ihp_sql
    assert "from odd.fema.latest.ihp_valid_registrations" in fema_ihp_sql
    assert "ihpamount" in fema_ihp_sql

    coops_sql = all_validation_sql(by_id["noaa.coops.water-level-observations"])
    assert "api.tidesandcurrents.noaa.gov/api/prod/datagetter" in coops_sql
    assert "station=8518750" in coops_sql
    assert "from odd.noaa_coops.latest.hourly_heights" in coops_sql

    eurostat_sql = all_validation_sql(by_id["eurostat.dissemination-api"])
    assert "ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/demo_pjan" in eurostat_sql
    assert "geo=de" in eurostat_sql
    assert "from odd.eurostat.latest.demo_pjan" in eurostat_sql

    fathomnet_sql = all_validation_sql(by_id["fathomnet.metadata"])
    assert "read_parquet" in fathomnet_sql
    assert "fathomnet-pds.s3.us-west-2.amazonaws.com/metadata/collections" in fathomnet_sql
    assert "load open_data_duck" in fathomnet_sql
    assert "attach ':memory:' as odd (type open_data_duck)" in fathomnet_sql
    assert "from odd.fathomnet.latest.collections" in fathomnet_sql
    assert "record-level" in "\n".join(by_id["fathomnet.metadata"]["tables"][0]["warnings"]).casefold()

    gharchive_sql = all_validation_sql(by_id["gharchive.events"])
    assert "read_json_auto" in gharchive_sql
    assert "data.gharchive.org/2024-01-01-0.json.gz" in gharchive_sql
    assert "from odd.gharchive.latest.events_hourly" in gharchive_sql
    assert "actor.login" in gharchive_sql

    openaq_sql = all_validation_sql(by_id["openaq.measurements"])
    assert "read_csv_auto" in openaq_sql
    assert "openaq-data-archive.s3.amazonaws.com/records/csv.gz/locationid=2178" in openaq_sql
    assert "from odd.openaq.latest.measurements_daily_archive" in openaq_sql
    assert "provider" in "\n".join(by_id["openaq.measurements"]["tables"][0]["warnings"]).casefold()

    who_sql = all_validation_sql(by_id["who.gho-api"])
    assert "read_json_auto" in who_sql
    assert "ghoapi.azureedge.net/api/whosis_000001" in who_sql
    assert "from odd.who_gho.latest.indicator_observations" in who_sql
    assert "unnest(value)" in who_sql

    cdc_sql = all_validation_sql(by_id["socrata.cdc.nchs-leading-causes-of-death"])
    assert "read_csv_auto" in cdc_sql
    assert "from odd.cdc.latest.leading_causes_of_death" in cdc_sql
    assert "ranked_deaths_2017" in cdc_sql

    cdc_chronic_sql = all_validation_sql(by_id["socrata.cdc.chronic-disease-indicators"])
    assert "read_csv_auto" in cdc_chronic_sql
    assert "from odd.cdc.latest.chronic_disease_indicators" in cdc_chronic_sql
    assert "count(distinct topic)" in cdc_chronic_sql

    chicago_sql = all_validation_sql(by_id["socrata.chicago.building-permits"])
    assert "read_csv_auto" in chicago_sql
    assert "data.cityofchicago.org/resource/ydr8-5enu.csv" in chicago_sql
    assert "from odd.chicago.latest.building_permits" in chicago_sql
    assert "reported_cost_sum" in chicago_sql

    nasa_sql = all_validation_sql(by_id["nasa.exoplanet-archive.pscomppars"])
    assert "exoplanetarchive.ipac.caltech.edu/tap/sync" in nasa_sql
    assert "from odd.nasa_exoplanet_archive.latest.planetary_systems_composite" in nasa_sql
    assert "kepler-22 b" in nasa_sql

    nps_sql = all_validation_sql(by_id["nps.visitor-use-statistics"])
    assert "read_csv_auto" in nps_sql
    assert "from odd.nps.latest.state_monthly_visitor_stats" in nps_sql
    assert "from odd.nps.latest.monthly_visitor_stats" in nps_sql

    cms_sql = all_validation_sql(by_id["cms.medicare-monthly-enrollment"])
    assert "read_json('https://data.cms.gov/data.json'" in cms_sql
    assert "read_csv_auto" in cms_sql
    assert "from odd.cms.latest.medicare_monthly_enrollment" in cms_sql

    cms_physician_sql = all_validation_sql(by_id["cms.medicare-physician-provider-service"])
    assert "read_json('https://data.cms.gov/data.json'" in cms_physician_sql
    assert "read_csv_auto" in cms_physician_sql
    assert "from odd.cms.latest.medicare_physician_provider_service" in cms_physician_sql

    census_cbp_sql = all_validation_sql(by_id["census.cbp"])
    assert "read_csv_auto" in census_cbp_sql
    assert "www2.census.gov/programs-surveys/cbp/datasets/2023/cbp23co.zip" in census_cbp_sql
    assert "from odd.census_cbp.latest.county_business_patterns_county" in census_cbp_sql
    assert "fipscty = '170'" in census_cbp_sql

    census_lehd_sql = all_validation_sql(by_id["census.lehd-lodes"])
    assert "read_csv_auto" in census_lehd_sql
    assert "lehd.ces.census.gov/data/lodes/lodes8/al/od/al_od_main_jt00_2024.csv.gz" in census_lehd_sql
    assert "from odd.census_lehd_lodes.latest.origin_destination_main" in census_lehd_sql
    assert "from odd.census_lehd_lodes.latest.residence_area_characteristics" in census_lehd_sql
    assert "from odd.census_lehd_lodes.latest.workplace_area_characteristics" in census_lehd_sql


def test_project_census_lehd_lodes_uses_fixed_gzip_csv_facade_samples() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "census.lehd-lodes")
    tables = {table["id"]: table for table in source["tables"]}
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            "\n".join("\n".join(table.get("warnings", [])) for table in tables.values()),
            "\n".join("\n".join(table.get("ask_for", [])) for table in tables.values()),
            "\n".join(validation["direct_sql"] for table in tables.values() for validation in table["validations"]),
            "\n".join(validation["odd_sql"] for table in tables.values() for validation in table["validations"]),
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Census Bureau Center for Economic Studies / Longitudinal Employer-Household Dynamics"
    assert source["license_url"] == "https://lehd.ces.census.gov/data/"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-gzip-csv-samples",
        "url": "https://lehd.ces.census.gov/data/#lodes",
    }
    assert source["discovery"]["namespace"] == "odd.census_lehd_lodes.latest"
    assert "al_od_main_JT00_2024.csv.gz" in source["discovery"]["discover_sql"]
    assert "al_rac_S000_JT00_2024.csv.gz" in source["discovery"]["discover_sql"]
    assert "al_wac_S000_JT00_2016.csv.gz" in source["discovery"]["discover_sql"]
    assert '\'{"compression":"gzip","sample_size":20000}\' AS reader_options' in source["discovery"]["discover_sql"]
    assert set(tables) == {
        "origin_destination_main",
        "residence_area_characteristics",
        "workplace_area_characteristics",
    }

    expected_refs = {
        "origin_destination_main": "odd.census_lehd_lodes.latest.origin_destination_main",
        "residence_area_characteristics": "odd.census_lehd_lodes.latest.residence_area_characteristics",
        "workplace_area_characteristics": "odd.census_lehd_lodes.latest.workplace_area_characteristics",
    }
    for table_id, expected_ref in expected_refs.items():
        table = tables[table_id]
        validation = table["validations"][0]
        assert table["ref"] == expected_ref
        assert validation["id"] == expected_ref
        assert "compression = 'gzip'" in validation["direct_sql"]
        assert "LOAD open_data_duck;" in validation["odd_sql"]
        assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
        assert f"FROM {expected_ref}" in validation["odd_sql"]

    assert tables["origin_destination_main"]["columns_hint"]["w_geocode"] == "Workplace Census block GEOID."
    assert tables["residence_area_characteristics"]["columns_hint"]["h_geocode"] == "Home Census block GEOID."
    assert tables["workplace_area_characteristics"]["columns_hint"]["CFA01"].startswith("Jobs at firms age")
    assert "fixed alabama 2024 od main jt00 validation sample" in rendered_metadata
    assert "fixed alabama 2016 wac s000 jt00 validation sample" in rendered_metadata
    assert "state abbreviation" in rendered_metadata
    assert "parameterized lodes" in rendered_metadata
    assert "nonsampling error" in rendered_metadata


def test_project_census_cbp_uses_zipfs_county_csv_facade_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "census.cbp")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "U.S. Census Bureau County Business Patterns"
    assert source["license_url"] == "https://www.census.gov/about/policies/copyright.html"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-zip-member",
        "url": "https://www2.census.gov/programs-surveys/cbp/datasets/2023/cbp23co.zip",
    }
    assert source["discovery"] == {
        "namespace": "odd.census_cbp.latest",
        "discover_sql": (
            "SELECT 'county_business_patterns_county' AS name,\n"
            "       'read_csv_auto' AS reader,\n"
            "       'zip://https://www2.census.gov/programs-surveys/cbp/datasets/2023/cbp23co.zip/cbp23co.txt' AS path,\n"
            "       NULL AS layer,\n"
            '       \'{"header":true,"sample_size":20000}\' AS reader_options;\n'
        ),
    }
    assert table["id"] == "county_business_patterns_county"
    assert table["ref"] == "odd.census_cbp.latest.county_business_patterns_county"
    assert validation["id"] == table["ref"]
    assert "read_csv_auto(" in validation["direct_sql"]
    assert "cbp23co.zip/cbp23co.txt" in validation["direct_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    assert "FROM odd.census_cbp.latest.county_business_patterns_county" in validation["odd_sql"]
    assert "emp_nf" in validation["odd_sql"]
    assert "qp1_nf" in validation["odd_sql"]
    assert "ap_nf" in validation["odd_sql"]
    assert "n1000" in validation["odd_sql"]
    assert "fipstate = '02'" in validation["odd_sql"]
    assert "fipscty = '170'" in validation["odd_sql"]
    assert "naics = '------'" in validation["odd_sql"]
    assert table["columns_hint"]["naics"].startswith("NAICS industry code")
    assert table["columns_hint"]["emp"] == "Employment during the week of March 12."
    assert table["columns_hint"]["qp1"] == "First-quarter payroll in thousands of dollars."
    assert any("reference year" in item for item in table["ask_for"])
    assert any("geography level/file" in item for item in table["ask_for"])
    assert "community zipfs behind the facade" in rendered_metadata
    assert "2023 county csv as the latest smoke path" in rendered_metadata
    assert "payroll fields qp1 and ap are published in thousands" in rendered_metadata
    assert "noise/suppression flag columns" in rendered_metadata
    assert "matanuska" not in rendered_metadata


def test_project_cms_medicare_monthly_enrollment_uses_dcat_latest_csv_facade_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "cms.medicare-monthly-enrollment")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["source_type"] == "dcat"
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert table["id"] == "medicare_monthly_enrollment"
    assert table["ref"] == "odd.cms.latest.medicare_monthly_enrollment"
    assert validation["id"] == table["ref"]
    assert "read_json('https://data.cms.gov/data.json'" in validation["direct_sql"]
    assert "read_csv_auto(getvariable('cms_medicare_monthly_enrollment_csv_url'))" in validation["direct_sql"]
    assert "FROM odd.cms.latest.medicare_monthly_enrollment" in validation["odd_sql"]
    assert source["release"]["latest"] == {
        "method": "dcat-latest-csv",
        "url": "https://data.cms.gov/data.json",
    }
    assert source["discovery"] == {
        "namespace": "odd.cms.latest",
        "discover_sql": (
            "WITH datasets AS (\n"
            "  SELECT unnest(dataset) AS d\n"
            "  FROM read_json('https://data.cms.gov/data.json', maximum_object_size = 50000000)\n"
            "), distributions AS (\n"
            "  SELECT d.title AS title, d.modified AS modified, unnest(d.distribution) AS dist\n"
            "  FROM datasets\n"
            "  WHERE d.title LIKE 'Medicare Monthly Enrollment : %'\n"
            ")\n"
            "SELECT 'medicare_monthly_enrollment' AS name,\n"
            "       'read_csv_auto' AS reader,\n"
            "       dist.downloadURL AS path\n"
            "FROM distributions\n"
            "WHERE dist.format = 'CSV'\n"
            "  AND dist.downloadURL IS NOT NULL\n"
            "ORDER BY modified DESC, title DESC\n"
            "LIMIT 1;\n"
        ),
    }
    assert "geography level" in table["ask_for"]
    assert "enrollment measure columns" in table["ask_for"]
    assert "release-specific csv urls" in rendered_metadata
    assert "month values are names" in rendered_metadata
    assert "try_cast" in rendered_metadata
    assert "row_count=7" in rendered_metadata


def test_project_cms_medicare_physician_provider_service_uses_dcat_latest_csv_facade_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "cms.medicare-physician-provider-service")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["source_type"] == "dcat"
    assert source["license_url"] == "https://www.usa.gov/government-works"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert table["id"] == "medicare_physician_provider_service"
    assert table["ref"] == "odd.cms.latest.medicare_physician_provider_service"
    assert validation["id"] == table["ref"]
    assert "read_json('https://data.cms.gov/data.json'" in validation["direct_sql"]
    assert "read_csv_auto(getvariable('cms_medicare_physician_provider_service_csv_url'), sample_size = 20480)" in validation["direct_sql"]
    assert "FROM odd.cms.latest.medicare_physician_provider_service" in validation["odd_sql"]
    assert source["release"]["latest"] == {
        "method": "dcat-latest-csv",
        "url": "https://data.cms.gov/data.json",
    }
    assert source["discovery"] == {
        "namespace": "odd.cms.latest",
        "discover_sql": (
            "WITH datasets AS (\n"
            "  SELECT unnest(dataset) AS d\n"
            "  FROM read_json('https://data.cms.gov/data.json', maximum_object_size = 50000000)\n"
            "), distributions AS (\n"
            "  SELECT d.title AS title, d.modified AS modified, unnest(d.distribution) AS dist\n"
            "  FROM datasets\n"
            "  WHERE d.title LIKE 'Medicare Physician & Other Practitioners - by Provider and Service : %'\n"
            ")\n"
            "SELECT 'medicare_physician_provider_service' AS name,\n"
            "       'read_csv_auto' AS reader,\n"
            "       dist.downloadURL AS path\n"
            "FROM distributions\n"
            "WHERE dist.format = 'CSV'\n"
            "  AND dist.downloadURL IS NOT NULL\n"
            "ORDER BY modified DESC, title DESC\n"
            "LIMIT 1;\n"
        ),
    }
    expected_contract_columns = set(table["columns_hint"])
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        for column in expected_contract_columns:
            assert column in sql
        assert "sample_rows" not in sql
        assert "bene_sum" not in sql
        assert "ORDER BY Rndrng_NPI, Place_Of_Srvc" in sql
        assert "LIMIT 25" in sql

    assert "hcpcs code" in rendered_metadata
    assert "provider geography" in rendered_metadata
    assert "provider npi" in rendered_metadata
    assert "fee-for-service part b" in rendered_metadata
    assert "source-contract columns" in rendered_metadata


def test_project_nps_visitor_use_statistics_exposes_bounded_csv_facade_validations() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "nps.visitor-use-statistics")
    state_table, monthly_table = source["tables"]
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            state_table["description"],
            monthly_table["description"],
            "\n".join(state_table.get("ask_for", [])),
            "\n".join(state_table.get("warnings", [])),
            "\n".join(monthly_table.get("warnings", [])),
            state_table["validations"][0]["direct_sql"],
            state_table["validations"][0]["odd_sql"],
            monthly_table["validations"][0]["direct_sql"],
            monthly_table["validations"][0]["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "National Park Service Social Science Program"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/deed.en"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"]["method"] == "static-data-package"
    assert source["discovery"] == {
        "namespace": "odd.nps.latest",
        "discover_sql": (
            "SELECT 'state_monthly_visitor_stats' AS name,\n"
            "       'read_csv_auto' AS reader,\n"
            "       'https://irma.nps.gov/DataStore/DownloadFile/756960?Reference=2317666' AS path\n"
            "UNION ALL\n"
            "SELECT 'monthly_visitor_stats' AS name,\n"
            "       'read_csv_auto' AS reader,\n"
            "       'https://irma.nps.gov/DataStore/DownloadFile/756959?Reference=2317666' AS path;\n"
        ),
    }
    assert state_table["id"] == "state_monthly_visitor_stats"
    assert state_table["ref"] == "odd.nps.latest.state_monthly_visitor_stats"
    assert state_table["validations"][0]["id"] == "odd.nps.latest.state_monthly_visitor_stats"
    assert monthly_table["id"] == "monthly_visitor_stats"
    assert monthly_table["ref"] == "odd.nps.latest.monthly_visitor_stats"
    assert monthly_table["validations"][0]["id"] == "odd.nps.latest.monthly_visitor_stats"
    assert "read_csv_auto" in rendered_metadata
    assert "from odd.nps.latest.state_monthly_visitor_stats" in rendered_metadata
    assert "from odd.nps.latest.monthly_visitor_stats" in rendered_metadata
    assert "stateid = 'ak'" in rendered_metadata
    assert "unitcode = 'alag'" in rendered_metadata
    assert "compact nps visitor-use statistic codes" in rendered_metadata
    assert "tens of mb" in rendered_metadata


def test_project_usgs_gnis_uses_geopackage_domestic_names_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "usgs.gnis.domestic-names")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "U.S. Geological Survey / U.S. Board on Geographic Names"
    assert source["requirements"] == {"duckdb_extensions": ["spatial"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert table["id"] == "domestic_names"
    assert table["ref"] == "odd.usgs_gnis.latest.domestic_names"
    assert validation["id"] == table["ref"]
    assert "ST_Read(" in validation["direct_sql"]
    assert "layer = 'DomesticNames'" in validation["direct_sql"]
    assert "FROM odd.usgs_gnis.latest.domestic_names" in validation["odd_sql"]
    assert source["discovery"] == {
        "namespace": "odd.usgs_gnis.latest",
        "discover_sql": (
            "SELECT 'domestic_names' AS name,\n"
            "       'st_read' AS reader,\n"
            "       '/vsizip/vsicurl/https://prd-tnm.s3.amazonaws.com/StagedProducts/GeographicNames/FullModel/Gazetteer_AS_GPKG.zip/Gazetteer_AS_GPKG.gpkg' AS path,\n"
            "       'DomesticNames' AS layer;\n"
        ),
    }
    assert "state or territory" in table["ask_for"]
    assert "feature class" in table["ask_for"]
    assert "geopackage downloads contain multiple layers" in rendered_metadata
    assert "american samoa" in rendered_metadata
    assert "feature_id 1388627" in rendered_metadata
    assert "domesticnames" in rendered_metadata


def test_project_irs_soi_zip_code_income_exposes_static_csv_facade_validation() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "irs.soi.zip-code-income")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "Internal Revenue Service Statistics of Income Division"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-current-year-csv",
        "url": "https://www.irs.gov/pub/irs-soi/23zpallagi.csv",
        "resolve_sql": "SELECT '2023' AS release;\n",
    }
    assert source["release"]["pinned"]["duckdb_setting"] == "irs_soi_tax_year"
    assert source["discovery"]["namespace"] == "odd.irs_soi.latest"
    assert table["id"] == "individual_income_tax_zip_code_agi"
    assert table["ref"] == "odd.irs_soi.latest.individual_income_tax_zip_code_agi"
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('https://www.irs.gov/pub/irs-soi/23zpallagi.csv" in validation["direct_sql"]
    assert "FROM odd.irs_soi.latest.individual_income_tax_zip_code_agi" in validation["odd_sql"]
    assert "zipcode = '99501'" in validation["odd_sql"]
    assert "'read_csv_auto' AS reader" in source["discovery"]["discover_sql"]
    assert "'https://www.irs.gov/pub/irs-soi/' || tax_year_short || 'zpallagi.csv'" in source["discovery"][
        "discover_sql"
    ]
    assert "mailing zips, not census geographies" in rendered_metadata
    assert "thousands of dollars" in rendered_metadata
    assert "return counts" in rendered_metadata
    assert "agi-size classes" in rendered_metadata


def test_project_geonames_daily_dumps_stays_connector_blocked_until_remote_zip_schema_is_reliable() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "geonames.daily-dumps")
    table = source["tables"][0]
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
        ]
    ).casefold()

    assert source["status"] == "connector-blocked"
    assert source["source_type"] == "other"
    assert source["authority"] == "GeoNames"
    assert source["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert "requirements" not in source
    assert "release" not in source
    assert "discovery" not in source
    assert table["id"] == "cities500"
    assert "ref" not in table
    assert "validations" not in table
    assert "geonames populated-place records" in table["description"].casefold()
    assert "geonameid" in table["columns_hint"]
    assert "feature_code" in table["columns_hint"]
    assert "modification_date" in table["columns_hint"]
    assert any("dump name" in item for item in table["ask_for"])
    assert any("alternate names" in item for item in table["ask_for"])
    assert "zip archives containing tab-delimited text" in rendered_metadata
    assert "remote zip reader path" in rendered_metadata
    assert "source-contract canaries" in rendered_metadata
    assert "cities500.txt has no header row" in rendered_metadata
    assert "cc by 4.0" in rendered_metadata


def test_project_epa_aqs_airdata_uses_zipfs_behind_facades() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "epa.aqs-airdata")
    annual_table = next(table for table in source["tables"] if table["id"] == "annual_aqi_by_county")
    daily_table = next(table for table in source["tables"] if table["id"] == "daily_aqi_by_county")
    annual_validation = annual_table["validations"][0]
    daily_validation = daily_table["validations"][0]
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            annual_table["description"],
            daily_table["description"],
            "\n".join(annual_table.get("ask_for", [])),
            "\n".join(daily_table.get("ask_for", [])),
            "\n".join(annual_table.get("warnings", [])),
            "\n".join(daily_table.get("warnings", [])),
            "\n".join(annual_table.get("columns_hint", {}).values()),
            "\n".join(daily_table.get("columns_hint", {}).values()),
            annual_validation["direct_sql"],
            annual_validation["odd_sql"],
            daily_validation["direct_sql"],
            daily_validation["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Environmental Protection Agency Air Quality System / AirData"
    assert source["license_url"] == "https://www.epa.gov/web-policies-and-procedures/epa-disclaimers"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-zip-member",
        "url": "https://aqs.epa.gov/aqsweb/airdata/download_files.html",
    }
    assert source["discovery"]["namespace"] == "odd.epa_aqs.latest"
    assert annual_table["ref"] == "odd.epa_aqs.latest.annual_aqi_by_county"
    assert daily_table["ref"] == "odd.epa_aqs.latest.daily_aqi_by_county"
    assert annual_validation["id"] == annual_table["ref"]
    assert daily_validation["id"] == daily_table["ref"]
    assert "zip://https://aqs.epa.gov/aqsweb/airdata/annual_aqi_by_county_2025.zip/annual_aqi_by_county_2025.csv" in rendered_metadata
    assert "zip://https://aqs.epa.gov/aqsweb/airdata/daily_aqi_by_county_2025.zip/daily_aqi_by_county_2025.csv" in rendered_metadata
    assert "FROM odd.epa_aqs.latest.annual_aqi_by_county" in annual_validation["odd_sql"]
    assert "FROM odd.epa_aqs.latest.daily_aqi_by_county" in daily_validation["odd_sql"]
    assert "annual county-level aqi summaries" in rendered_metadata
    assert "daily county-level aqi observations" in rendered_metadata
    assert "maximum aqi value" in annual_table["columns_hint"]["Max AQI"].casefold()
    assert "pollutant parameter" in daily_table["columns_hint"]["Defining Parameter"].casefold()
    assert any("state or county filter" in item for item in annual_table["ask_for"])
    assert any("date range" in item for item in daily_table["ask_for"])
    assert "zip archives containing csv files" in rendered_metadata
    assert "community zipfs behind the facade" in rendered_metadata
    assert "epa disclaimer" in rendered_metadata


def test_project_gdelt_events_uses_zipfs_behind_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "gdelt.events")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "GDELT Project"
    assert source["license_url"] == "https://www.gdeltproject.org/about.html#termsofuse"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-zip-member",
        "url": "http://data.gdeltproject.org/gdeltv2/20240101000000.export.CSV.zip",
    }
    assert source["discovery"]["namespace"] == "odd.gdelt.latest"
    assert table["id"] == "events"
    assert table["ref"] == "odd.gdelt.latest.events"
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('zip://http://data.gdeltproject.org/gdeltv2/20240101000000.export.csv.zip" in validation[
        "direct_sql"
    ].casefold()
    assert "LOAD open_data_duck;" in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    assert "FROM odd.gdelt.latest.events" in validation["odd_sql"]
    assert "Actor1CountryCode" in validation["odd_sql"]
    assert "ActionGeo_Lat" in validation["odd_sql"]
    assert "SOURCEURL" in validation["odd_sql"]
    assert "GLOBALEVENTID = 1149157552" in validation["odd_sql"]
    assert "read_csv_auto" in source["discovery"]["discover_sql"]
    assert "zip://http://data.gdeltproject.org/gdeltv2/20240101000000." in source["discovery"]["discover_sql"]
    assert "'exp' || 'ort.CSV.zip/20240101000000.'" in source["discovery"]["discover_sql"]
    assert '"delim":"\\t"' in source["discovery"]["discover_sql"]
    assert '"null_padding":true' in source["discovery"]["discover_sql"]
    assert '"GLOBALEVENTID":"BIGINT"' in source["discovery"]["discover_sql"]
    assert "coded global event" in table["description"].casefold()
    assert "CAMEO event code" in table["columns_hint"]["EventCode"]
    assert "Source article URL" in table["columns_hint"]["SOURCEURL"]
    assert any("UTC 15-minute export timestamp" in item for item in table["ask_for"])
    assert "zip archives containing tab-delimited csv files" in rendered_metadata
    assert "community zipfs behind the facade" in rendered_metadata
    assert "unlimited academic, commercial, and governmental use" in rendered_metadata
    assert "cite the gdelt project" in rendered_metadata


def test_project_bts_border_crossing_entry_exposes_api_backed_socrata_facade_validation() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "bts.border-crossing-entry")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["source_type"] == "socrata"
    assert source["authority"] == (
        "U.S. Department of Transportation Bureau of Transportation Statistics / "
        "U.S. Customs and Border Protection"
    )
    assert source["license_url"] == "https://www.bts.gov/web-policies-and-notices"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-soda-export",
        "url": "https://data.bts.gov/resource/keg4-3bc2.csv",
    }
    assert source["discovery"]["namespace"] == "odd.bts.latest"
    assert "keg4-3bc2.csv?$select=border,port_name,state,port_code,date,measure,value" in source["discovery"][
        "discover_sql"
    ]
    assert "'open_data_api_query' AS reader" in source["discovery"]["discover_sql"]
    assert "&$where={where}&$order=:id' AS path" in source["discovery"]["discover_sql"]
    assert "$limit" not in source["discovery"]["discover_sql"]
    assert table["api"]["filters"]["date"] == {"type": "timestamp", "required": True}
    assert table["api"]["columns"]["date"] == "TIMESTAMP"
    assert table["api"]["columns"]["port_code"] == "VARCHAR"
    assert "date = TIMESTAMP '2026-10-01'" in table["pushed_filter"]["narrow"]
    assert table["id"] == "border_crossing_entry"
    assert table["ref"] == "odd.bts.latest.border_crossing_entry"
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('https://data.bts.gov/resource/keg4-3bc2.csv" in validation["direct_sql"]
    assert "2026-10-01T00:00:00.000" in validation["direct_sql"]
    assert "FROM odd.bts.latest.border_crossing_entry\nWHERE date = TIMESTAMP '2026-10-01'" in validation["odd_sql"]
    assert "all_varchar = true" in validation["direct_sql"]
    assert "row_count" not in validation["odd_sql"]
    assert "total_value" not in validation["odd_sql"]
    for column in ("border", "port_name", "state", "port_code", "date", "measure", "value", "latitude", "longitude"):
        assert column in validation["direct_sql"]
        assert column in validation["odd_sql"]
    assert "border" in table["columns_hint"]
    assert "value" in table["columns_hint"]
    assert any("measure type" in item for item in table["ask_for"])
    assert any("row_count=505" in warning for warning in table["warnings"])
    assert "monthly inbound land-border crossing counts" in rendered_metadata
    assert "inbound-only crossings into the united states" in rendered_metadata
    assert "public domain" in rendered_metadata
    assert "u.s. dot web policies" in rendered_metadata


def test_project_bts_transtats_on_time_performance_uses_zipfs_behind_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "bts.transtats-on-time-performance")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "U.S. Department of Transportation Bureau of Transportation Statistics / TranStats"
    assert source["license_url"] == "https://www.transportation.gov/web-policies"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-zip-member",
        "url": "https://transtats.bts.gov/PREZIP/On_Time_Reporting_Carrier_On_Time_Performance_1987_present_2026_9.zip",
    }
    assert source["discovery"]["namespace"] == "odd.bts_transtats.latest"
    assert table["id"] == "on_time_performance"
    assert table["ref"] == "odd.bts_transtats.latest.on_time_performance"
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('zip://https://transtats.bts.gov/prezip/on_time_reporting_carrier" in validation[
        "direct_sql"
    ].casefold()
    assert "LOAD open_data_duck;" in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in validation["odd_sql"]
    assert "FROM odd.bts_transtats.latest.on_time_performance" in validation["odd_sql"]
    assert "FlightDate = DATE '2026-09-09'" in validation["odd_sql"]
    assert "Reporting_Airline = 'DL'" in validation["odd_sql"]
    assert "read_csv_auto" in source["discovery"]["discover_sql"]
    assert "zip://https://transtats.bts.gov/PREZIP/On_Time_Reporting_Carrier" in source["discovery"]["discover_sql"]
    assert '"all_varchar":false' in source["discovery"]["discover_sql"]
    assert '"ignore_errors":true' in source["discovery"]["discover_sql"]
    assert "scheduled passenger flight segment" in table["description"].casefold()
    assert "FlightDate" in table["columns_hint"]
    assert "ArrDelay" in table["columns_hint"]
    assert "LateAircraftDelay" in table["columns_hint"]
    assert any("year and month" in item for item in table["ask_for"])
    assert any("date range" in item for item in table["ask_for"])
    assert "zip archives containing wide csv files" in rendered_metadata
    assert "community zipfs behind the facade" in rendered_metadata
    assert "september 2026 smoke month" in rendered_metadata
    assert "u.s. dot web policies" in rendered_metadata


def test_project_arcgis_census_tigerweb_state_county_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "arcgis.census.tigerweb.state-county")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["source_type"] == "arcgis"
    assert source["authority"] == "U.S. Census Bureau"
    assert source["license_url"] == "https://www.census.gov/data/developers/about/terms-of-service.html"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-arcgis-rest-query",
        "url": "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1",
    }
    assert source["discovery"]["namespace"] == "odd.census_tigerweb.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "county_boundaries"
    assert table["ref"] == "odd.census_tigerweb.latest.county_boundaries"
    assert validation["id"] == table["ref"]
    assert "read_json('https://tigerweb.geo.census.gov" in validation["direct_sql"]
    assert "FROM odd.census_tigerweb.latest.county_boundaries" in validation["odd_sql"]
    assert "returngeometry=false" in rendered_metadata
    assert "generalized county polygons" in rendered_metadata


def test_project_fema_nfhl_flood_hazard_zones_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "arcgis.fema.nfhl.flood-hazard-zones")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["source_type"] == "arcgis"
    assert source["authority"] == "Federal Emergency Management Agency"
    assert source["license_url"] == "https://www.fema.gov/about/openfema/terms-conditions"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-arcgis-rest-query",
        "url": "https://services8.arcgis.com/yZMpWjUY470LlO5I/arcgis/rest/services/fema_nfhl/FeatureServer/0",
    }
    assert source["discovery"]["namespace"] == "odd.fema_nfhl.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "flood_hazard_zones"
    assert table["ref"] == "odd.fema_nfhl.latest.flood_hazard_zones"
    assert validation["id"] == table["ref"]
    assert "read_json('https://services8.arcgis.com/yZMpWjUY470LlO5I" in validation["direct_sql"]
    assert "FROM odd.fema_nfhl.latest.flood_hazard_zones" in validation["odd_sql"]
    assert "returngeometry=false" in rendered_metadata
    assert "not a substitute for official fema flood determinations" in rendered_metadata


def test_project_usgs_national_map_contours_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "arcgis.usgs.national-map-contours")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["source_type"] == "arcgis"
    assert source["authority"] == "U.S. Geological Survey"
    assert source["license_url"] == "https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-arcgis-rest-query",
        "url": "https://carto.nationalmap.gov/arcgis/rest/services/contours/MapServer/4",
    }
    assert source["discovery"]["namespace"] == "odd.usgs_contours.latest"
    assert "'sql' AS reader" in source["discovery"]["discover_sql"]
    assert table["id"] == "contours"
    assert table["ref"] == "odd.usgs_contours.latest.contours"
    assert validation["id"] == table["ref"]
    assert "read_json('https://carto.nationalmap.gov" in validation["direct_sql"]
    assert "FROM odd.usgs_contours.latest.contours" in validation["odd_sql"]
    assert "returngeometry=false" in rendered_metadata


def test_project_openstreetmap_planet_extracts_uses_raw_element_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "openstreetmap.planet-extracts")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "OpenStreetMap Foundation / OpenStreetMap contributors"
    assert source["license_url"] == "https://www.openstreetmap.org/copyright"
    assert source["requirements"] == {"duckdb_extensions": ["spatial"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["discovery"]["namespace"] == "odd.openstreetmap.latest"
    assert source["release"]["latest"]["method"] == "static-geofabrik-smoke"
    assert table["id"] == "raw_elements"
    assert table["ref"] == "odd.openstreetmap.latest.raw_elements"
    assert validation["id"] == table["ref"]
    assert "odbl" in rendered_metadata
    assert "share-alike" in rendered_metadata
    assert ".osm.pbf" in rendered_metadata
    assert "st_readosm" in rendered_metadata
    assert "raw pbf elements" in rendered_metadata
    assert "not a normalized map feature" in rendered_metadata


def test_project_fec_campaign_finance_bulk_stays_connector_blocked_without_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "fec.campaign-finance-bulk")
    table = source["tables"][0]
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
        ]
    ).casefold()

    assert source["status"] == "connector-blocked"
    assert source["source_type"] == "other"
    assert source["authority"] == "Federal Election Commission"
    assert source["license_url"] == "https://www.fec.gov/about/privacy-and-security-policy/"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert "discovery" not in source
    assert "release" not in source
    assert table["id"] == "candidate_master"
    assert "ref" not in table
    assert "validations" not in table
    assert set(table["columns_hint"]) >= {"cand_id", "cand_name", "cand_office", "cand_pcc"}
    assert "zip archives" in rendered_metadata
    assert "pipe-delimited" in rendered_metadata
    assert "etag change" in rendered_metadata
    assert "canonical .gov url" in rendered_metadata
    assert "individual contribution" in rendered_metadata


def test_project_commoncrawl_web_crawl_archives_uses_cdx_index_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "commoncrawl.web-crawl-archives")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "Common Crawl Foundation"
    assert source["license_url"] == "https://commoncrawl.org/terms-of-use/"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["discovery"]["namespace"] == "odd.commoncrawl.latest"
    assert "'read_json_auto' AS reader" in source["discovery"]["discover_sql"]
    assert '"columns"' in source["discovery"]["discover_sql"]
    assert '"mime-detected":"VARCHAR"' in source["discovery"]["discover_sql"]
    assert '"offset":"VARCHAR"' in source["discovery"]["discover_sql"]
    assert source["release"]["latest"]["method"] == "static-cdx-index-smoke"
    assert table["id"] == "cdx_index_records"
    assert table["ref"] == "odd.commoncrawl.latest.cdx_index_records"
    assert validation["id"] == table["ref"]
    assert '"offset"' in validation["direct_sql"]
    assert '"mime-detected"' in validation["direct_sql"]
    assert '"offset"' in validation["odd_sql"]
    assert '"mime-detected"' in validation["odd_sql"]
    assert "LOAD open_data_duck" in validation["odd_sql"]
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck)" in validation["odd_sql"]
    assert "warc" in rendered_metadata
    assert "wet" in rendered_metadata
    assert "wat" in rendered_metadata
    assert "read_json_auto" in rendered_metadata
    assert "cdx index" in rendered_metadata
    assert "crawled page content" in rendered_metadata
    assert "privacy" in rendered_metadata


def test_project_usda_fooddata_central_uses_api_facade_while_download_zip_remains_blocked() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "usda.fooddata-central")
    tables = {table["id"]: table for table in source["tables"]}
    validations = {table_id: table["validations"][0] for table_id, table in tables.items()}
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            "\n".join(table["description"] for table in tables.values()),
            "\n".join("\n".join(table.get("ask_for", [])) for table in tables.values()),
            "\n".join("\n".join(table.get("warnings", [])) for table in tables.values()),
            "\n".join("\n".join(table.get("columns_hint", {}).values()) for table in tables.values()),
            "\n".join(validation["direct_sql"] for validation in validations.values()),
            "\n".join(validation["odd_sql"] for validation in validations.values()),
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Department of Agriculture Agricultural Research Service FoodData Central"
    assert source["license_url"] == "https://creativecommons.org/publicdomain/zero/1.0/"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["auth"] == {
        "type": "api_key",
        "required": True,
        "duckdb_setting": "odd_usda_fdc_api_key",
        "env_var": "USDA_FDC_API_KEY",
        "placeholder": "{api_key}",
        "query_parameter": "api_key",
        "url": "https://fdc.nal.usda.gov/api-key-signup",
        "custom_user_agent": "open-data-duck/dev",
    }
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["discovery"]["namespace"] == "odd.usda_fooddata.latest"
    assert source["release"]["latest"]["method"] == "static-foundation-foods-api-sample"
    assert set(tables) == {"foundation_foods_food", "foundation_foods_food_nutrient", "foundation_foods_nutrient"}
    for table in tables.values():
        assert table["ref"].startswith("odd.usda_fooddata.latest.")
        assert table["validations"][0]["id"] == table["ref"]
        assert "api.nal.usda.gov/fdc/v1/foods/list" in table["validations"][0]["direct_sql"]
        assert table["ref"] in table["validations"][0]["odd_sql"]
    assert "fooddata central" in rendered_metadata
    assert "public domain" in rendered_metadata
    assert "cc0" in rendered_metadata
    assert "fdc_id" in rendered_metadata
    assert "food_nutrient" in rendered_metadata
    assert "api key" in rendered_metadata
    assert "remote zip-member reader problem" in rendered_metadata
    assert "not yet a general parameterized fooddata central api table" in rendered_metadata


def test_project_bls_qcew_annual_singlefile_uses_zipfs_csv_facade_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "bls.qcew-annual-singlefile")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "U.S. Bureau of Labor Statistics Quarterly Census of Employment and Wages"
    assert source["license_url"] == "https://www.bls.gov/bls/linksite.htm"
    assert source["requirements"] == {"duckdb_extensions": [{"name": "zipfs", "repository": "community"}]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-zip-member",
        "url": "https://data.bls.gov/cew/data/files/2025/csv/2025_annual_singlefile.zip",
    }
    assert source["discovery"] == {
        "namespace": "odd.bls_qcew.latest",
        "discover_sql": (
            "SELECT 'annual_singlefile' AS name,\n"
            "       'read_csv_auto' AS reader,\n"
            "       'zip://https://data.bls.gov/cew/data/files/2025/csv/2025_annual_singlefile.zip/2025.annual.singlefile.csv' AS path,\n"
            "       NULL AS layer,\n"
            '       \'{"all_varchar":false,"ignore_errors":true}\' AS reader_options;\n'
        ),
    }
    assert table["id"] == "annual_singlefile"
    assert table["ref"] == "odd.bls_qcew.latest.annual_singlefile"
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('zip://https://data.bls.gov/cew/data/files/2025/csv/2025_annual_singlefile.zip" in validation[
        "direct_sql"
    ]
    assert "FROM odd.bls_qcew.latest.annual_singlefile" in validation["odd_sql"]
    assert "area_fips = '01000'" in validation["odd_sql"]
    assert "industry_code = '10'" in validation["odd_sql"]
    assert "year = 2025" in validation["odd_sql"]
    assert table["columns_hint"]["annual_avg_estabs"] == "Annual average number of establishments."
    assert table["columns_hint"]["total_annual_wages"] == "Total annual wages in dollars."
    assert any("area FIPS" in item for item in table["ask_for"])
    assert any("annual single-file" in item for item in table["ask_for"])
    assert "community zipfs behind the facade" in rendered_metadata
    assert "2025 annual singlefile zip" in rendered_metadata
    assert "multiple layouts and historical formats" in rendered_metadata
    assert "cite bls qcew" in rendered_metadata


def test_project_bls_ces_timeseries_exposes_fixed_api_smoke_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "bls.ces-timeseries")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "U.S. Bureau of Labor Statistics Current Employment Statistics"
    assert source["license_url"] == "https://www.bls.gov/bls/linksite.htm"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert source["release"]["latest"] == {
        "method": "static-api-smoke",
        "url": "https://api.bls.gov/publicAPI/v2/timeseries/data/CEU0000000001?startyear=2024&endyear=2024",
    }
    assert source["discovery"] == {
        "namespace": "odd.bls_ces_timeseries.latest",
        "discover_sql": (
            "SELECT 'series_observations' AS name,\n"
            "       'sql' AS reader,\n"
            "       'WITH raw AS (\n"
            "          SELECT json(content) AS j\n"
            "          FROM read_text(''https://api.bls.gov/publicAPI/v2/timeseries/data/CEU0000000001?startyear=2024&endyear=2024'')\n"
            "        ), observations AS (\n"
            "          SELECT json_extract_string(j, ''$.Results.series[0].seriesID'') AS series_id,\n"
            "                 d.value AS observation\n"
            "          FROM raw,\n"
            "          UNNEST(json_extract(j, ''$.Results.series[0].data'')::JSON[]) AS d(value)\n"
            "        )\n"
            "        SELECT series_id,\n"
            "               json_extract_string(observation, ''$.year'') AS year,\n"
            "               json_extract_string(observation, ''$.period'') AS period,\n"
            "               json_extract_string(observation, ''$.periodName'') AS period_name,\n"
            "               TRY_CAST(json_extract_string(observation, ''$.value'') AS BIGINT) AS employees_thousands\n"
            "        FROM observations' AS path;\n"
        ),
    }
    assert table["id"] == "series_observations"
    assert table["ref"] == "odd.bls_ces_timeseries.latest.series_observations"
    assert validation["id"] == table["ref"]
    assert "from odd.bls_ces_timeseries.latest.series_observations" in rendered_metadata
    assert "total nonfarm all-employees 2024 smoke sample" in rendered_metadata
    assert "parameterized ces series ids" in rendered_metadata
    assert "rate-limit unauthenticated requests" in rendered_metadata
    assert "try_cast" in rendered_metadata
    assert any("seasonally adjusted" in item for item in table["ask_for"])
    assert table["columns_hint"]["series_id"] == "CES series identifier such as CEU0000000001 for total nonfarm all employees."


def test_project_bls_laus_series_observations_exposes_fixed_api_smoke_facade() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "bls.laus-series-observations")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "U.S. Bureau of Labor Statistics Local Area Unemployment Statistics"
    assert source["license_url"] == "https://www.bls.gov/bls/linksite.htm"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert source["release"]["latest"] == {
        "method": "static-api-smoke",
        "url": "https://api.bls.gov/publicAPI/v2/timeseries/data/LASST020000000000003",
    }
    assert source["discovery"] == {
        "namespace": "odd.bls_laus.latest",
        "discover_sql": (
            "SELECT 'series_observations' AS name,\n"
            "       'sql' AS reader,\n"
            "       'WITH raw AS (\n"
            "          SELECT json(content) AS j\n"
            "          FROM read_text(''https://api.bls.gov/publicAPI/v2/timeseries/data/LASST020000000000003'')\n"
            "        ), observations AS (\n"
            "          SELECT json_extract_string(j, ''$.Results.series[0].seriesID'') AS series_id,\n"
            "                 d.value AS observation\n"
            "          FROM raw,\n"
            "          UNNEST(json_extract(j, ''$.Results.series[0].data'')::JSON[]) AS d(value)\n"
            "        )\n"
            "        SELECT series_id,\n"
            "               json_extract_string(observation, ''$.year'') AS year,\n"
            "               json_extract_string(observation, ''$.period'') AS period,\n"
            "               json_extract_string(observation, ''$.periodName'') AS period_name,\n"
            "               TRY_CAST(json_extract_string(observation, ''$.value'') AS DOUBLE) AS unemployment_rate\n"
            "        FROM observations' AS path;\n"
        ),
    }
    assert table["ref"] == "odd.bls_laus.latest.series_observations"
    assert validation["id"] == table["ref"]
    assert "from odd.bls_laus.latest.series_observations" in rendered_metadata
    assert "alaska statewide unemployment-rate smoke sample" in rendered_metadata
    assert "parameterized laus series ids" in rendered_metadata
    assert "rate-limit unauthenticated requests" in rendered_metadata
    assert "try_cast" in rendered_metadata
    assert any("area and measure selection" in item for item in table["ask_for"])


def test_project_eurostat_dissemination_api_exposes_bounded_jsonstat_facade_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "eurostat.dissemination-api")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["authority"] == "Eurostat / European Commission"
    assert source["license_url"] == "https://ec.europa.eu/eurostat/en/help/copyright-notice"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert table["id"] == "demo_pjan"
    assert table["ref"] == "odd.eurostat.latest.demo_pjan"
    assert validation["id"] == table["ref"]
    assert "read_json_auto('https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/demo_pjan" in validation["direct_sql"]
    assert "FROM odd.eurostat.latest.demo_pjan" in validation["odd_sql"]
    assert source["release"]["latest"] == {
        "method": "static-jsonstat-api-sample",
        "url": "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/demo_pjan",
    }
    assert source["discovery"] == {
        "namespace": "odd.eurostat.latest",
        "discover_sql": (
            "SELECT 'demo_pjan' AS name,\n"
            "       'read_json_auto' AS reader,\n"
            "       'https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/demo_pjan?geo=DE&sex=T&age=TOTAL&time=2023' AS path;\n"
        ),
    }
    assert any("dataset code" in item for item in table["ask_for"])
    assert any("dimension filters" in item for item in table["ask_for"])
    assert "raw json-stat smoke sample" in rendered_metadata
    assert "dimension-flattening recipe" in rendered_metadata
    assert "geo=de" in rendered_metadata
    assert "sex=t" in rendered_metadata
    assert "age=total" in rendered_metadata
    assert "time=2023" in rendered_metadata
    assert "value.\"0\"" in rendered_metadata
    assert "load stac" not in rendered_metadata
    assert "install stac" not in rendered_metadata


def test_project_noaa_coops_water_level_observations_uses_parameterized_public_csv_api_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "noaa.coops.water-level-observations")
    table = source["tables"][0]
    rendered_metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
            table["validations"][0]["direct_sql"],
            table["validations"][0]["odd_sql"],
            source["discovery"]["discover_sql"],
        ]
    ).casefold()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"] == "NOAA National Ocean Service Center for Operational Oceanographic Products and Services"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert table["id"] == "hourly_heights"
    assert table["ref"] == "odd.noaa_coops.latest.hourly_heights"
    assert table["validations"][0]["id"] == "odd.noaa_coops.latest.hourly_heights"
    assert "read_csv_auto" in table["validations"][0]["direct_sql"]
    assert "FROM odd.noaa_coops.latest.hourly_heights" in table["validations"][0]["odd_sql"]
    assert source["discovery"] == {
        "namespace": "odd.noaa_coops.latest",
        "discover_sql": (
            "SELECT 'hourly_heights' AS name,\n"
            "       'read_csv_auto' AS reader,\n"
            "       'https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?begin_date=20200101&end_date=20200102&station=8518750&product=hourly_height&datum=MLLW&time_zone=gmt&units=metric&format=csv&application=open_data_duck' AS path;\n"
        ),
    }
    assert "station id" in table["ask_for"]
    assert "datum" in table["ask_for"]
    assert "parameterized api endpoint" in rendered_metadata
    assert "date-range limits" in rendered_metadata
    assert "preliminary and verified products differ" in rendered_metadata
    assert "api.tidesandcurrents.noaa.gov/api/prod/datagetter" in rendered_metadata
    assert "station=8518750" in rendered_metadata
    assert "product=hourly_height" in rendered_metadata
    assert "datum=mllw" in rendered_metadata
    assert "48 hourly rows" in rendered_metadata
    assert "load stac" not in rendered_metadata
    assert "install stac" not in rendered_metadata


def test_project_nasa_exoplanet_archive_uses_bounded_tap_csv_facade_metadata() -> None:
    registry = load_project_registry()
    source = next(source for source in registry["sources"] if source["id"] == "nasa.exoplanet-archive.pscomppars")
    table = source["tables"][0]
    validation = table["validations"][0]
    rendered_metadata = "\n".join(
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
    assert source["license_url"] == "https://exoplanetarchive.ipac.caltech.edu/docs/acknowledge.html"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert table["id"] == "planetary_systems_composite"
    assert table["ref"] == "odd.nasa_exoplanet_archive.latest.planetary_systems_composite"
    assert validation["id"] == table["ref"]
    assert "read_csv_auto('https://exoplanetarchive.ipac.caltech.edu/TAP/sync" in validation["direct_sql"]
    assert "FROM odd.nasa_exoplanet_archive.latest.planetary_systems_composite" in validation["odd_sql"]
    assert source["discovery"] == {
        "namespace": "odd.nasa_exoplanet_archive.latest",
        "discover_sql": (
            "SELECT 'planetary_systems_composite' AS name,\n"
            "       'read_csv_auto' AS reader,\n"
            "       'https://exoplanetarchive.ipac.caltech.edu/TAP/sync?query=select%20pl_name%2Chostname%2Cdiscoverymethod%2Cdisc_year%2Cpl_rade%2Cpl_bmasse%20from%20pscomppars%20order%20by%20pl_name&format=csv' AS path;\n"
        ),
    }
    assert "planet name or host name" in table["ask_for"]
    assert any("whether composite defaults are acceptable" in item for item in table["ask_for"])
    assert "tap queries must stay bounded" in rendered_metadata
    assert "select=* full-table scans" in rendered_metadata
    assert "kepler-22 b" in rendered_metadata
    assert "pl_rade=2.1" in rendered_metadata
    assert "pscomppars" in rendered_metadata


def test_search_sources_matches_terms_and_filters(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    matches = search_sources(registry_path, "example parquet", source_type="parquet", status="candidate")

    assert [source.id for source in matches] == ["example.source"]


def test_search_sources_matches_table_first_metadata(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    matches = search_sources(registry_path, "fixture rows")

    assert [source.id for source in matches] == ["example.source"]


def test_source_ai_dict_exposes_table_metadata_without_sql_by_default(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    source = find_source(registry_path, "example.source")

    assert source is not None
    payload = source.to_ai_dict(include_sql=False)

    assert payload["tables"][0]["validations"][0]["id"] == "odd.example.latest.rows"
    assert payload["queryable"] is True
    assert payload["tables"][0]["ai_capabilities"]["grain"] == "one fixture row"
    assert "direct_sql" not in payload["tables"][0]["validations"][0]
    assert "odd_sql" not in payload["tables"][0]["validations"][0]
    assert "duckdb" not in payload


def test_render_ai_catalog_maps_schema_org_and_odd_capabilities(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    source = find_source(registry_path, "example.source")

    assert source is not None
    catalog = yaml.safe_load(render_ai_catalog_json([source]))
    dataset = catalog["dataset"][0]
    table = dataset["hasPart"][0]

    assert catalog["@type"] == "DataCatalog"
    assert dataset["license"] == "https://example.com/license"
    assert table["@type"] == "Dataset"
    assert table["spatialCoverage"] == "fixture space"
    assert table["variableMeasured"][0]["name"] == "fixture value"
    assert table["odd:aiCapabilities"]["safe_operations"] == ["rank", "compare"]
    assert table["odd:aiCapabilities"]["missing_for_questions"][0]["missing_source_families"] == ["production source"]


def test_render_index_outputs_pretty_text_markdown_and_json(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    source = find_source(registry_path, "example.source")

    assert source is not None
    text = render_index_text([source])
    markdown = render_index_markdown([source])
    json_output = render_index_json([source])

    assert "Open Data Duck source index" in text
    assert "Example source (candidate, queryable)" in text
    assert "Example rows" in text
    assert "### `example.source`" in markdown
    assert "Queryable facade: `yes`" in markdown
    assert "Ask for: limit" in markdown
    assert "Warnings: Fixture only." in markdown
    assert "SELECT id FROM odd.example.latest.rows" in markdown
    assert "release: `latest`" in markdown
    assert "source_release: `2026-01`" in markdown
    assert '\"source_count\": 1' in json_output


def test_render_source_detail_includes_table_usage_and_validation_sql(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    source = find_source(registry_path, "example.source")

    assert source is not None
    detail = render_source_detail(source)

    assert "Ask for: limit" in detail
    assert "Queryable: yes" in detail
    assert "Warnings: Fixture only." in detail
    assert "Columns: id: Stable fixture row id." in detail
    assert "Validation: odd.example.latest.rows" in detail
    assert "release: latest" in detail
    assert "source_release: 2026-01" in detail
    assert "SELECT id FROM odd.example.latest.rows" in detail


def test_table_level_validations_drive_rendered_sql(tmp_path: Path) -> None:
    registry = yaml.safe_load(yaml.safe_dump(MINIMAL_REGISTRY))
    registry_path, schema_path = write_registry(tmp_path, registry)

    assert validate_registry(registry_path, schema_path) == []
    source_obj = find_source(registry_path, "minimal.source")

    assert source_obj is not None
    assert render_source_sql(source_obj) == "SELECT id FROM odd.minimal.latest.rows ORDER BY id LIMIT 5;\n"


def test_write_index_artifacts_creates_markdown_without_json_duplicate(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    output_dir = tmp_path / "docs"

    paths = write_index_artifacts(registry_path, output_dir)

    assert {path.name for path in paths} == {"index.md"}
    assert "Example rows" in (output_dir / "index.md").read_text(encoding="utf-8")
    assert not (output_dir / "index.json").exists()


def test_mcp_server_module_is_import_safe_and_returns_tool_payloads(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    mcp_server = importlib.import_module("odd.mcp_server")

    search_payload = mcp_server.search_registry("fixture", registry_path=registry_path)
    source_payload = mcp_server.get_registry_source("example.source", registry_path=registry_path, include_sql=False)
    sql_payload = mcp_server.get_registry_source_sql("example.source", registry_path=registry_path)

    assert search_payload["count"] == 1
    assert source_payload["tables"][0]["id"] == "rows"
    assert "odd.example.latest.rows" in sql_payload["sql"]
    assert "read_parquet" not in sql_payload["sql"]


def test_search_sources_requires_all_terms(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    matches = search_sources(registry_path, "example absent")

    assert matches == []


def test_find_source_returns_source_by_id(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    source = find_source(registry_path, "example.source")

    assert source is not None
    assert source.name == "Example source"


def test_render_source_sql_prefers_validation_odd_sql_as_example(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    source = find_source(registry_path, "example.source")

    assert source is not None
    sql = render_source_sql(source)

    assert sql == "SELECT id FROM odd.example.latest.rows ORDER BY id LIMIT 5;\n"
    assert "read_parquet" not in sql


def test_render_source_sql_validation_prints_direct_and_odd_pair(tmp_path: Path) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    source = find_source(registry_path, "example.source")

    assert source is not None
    sql = render_source_sql(source, validation=True, include_install=False)

    assert "direct DuckDB control for odd.example.latest.rows" in sql
    assert "-- release: latest" in sql
    assert "-- source_release: 2026-01" in sql
    assert "FROM read_parquet" in sql
    assert "ODD facade example for odd.example.latest.rows" in sql
    assert "FROM odd.example.latest.rows" in sql


def test_cli_search_prints_matching_sources(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    exit_code = main(["search", "example", "--registry", str(registry_path)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "example.source" in output
    assert "Example source" in output


def test_cli_index_prints_pretty_source_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    exit_code = main(["index", "--registry", str(registry_path)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "Open Data Duck source index" in output
    assert "example.source" in output


def test_cli_show_prints_source_detail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    exit_code = main(["show", "example.source", "--registry", str(registry_path)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "Validation: odd.example.latest.rows" in output
    assert "Example rows" in output


def test_cli_generate_index_writes_markdown_docs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)
    output_dir = tmp_path / "docs"

    exit_code = main(["generate-index", "--registry", str(registry_path), "--output-dir", str(output_dir)])

    assert exit_code == 0
    assert "index.md" in capsys.readouterr().out
    assert (output_dir / "index.md").exists()
    assert not (output_dir / "index.json").exists()


def test_cli_search_exits_nonzero_when_no_sources_match(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    exit_code = main(["search", "absent", "--registry", str(registry_path)])

    assert exit_code == 1
    assert "No registry sources matched" in capsys.readouterr().out


def test_cli_sql_prints_source_query(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    exit_code = main(["sql", "example.source", "--registry", str(registry_path)])

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "odd.example.latest.rows" in output
    assert "read_parquet" not in output


def test_cli_sql_exits_nonzero_for_unknown_source(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry_path, _schema_path = write_registry(tmp_path, VALID_REGISTRY)

    exit_code = main(["sql", "missing.source", "--registry", str(registry_path)])

    assert exit_code == 1
    assert "Source not found: missing.source" in capsys.readouterr().out


LATEST_TABLES = {
    "overture.maps.release": ("overture_release", "odd.overturemaps.latest"),
    "noaa.ncei.storm-events": ("noaa_storm_events_year", "odd.noaa.latest"),
    "aws.noaa-ghcn-daily": ("noaa_ghcn_year", "odd.noaa.latest"),
    "noaa.nclimgrid-epinoaa": ("noaa_nclimgrid_epinoaa_month", "odd.noaa_nclimgrid.latest"),
    "naturalearth.rivers-lake-centerlines": (
        "naturalearth_rivers_lake_centerlines_scale",
        "odd.naturalearth_rivers_lake_centerlines.latest",
    ),
}


def test_release_versioned_sources_declare_resolve_sql_and_table_discovery() -> None:
    registry = load_project_registry()
    by_id = {source["id"]: source for source in registry["sources"]}

    for source_id, (pin_variable, namespace) in LATEST_TABLES.items():
        source = by_id[source_id]
        latest = source["release"]["latest"]
        assert latest["resolve_sql"].strip(), source_id
        assert latest["url"] in latest["resolve_sql"], source_id
        assert source["release"]["pinned"]["duckdb_setting"] == pin_variable
        discovery = source["discovery"]
        assert discovery["namespace"] == namespace
        assert re.fullmatch(r"odd\.[a-z0-9_]+\.[a-z0-9_]+", discovery["namespace"])
        assert "{release}" in discovery["discover_sql"], source_id
        assert re.search(r"\bAS name\b", discovery["discover_sql"]), source_id
        assert re.search(r"\bAS reader\b", discovery["discover_sql"]), source_id
        assert re.search(r"\bAS path\b", discovery["discover_sql"]), source_id

    for source in registry["sources"]:
        assert "facades" not in source, source["id"]
        if "discovery" in source:
            assert "release" in source, source["id"]


def test_arcgis_feature_server_pagination_acceptance_uses_multiple_pages() -> None:
    layer_url = (
        "https://services.arcgis.com/V6ZHFr6zdgNZuVG0/arcgis/rest/services/"
        "CongressionalDistricts/FeatureServer/0"
    )

    pages = plan_offset_pages(
        layer_url,
        total_records=435,
        page_size=200,
        object_id_field="OBJECTID",
        out_fields="OBJECTID,DISTRICTID,NAME",
        return_geometry=False,
    )

    assert len(pages) == 3
    assert [page.offset for page in pages] == [0, 200, 400]
    assert [page.record_count for page in pages] == [200, 200, 35]
    assert all(page.layer_url == layer_url for page in pages)
    assert [page.params["resultOffset"] for page in pages] == ["0", "200", "400"]
    assert [page.params["resultRecordCount"] for page in pages] == ["200", "200", "35"]
    assert all(page.params["returnGeometry"] == "false" for page in pages)
    assert all(page.params["orderByFields"] == "OBJECTID" for page in pages)


def test_categories_are_required_from_a_fixed_list(tmp_path: Path) -> None:
    missing = copy.deepcopy(MINIMAL_REGISTRY)
    del missing["sources"][0]["categories"]
    registry_path, schema_path = write_registry(tmp_path, missing)
    assert any("categories" in error.message for error in validate_registry(registry_path, schema_path))

    unknown = copy.deepcopy(MINIMAL_REGISTRY)
    unknown["sources"][0]["categories"] = ["housing"]
    registry_path, schema_path = write_registry(tmp_path, unknown)
    assert any(error.path.endswith("categories[0]") for error in validate_registry(registry_path, schema_path))

    too_many = copy.deepcopy(MINIMAL_REGISTRY)
    too_many["sources"][0]["categories"] = ["trade", "economy-labor", "finance-fiscal", "demographics"]
    registry_path, schema_path = write_registry(tmp_path, too_many)
    assert any(error.path.endswith("categories") for error in validate_registry(registry_path, schema_path))

    registry_path, schema_path = write_registry(tmp_path, MINIMAL_REGISTRY)
    assert validate_registry(registry_path, schema_path) == []


@pytest.mark.parametrize(
    ("place", "valid"),
    [
        ({"level": "global"}, True),
        ({"level": "country", "code": "DK"}, True),
        ({"level": "state", "code": "GB-SCT"}, True),
        ({"level": "city", "code": "US-IL", "name": "Chicago", "wikidata": "Q1297"}, True),
        ({"level": "country", "code": False}, False),  # what YAML makes of an unquoted NO
        ({"level": "country", "code": "US-CA"}, False),
        ({"level": "country"}, False),
        ({"level": "global", "code": "US"}, False),
        ({"level": "region", "code": "ASIA"}, False),
        ({"level": "city", "code": "US-IL", "name": "Chicago"}, False),
    ],
)
def test_geography_places_follow_their_level(tmp_path: Path, place: dict, valid: bool) -> None:
    registry = copy.deepcopy(MINIMAL_REGISTRY)
    registry["sources"][0]["geography"] = [place]
    errors = validate_registry(*write_registry(tmp_path, registry))
    assert (errors == []) is valid


def test_geography_is_required(tmp_path: Path) -> None:
    registry = copy.deepcopy(MINIMAL_REGISTRY)
    del registry["sources"][0]["geography"]
    assert any("geography" in error.message for error in validate_registry(*write_registry(tmp_path, registry)))
