from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import duckdb
import jsonschema

from odd.registry_model import ValidationError, load_json, load_registry, _mapping_list
from odd.source_sql_policy import (
    ALLOWED_EXTENSIONS,
    FIXTURE_SOURCE_ID,
    SourceSqlError,
    check_source_sql,
    is_allowed_table,
)

REQUIRED_TEXT_FIELDS = (("authority",), ("license_url",), ("attribution",))


def validate_registry(registry_path: Path, schema_path: Path) -> list[ValidationError]:
    registry = load_registry(registry_path)
    schema = load_json(schema_path)
    errors: list[ValidationError] = []
    validator = jsonschema.Draft202012Validator(schema)
    for error in sorted(validator.iter_errors(registry), key=lambda item: list(item.path)):
        errors.append(ValidationError(_format_schema_path(error.path), error.message))
    errors.extend(_validate_hygiene(registry))
    return errors


def _validate_hygiene(registry: dict[str, Any]) -> list[ValidationError]:
    sources = registry.get("sources")
    if not isinstance(sources, list):
        return []
    errors: list[ValidationError] = []
    seen_ids: set[str] = set()
    for index, source in enumerate(sources):
        source_path = f"sources[{index}]"
        if not isinstance(source, dict):
            continue
        source_id = source.get("id")
        if isinstance(source_id, str) and source_id.strip():
            source_path = f"sources[{index}]({source_id})"
            if source_id in seen_ids:
                errors.append(ValidationError(source_path, "duplicate source id"))
            seen_ids.add(source_id)
        for field_path in REQUIRED_TEXT_FIELDS:
            value = _nested_get(source, field_path)
            if not isinstance(value, str) or not value.strip():
                errors.append(ValidationError(f"{source_path}.{'.'.join(field_path)}", "must be present and non-blank"))
        errors.extend(_validate_auth(source, source_path))
        errors.extend(_validate_http(source, source_path))
        errors.extend(_validate_discovery(source, source_path))
        errors.extend(_validate_extensions(source, source_path))
        errors.extend(_validate_source_sql(source, source_path))
        errors.extend(_validate_tables(source, source_path))
        errors.extend(_validate_queryable_contract(source, source_path))
        for table_index, table in enumerate(_mapping_list(source.get("tables"))):
            table_id = table.get("id", table_index)
            errors.extend(_validate_validation_pairs(source, table, f"{source_path}.tables[{table_index}]({table_id})"))
    return errors


def _validate_auth(source: dict[str, Any], source_path: str) -> list[ValidationError]:
    auth = source.get("auth")
    if auth is None or not isinstance(auth, dict):
        return []
    errors: list[ValidationError] = []
    auth_type = auth.get("type")
    if auth_type == "api_key":
        for field in ("duckdb_setting", "env_var", "placeholder", "query_parameter"):
            value = auth.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(ValidationError(f"{source_path}.auth.{field}", "must be present and non-blank for api_key auth"))
    placeholder = auth.get("placeholder")
    if isinstance(placeholder, str) and placeholder.strip():
        sql_parts = []
        discovery = source.get("discovery")
        if isinstance(discovery, dict):
            sql_parts.append(str(discovery.get("discover_sql", "")))
        for table in _mapping_list(source.get("tables")):
            for validation in _mapping_list(table.get("validations")):
                sql_parts.append(str(validation.get("direct_sql", "")))
                sql_parts.append(str(validation.get("odd_sql", "")))
        if not any(placeholder in part for part in sql_parts):
            errors.append(ValidationError(f"{source_path}.auth.placeholder", "must appear in discovery or validation SQL"))
    return errors


HTTP_SCOPE_PATTERN = re.compile(r"^https://[a-z0-9.-]+/$")


def _validate_http(source: dict[str, Any], source_path: str) -> list[ValidationError]:
    """Source-owned HTTP identity: ODD-built User-Agent only, scoped to whole https hosts."""
    http = source.get("http")
    if http is None:
        return []
    if not isinstance(http, dict):
        return [ValidationError(f"{source_path}.http", "must be a mapping")]
    errors: list[ValidationError] = []
    if http.get("identify") is not True:
        errors.append(ValidationError(f"{source_path}.http.identify", "must be true; ODD owns the User-Agent string"))
    scopes = http.get("scopes")
    if not isinstance(scopes, list) or not scopes:
        errors.append(ValidationError(f"{source_path}.http.scopes", "must be a non-empty list of https://<host>/ scopes"))
        return errors
    for index, scope in enumerate(scopes):
        if not isinstance(scope, str) or not HTTP_SCOPE_PATTERN.match(scope):
            errors.append(ValidationError(f"{source_path}.http.scopes[{index}]", "must match https://<host>/"))
    unknown = set(http) - {"identify", "scopes"}
    for key in sorted(unknown):
        errors.append(ValidationError(f"{source_path}.http.{key}", "unknown http field"))
    return errors


def _validate_discovery(source: dict[str, Any], source_path: str) -> list[ValidationError]:
    discovery = source.get("discovery")
    if discovery is None or not isinstance(discovery, dict):
        return []
    errors: list[ValidationError] = []
    for field in ("namespace", "discover_sql"):
        value = discovery.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(ValidationError(f"{source_path}.discovery.{field}", "must be present and non-blank"))
    ttl = discovery.get("cache_ttl_seconds")
    if ttl is not None and (isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= 86400):
        errors.append(ValidationError(f"{source_path}.discovery.cache_ttl_seconds", "must be an integer between 1 and 86400 seconds"))
    force_download = discovery.get("force_download")
    if force_download is not None and force_download is not True:
        errors.append(ValidationError(f"{source_path}.discovery.force_download", "must be true when present; ODD applies it itself, on its discovery connection and per host on the facade read path"))
    return errors


def _validate_extensions(source: dict[str, Any], source_path: str) -> list[ValidationError]:
    extensions = _nested_get(source, ("requirements", "duckdb_extensions"))
    if not isinstance(extensions, list):
        return []
    errors: list[ValidationError] = []
    for index, extension in enumerate(extensions):
        name = extension.get("name") if isinstance(extension, dict) else extension
        if name not in ALLOWED_EXTENSIONS:
            errors.append(
                ValidationError(
                    f"{source_path}.requirements.duckdb_extensions[{index}]",
                    f"must be one of {', '.join(sorted(ALLOWED_EXTENSIONS))}",
                )
            )
    return errors


def _validate_source_sql(source: dict[str, Any], source_path: str) -> list[ValidationError]:
    """Apply the extension's source SQL boundary, including returned rows when discovery needs no network."""
    source_id = str(source.get("id", ""))
    errors: list[ValidationError] = []
    resolve_sql = _nested_get(source, ("release", "latest", "resolve_sql"))
    if isinstance(resolve_sql, str) and resolve_sql.strip():
        resolve_path = f"{source_path}.release.latest.resolve_sql"
        try:
            if check_source_sql(source_id, resolve_sql):
                errors.extend(_validate_discovery_reader_extension(source, resolve_sql, resolve_path))
        except SourceSqlError as error:
            errors.append(ValidationError(resolve_path, str(error)))

    discover_sql = _nested_get(source, ("discovery", "discover_sql"))
    if not isinstance(discover_sql, str) or not discover_sql.strip():
        return errors
    discover_path = f"{source_path}.discovery.discover_sql"
    release = _nested_get(source, ("release", "pinned", "example")) or "2025"
    discover_sql = discover_sql.replace("{release}", str(release))
    try:
        if check_source_sql(source_id, discover_sql):
            errors.extend(_validate_discovery_reader_extension(source, discover_sql, discover_path))
            return errors  # Needs the network; the extension checks the returned rows at run time.
        with duckdb.connect(config={"enable_external_access": "false"}) as connection:
            rows = connection.execute(discover_sql).fetchall()
    except (SourceSqlError, duckdb.Error) as error:
        return [*errors, ValidationError(discover_path, str(error))]
    for row in rows:
        if len(row) < 3 or row[0] is None or row[2] is None:
            continue
        name, reader, path = row[0], row[1] or "read_parquet", row[2]
        table_path = f"{discover_path}({name})"
        if reader.lower() == "sql":
            try:
                check_source_sql(source_id, path)
            except SourceSqlError as error:
                errors.append(ValidationError(table_path, f"table SQL {error}"))
        elif not is_allowed_table(source_id, reader, path):
            errors.append(ValidationError(table_path, f"must pair a listed reader with a remote URL, not {reader} on '{path}'"))
    return errors


def _validate_discovery_reader_extension(source: dict[str, Any], sql: str, sql_path: str) -> list[ValidationError]:
    """Release and discovery SQL runs in an isolated instance that loads only declared extensions.

    zip:// URLs are read by zipfs itself and do not need httpfs.
    """
    extensions = _nested_get(source, ("requirements", "duckdb_extensions")) or []
    names = {extension.get("name") if isinstance(extension, dict) else extension for extension in extensions}
    if "httpfs" in names or ("zipfs" in names and "'zip://" in sql) or source.get("id") == FIXTURE_SOURCE_ID:
        return []
    return [ValidationError(sql_path, "reads a remote URL, so requirements.duckdb_extensions must include httpfs")]


def _validate_queryable_contract(source: dict[str, Any], source_path: str) -> list[ValidationError]:
    status = source.get("status")
    discovery = source.get("discovery")
    has_discovery = isinstance(discovery, dict)
    tables = _mapping_list(source.get("tables"))
    refs = [table.get("ref") for table in tables if isinstance(table.get("ref"), str) and str(table.get("ref")).strip()]
    validations = [validation for table in tables for validation in _mapping_list(table.get("validations"))]
    has_queryable_facade = has_discovery and bool(refs)
    errors: list[ValidationError] = []

    if status in {"candidate", "verified"} and not has_queryable_facade:
        errors.append(ValidationError(source_path, "candidate/verified sources must expose at least one queryable facade; use metadata-only for metadata cards"))
    if status == "metadata-only":
        if has_discovery:
            errors.append(ValidationError(f"{source_path}.discovery", "must be absent for metadata-only sources"))
        if refs:
            errors.append(ValidationError(f"{source_path}.tables", "metadata-only sources must not declare odd.* table refs"))
        if validations:
            errors.append(ValidationError(f"{source_path}.tables", "metadata-only sources must not declare validation pairs"))
    return errors


def _validate_tables(source: dict[str, Any], source_path: str) -> list[ValidationError]:
    tables = source.get("tables")
    if not isinstance(tables, list):
        return []
    errors: list[ValidationError] = []
    seen_ids: set[str] = set()
    seen_validation_ids: set[str] = set()
    for index, table in enumerate(tables):
        table_path = f"{source_path}.tables[{index}]"
        if not isinstance(table, dict):
            continue
        table_id = table.get("id")
        if isinstance(table_id, str) and table_id.strip():
            table_path = f"{table_path}({table_id})"
            if table_id in seen_ids:
                errors.append(ValidationError(table_path, "duplicate table id"))
            seen_ids.add(table_id)
        description = table.get("description")
        if not isinstance(description, str) or not description.strip():
            errors.append(ValidationError(f"{table_path}.description", "must be present and non-blank"))
        errors.extend(_validate_row_estimate(table, table_path))
        errors.extend(_validate_value_checks(table, table_path))
        errors.extend(_validate_api(source, table, table_path))
        table_ref = table.get("ref")
        validations = _mapping_list(table.get("validations"))
        if isinstance(table_ref, str) and table_ref.startswith("odd.") and not validations:
            errors.append(ValidationError(f"{table_path}.validations", "must be present for ref: odd.* tables"))
        for validation in validations:
            validation_id = validation.get("id")
            if isinstance(validation_id, str):
                if validation_id in seen_validation_ids:
                    errors.append(ValidationError(source_path, f"duplicate validation id {validation_id}"))
                seen_validation_ids.add(validation_id)
                if validation_id.startswith("odd.") and not _validation_matches_table_ref(validation_id, {str(table_ref)} if table_ref else set()):
                    errors.append(ValidationError(source_path, f"validation id {validation_id} must match table {table_id} ref"))
    return errors


ROW_ESTIMATE_FIELDS = ("rows_estimate", "rows_as_of", "rows_basis")


def _validate_row_estimate(table: dict[str, Any], table_path: str) -> list[ValidationError]:
    """rows_estimate, rows_as_of and rows_basis travel together: a count without a date and basis is not reviewable."""
    present = [field for field in ROW_ESTIMATE_FIELDS if field in table and table[field] is not None]
    if not present:
        return []
    errors: list[ValidationError] = []
    for field in ROW_ESTIMATE_FIELDS:
        if field not in present:
            errors.append(
                ValidationError(f"{table_path}.{field}", f"must be set together with {', '.join(present)}")
            )
    as_of = table.get("rows_as_of")
    if as_of is not None and not isinstance(as_of, str):
        errors.append(ValidationError(f"{table_path}.rows_as_of", "must be a quoted YYYY-MM-DD string, e.g. '2026-12-13'"))
    return errors


def _validate_value_checks(table: dict[str, Any], table_path: str) -> list[ValidationError]:
    """key_columns and pushed_filter query the facade, so they need a ref and known columns."""
    errors = [
        ValidationError(f"{table_path}.{field}", "requires a table ref")
        for field in ("key_columns", "pushed_filter")
        if table.get(field) and not table.get("ref")
    ]
    key_columns = table.get("key_columns")
    columns_hint = table.get("columns_hint")
    known = columns_hint if isinstance(columns_hint, dict) else {}
    for column in key_columns if isinstance(key_columns, list) else []:
        if column not in known:
            errors.append(ValidationError(f"{table_path}.key_columns", f"{column} is not in columns_hint"))
    return errors


#: Dialects whose translator renders a whole predicate into one {where} variable.
API_WHERE_DIALECTS = frozenset({"socrata", "odata", "fiscaldata"})
#: Dialects whose grammar has no {col:min}/{col:max} variables (pxweb selects code lists).
API_NO_BOUND_DIALECTS = frozenset({"pxweb"})
#: Dialects that cannot sniff a schema from a sample and must declare api.columns.
API_COLUMNS_REQUIRED_DIALECTS = frozenset({"pxweb", "sdmx"})
#: Query parameters the reader appends itself to page through the answer, per dialect.
API_PAGING_PARAMETERS = {
    "socrata": ("$limit", "$offset"),
    "odata": ("$top", "$skip"),
    "fiscaldata": ("page%5Bsize%5D", "page%5Bnumber%5D", "page[size]", "page[number]"),
}
#: Query parameters the template must carry so pages neither overlap nor skip rows, per dialect.
API_REQUIRED_PARAMETERS = {
    "odata": ("$orderby",),
    "fiscaldata": ("sort",),
    "pxweb": ("outputFormat", "outputFormatParams"),
}
#: Literal text the template must carry, per dialect, with the reason.
API_REQUIRED_TEMPLATE_TEXT = {
    "pxweb": (
        ("/data?", "must be a PxWeb API v2 /tables/<id>/data URL"),
        ("outputFormat=csv", "must set outputFormat=csv"),
        ("UseCodes", "must set outputFormatParams=UseCodes so the facade shows the codes the filters select"),
    ),
}
#: Dialects whose CSV header carries provider labels (SDMX-CSV `LAST UPDATE`), so api.columns
#: must be declared and maps onto the fields by position.
API_POSITIONAL_COLUMN_DIALECTS = frozenset({"sdmx"})
_API_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")


def _validate_api(source: dict[str, Any], table: dict[str, Any], table_path: str) -> list[ValidationError]:
    """api: templates may only use variables the engine can render, and must be checked by a gate pair."""
    api = table.get("api")
    if not isinstance(api, dict):
        return []
    path = f"{table_path}.api"
    errors: list[ValidationError] = []
    if not table.get("pushed_filter"):
        errors.append(ValidationError(f"{table_path}.pushed_filter", "is required when api is present"))
    if not _mapping_list(table.get("validations")):
        errors.append(ValidationError(f"{table_path}.validations", "api tables need at least one validation pair"))
    dialect = api.get("dialect")
    raw_filters = api.get("filters")
    filters: dict[str, Any] = raw_filters if isinstance(raw_filters, dict) else {}
    auth = source.get("auth") if isinstance(source.get("auth"), dict) else {}
    auth_placeholder = str(auth.get("placeholder") or "")
    template = str(api.get("path") or "")
    for name in _API_PLACEHOLDER.findall(template):
        if name == "where":
            if dialect not in API_WHERE_DIALECTS:
                errors.append(ValidationError(f"{path}.path", f"{{where}} is only for {', '.join(sorted(API_WHERE_DIALECTS))} dialects"))
            continue
        if auth_placeholder and f"{{{name}}}" == auth_placeholder:
            continue
        column, _, bound = name.partition(":")
        if column not in filters or bound not in ("", "min", "max"):
            errors.append(ValidationError(f"{path}.path", f"{{{name}}} names no declared api filter"))
        elif bound and dialect in API_NO_BOUND_DIALECTS:
            errors.append(ValidationError(f"{path}.path", f"{{{name}}}: the {dialect} dialect has no bound variables; use {{{column}}}"))
    for parameter in API_PAGING_PARAMETERS.get(str(dialect), ()):
        if f"{parameter}=" in template:
            errors.append(ValidationError(f"{path}.path", f"must not set {parameter}; the reader pages itself"))
    for parameter in API_REQUIRED_PARAMETERS.get(str(dialect), ()):
        if f"{parameter}=" not in template:
            errors.append(ValidationError(f"{path}.path", f"must set {parameter} so that pages neither overlap nor skip rows"))
    for text, reason in API_REQUIRED_TEMPLATE_TEXT.get(str(dialect), ()):
        if text not in template:
            errors.append(ValidationError(f"{path}.path", reason))
    if dialect != "odata" and api.get("version") is not None:
        errors.append(ValidationError(f"{path}.version", "is only for the odata dialect"))
    columns = api.get("columns")
    if dialect in API_COLUMNS_REQUIRED_DIALECTS and not isinstance(columns, dict):
        if dialect in API_POSITIONAL_COLUMN_DIALECTS:
            reason = f"is required for the {dialect} dialect; the response header carries provider labels, not facade column names"
        else:
            reason = f"is required for the {dialect} dialect (no sample to sniff a schema from)"
        errors.append(ValidationError(f"{path}.columns", reason))
    if dialect == "pxweb":
        for column, spec in filters.items():
            if isinstance(spec, dict) and spec.get("type") not in (None, "text", "period"):
                errors.append(ValidationError(f"{path}.filters.{column}", f"{dialect} filters select value codes; type must be text or period"))
    if dialect in API_POSITIONAL_COLUMN_DIALECTS:
        for column, spec in filters.items():
            if isinstance(spec, dict) and spec.get("type") == "timestamp":
                errors.append(ValidationError(f"{path}.filters.{column}", f"{dialect} keys and periods are text, integer, date or period, not timestamp"))
    if isinstance(columns, dict):
        for column in filters:
            if column not in columns:
                errors.append(ValidationError(f"{path}.filters", f"{column} is not in api.columns"))
    return errors


def _validation_matches_table_ref(validation_id: str, table_refs: set[str]) -> bool:
    if validation_id in table_refs:
        return True
    parts = _split_odd_reference(validation_id)
    if len(parts) != 4:
        return False
    _odd, provider, _release, table = parts
    return f"odd.{provider}.latest.{table}" in table_refs


def _validate_validation_pairs(source: dict[str, Any], table: dict[str, Any], source_path: str) -> list[ValidationError]:
    validations = table.get("validations", [])
    if validations is None or not isinstance(validations, list):
        return []
    dynamic_latest = _has_dynamic_latest_release(source)
    errors: list[ValidationError] = []
    seen_ids: set[str] = set()
    for index, validation in enumerate(validations):
        validation_path = f"{source_path}.validations[{index}]"
        if not isinstance(validation, dict):
            continue
        validation_id = validation.get("id")
        if isinstance(validation_id, str) and validation_id.strip():
            validation_path = f"{validation_path}({validation_id})"
            if validation_id in seen_ids:
                errors.append(ValidationError(validation_path, "duplicate validation id"))
            seen_ids.add(validation_id)
            if not validation_id.startswith("odd."):
                errors.append(ValidationError(f"{validation_path}.id", "must be an ODD table reference"))
            if not _is_valid_odd_table_reference(validation_id):
                errors.append(ValidationError(f"{validation_path}.id", "must be an odd.<provider>.<release>.<table> reference; quote release identifiers that contain punctuation"))
        for field in ("direct_sql", "odd_sql"):
            value = validation.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(ValidationError(f"{validation_path}.{field}", "must be present and non-blank"))
        odd_sql = validation.get("odd_sql")
        if isinstance(odd_sql, str) and "odd." not in odd_sql.casefold():
            errors.append(ValidationError(f"{validation_path}.odd_sql", "must query an odd.* facade"))
        direct_sql = validation.get("direct_sql")
        if isinstance(direct_sql, str) and "odd." in direct_sql.casefold():
            errors.append(ValidationError(f"{validation_path}.direct_sql", "must be the direct DuckDB control, not an odd.* facade"))
        release = validation.get("release")
        if isinstance(release, str) and release.strip() and '"' in release:
            errors.append(ValidationError(f"{validation_path}.release", "must be the raw upstream release string without SQL identifier quotes"))
        if dynamic_latest and release == "latest":
            source_release = validation.get("source_release")
            source_release_floats = validation.get("source_release_floats") is True
            if not (isinstance(source_release, str) and source_release.strip()) and not source_release_floats:
                errors.append(
                    ValidationError(
                        validation_path,
                        "dynamic latest validations must declare source_release or source_release_floats: true",
                    )
                )
    return errors


def _has_dynamic_latest_release(source: dict[str, Any]) -> bool:
    release = source.get("release")
    if not isinstance(release, dict):
        return False
    latest = release.get("latest")
    return isinstance(latest, dict) and isinstance(latest.get("resolve_sql"), str) and bool(latest["resolve_sql"].strip())


def _is_valid_odd_table_reference(value: str) -> bool:
    parts = _split_odd_reference(value)
    if len(parts) != 4 or parts[0] != "odd":
        return False
    return all(_is_sql_safe_identifier(part) for part in (parts[1], parts[3])) and _is_valid_release_identifier(parts[2])


def _split_odd_reference(value: str) -> list[str]:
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


def _is_valid_release_identifier(value: str) -> bool:
    return bool(value) and '"' not in value


def _is_sql_safe_identifier(value: str) -> bool:
    return bool(value) and all(char.isalnum() or char == "_" for char in value) and not value[0].isdigit()


def _nested_get(data: dict[str, Any], path: tuple[str, ...]) -> Any:
    current: Any = data
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _format_schema_path(path: Any) -> str:
    parts = list(path)
    if not parts:
        return "registry"
    formatted = ""
    for part in parts:
        if isinstance(part, int):
            formatted += f"[{part}]"
        else:
            formatted += f".{part}" if formatted else str(part)
    return formatted
