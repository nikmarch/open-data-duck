"""Pre-merge gate for source registry PRs.

A source PR is merge-worthy when, against the extension binary *built from the PR*:

1. every table-level validation pair agrees — ``direct_sql`` (plain DuckDB reader)
   and ``odd_sql`` (``FROM odd.<provider>.<release>.<table>``) return the same rows;
2. every column in a table's optional ``key_columns`` has a non-NULL value, and the API
   behind an optional ``pushed_filter`` applies the filter instead of ignoring it;
3. the daily canary's schema probe (``SELECT * FROM <table ref> LIMIT 0`` compared
   against ``columns_hint``) reports zero breaking issues.

The daily canary only runs after merge, against the published Pages artifact. This
module runs the same probe before merge so "canary passes" is known up front.

Only sources touched by the PR are checked; the rest of the registry is somebody
else's problem and is covered by the scheduled canary.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from odd.registry_model import Source, _mapping_list, load_sources
from odd.schema_manifest import split_sql_statements
from odd.source_contract_canary import (
    DEFAULT_INSTALL_REPOSITORY,
    check_source,
    configure_gdal_ca_bundle,
    drop_auth_setting_statements,
    should_check_source,
)

SOURCE_FILE_PREFIX = "registry/sources/"
SOURCE_FILE_SUFFIXES = (".yml", ".yaml")
DUCKDB_HELPERS_PATH = Path(__file__).resolve().parents[1] / "sql" / "open_data_duck.sql"


@dataclass(frozen=True)
class ValidationOutcome:
    source_id: str
    table_id: str
    validation_id: str
    status: str  # ok | mismatch | breaking | empty | error | skipped
    detail: str = ""
    direct_rows: int | None = None
    odd_rows: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "table_id": self.table_id,
            "validation_id": self.validation_id,
            "status": self.status,
            "detail": self.detail,
            "direct_rows": self.direct_rows,
            "odd_rows": self.odd_rows,
        }


@dataclass
class GateReport:
    source_ids: list[str]
    validations: list[ValidationOutcome] = field(default_factory=list)
    canary: list[dict[str, Any]] = field(default_factory=list)

    @property
    def validation_failures(self) -> list[ValidationOutcome]:
        return [outcome for outcome in self.validations if outcome.status not in {"ok", "skipped"}]

    @property
    def canary_breaking(self) -> list[dict[str, Any]]:
        return [result for result in self.canary if _result_breaking(result)]

    @property
    def passed(self) -> bool:
        return not self.validation_failures and not self.canary_breaking

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_ids": self.source_ids,
            "passed": self.passed,
            "summary": {
                "validations": len(self.validations),
                "validation_ok": sum(1 for v in self.validations if v.status == "ok"),
                "validation_skipped": sum(1 for v in self.validations if v.status == "skipped"),
                "validation_failed": len(self.validation_failures),
                "canary_checked": len(self.canary),
                "canary_breaking": len(self.canary_breaking),
            },
            "validations": [outcome.to_dict() for outcome in self.validations],
            "canary": self.canary,
        }


def changed_source_ids(changed_paths: list[str], registry_path: Path) -> list[str]:
    """Map changed file paths to registry source ids. Deleted files are ignored."""
    sources_by_file = {
        source_file.name: source
        for source in load_sources(registry_path)
        for source_file in [_source_file_for(source, registry_path)]
        if source_file is not None
    }
    ids: list[str] = []
    for raw in changed_paths:
        path = raw.strip()
        if not path.startswith(SOURCE_FILE_PREFIX) or not path.endswith(SOURCE_FILE_SUFFIXES):
            continue
        source = sources_by_file.get(Path(path).name)
        if source is not None and source.id not in ids:
            ids.append(source.id)
    return ids


# Registry keys that describe a source but never change how its data is read.
# A PR that only touches these does not need a network probe of the source.
DESCRIPTIVE_KEYS = frozenset({"categories", "geography"})


def descriptive_only_change(base_text: str | None, head_text: str | None) -> bool:
    """True when the source file differs from base only in DESCRIPTIVE_KEYS."""
    if base_text is None or head_text is None:
        return False
    try:
        base_data, head_data = yaml.safe_load(base_text), yaml.safe_load(head_text)
    except yaml.YAMLError:
        return False
    if not isinstance(base_data, dict) or not isinstance(head_data, dict):
        return False
    strip = lambda data: {key: value for key, value in data.items() if key not in DESCRIPTIVE_KEYS}
    return strip(base_data) == strip(head_data)


def _git_diff_names(base_ref: str, repo_root: Path | None) -> list[str]:
    result = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=AMR", f"{base_ref}...HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in result.stdout.splitlines() if line.strip()]


def _git_show(base_ref: str, path: str, repo_root: Path | None) -> str | None:
    result = subprocess.run(["git", "show", f"{base_ref}:{path}"], cwd=repo_root, capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


def _read_head(path: str, repo_root: Path | None) -> str | None:
    file_path = (repo_root or Path(".")) / path
    return file_path.read_text(encoding="utf-8") if file_path.exists() else None


def changed_paths_from_git(base_ref: str, repo_root: Path | None = None) -> list[str]:
    """Paths changed between ``base_ref`` and HEAD (added/modified only), minus registry
    source files whose only change is descriptive (see DESCRIPTIVE_KEYS)."""
    paths = []
    for path in _git_diff_names(base_ref, repo_root):
        if path.startswith(SOURCE_FILE_PREFIX) and path.endswith(SOURCE_FILE_SUFFIXES):
            if descriptive_only_change(_git_show(base_ref, path, repo_root), _read_head(path, repo_root)):
                continue
        paths.append(path)
    return paths


def run_gate(
    registry_path: Path,
    source_ids: list[str],
    *,
    install_repository: str | None = DEFAULT_INSTALL_REPOSITORY,
    table_timeout_seconds: int = 180,
    skip_canary: bool = False,
) -> GateReport:
    wanted = set(source_ids)
    sources = [source for source in load_sources(registry_path) if source.id in wanted]
    missing = wanted - {source.id for source in sources}
    if missing:
        raise ValueError(f"unknown source ids: {', '.join(sorted(missing))}")

    report = GateReport(source_ids=[source.id for source in sources])
    for source in sources:
        report.validations.extend(run_source_validations(source, install_repository=install_repository, timeout_seconds=table_timeout_seconds))
        if skip_canary or not should_check_source(source):
            continue
        for result in check_source(source, install_repository=install_repository, table_timeout_seconds=table_timeout_seconds):
            report.canary.append(result.to_dict())
    return report


def run_source_validations(
    source: Source,
    *,
    install_repository: str | None,
    timeout_seconds: int,
) -> list[ValidationOutcome]:
    outcomes: list[ValidationOutcome] = []
    if source.status in {"metadata-only", "connector-blocked", "deprecated"}:
        return outcomes
    if source.auth.get("required") and not _auth_available(source):
        for table in source.tables:
            for validation in _mapping_list(table.get("validations")):
                outcomes.append(
                    ValidationOutcome(
                        source.id,
                        str(table.get("id", "")),
                        str(validation.get("id", "")),
                        "skipped",
                        f"auth required and {source.auth.get('env_var') or 'credential'} is not set",
                    )
                )
        return outcomes
    for table in source.tables:
        table_id = str(table.get("id", ""))
        for validation in _mapping_list(table.get("validations")):
            validation_id = str(validation.get("id", f"{source.id}/{table_id}"))
            direct_sql = str(validation.get("direct_sql", "")).strip()
            odd_sql = str(validation.get("odd_sql", "")).strip()
            if not direct_sql or not odd_sql:
                outcomes.append(ValidationOutcome(source.id, table_id, validation_id, "skipped", "validation pair incomplete"))
                continue
            outcomes.append(
                compare_validation_pair(
                    source,
                    table_id,
                    validation_id,
                    direct_sql,
                    odd_sql,
                    compare=str(validation.get("compare", "exact")),
                    install_repository=install_repository,
                    timeout_seconds=timeout_seconds,
                )
            )
        for check in (check_key_columns, check_pushed_filter):
            outcome = check(source, table, install_repository=install_repository, timeout_seconds=timeout_seconds)
            if outcome is not None:
                outcomes.append(outcome)
    return outcomes


# Rows read to look for a non-NULL key value. Bounded so the check never scans a huge table.
KEY_COLUMN_SAMPLE_ROWS = 10_000


def check_key_columns(
    source: Source, table: dict[str, Any], *, install_repository: str | None, timeout_seconds: int
) -> ValidationOutcome | None:
    """Fail when a declared key column is NULL in every sampled row, e.g. after an upstream JSON rename.

    Returns None when the table declares no ``key_columns``.
    """
    columns = [str(column) for column in table.get("key_columns") or []]
    if not columns:
        return None
    table_id = str(table.get("id", ""))
    check_id = f"{table.get('ref')} key_columns"
    quoted = ['"' + column.replace('"', '""') + '"' for column in columns]
    pushed_filter = table.get("pushed_filter")
    # Parameterized facades refuse to run without their filter.
    where = f" WHERE {pushed_filter['narrow']}" if pushed_filter else ""
    query = (
        f"SELECT count(*), {', '.join(f'count({column})' for column in quoted)} "
        f"FROM (SELECT {', '.join(quoted)} FROM {table.get('ref')}{where} LIMIT {KEY_COLUMN_SAMPLE_ROWS})"
    )
    try:
        rows = _rows_with_timeout(
            _facade_sql(source, table, query), install_repository=install_repository, timeout_seconds=timeout_seconds
        )
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return ValidationOutcome(source.id, table_id, check_id, "error", f"key column query failed: {exc}")
    total, *non_null = rows[0]
    if total == 0:
        return ValidationOutcome(source.id, table_id, check_id, "empty", "table returned zero rows")
    all_null = [column for column, count in zip(columns, non_null) if count == 0]
    if all_null:
        detail = f"key column is NULL in all {total} sampled rows: {', '.join(all_null)}"
        return ValidationOutcome(source.id, table_id, check_id, "breaking", detail)
    return ValidationOutcome(source.id, table_id, check_id, "ok")


def _api_host_is_reserved_invalid(table: dict[str, Any]) -> bool:
    api = table.get("api")
    if not isinstance(api, dict) or not isinstance(api.get("path"), str):
        return False
    host = urlsplit(api["path"].replace("{", "").replace("}", "")).hostname or ""
    return host == "invalid" or host.endswith(".invalid")


def check_pushed_filter(
    source: Source, table: dict[str, Any], *, install_repository: str | None, timeout_seconds: int
) -> ValidationOutcome | None:
    """Fail when the API behind a parameterized facade ignores the filter ODD sends it.

    DuckDB applies the WHERE clause again after the scan, so the query result looks right even
    when the API returned everything. The query plan's scan row count shows what the API sent.
    Returns None when the table declares no ``pushed_filter``.
    """
    pushed_filter = table.get("pushed_filter")
    if not pushed_filter:
        return None
    table_id = str(table.get("id", ""))
    check_id = f"{table.get('ref')} pushed_filter"
    if _api_host_is_reserved_invalid(table):
        # Offline fixtures point at an RFC 2606 `.invalid` host that can never answer;
        # their request shape is covered by fake-server tests instead.
        return ValidationOutcome(source.id, table_id, check_id, "skipped", "api.path host is a reserved .invalid name")
    counts: dict[str, tuple[int, int]] = {}
    for name in ("wide", "narrow"):
        query = f"EXPLAIN (ANALYZE, FORMAT JSON) SELECT * FROM {table.get('ref')} WHERE {pushed_filter[name]}"
        try:
            rows = _rows_with_timeout(
                _facade_sql(source, table, query), install_repository=install_repository, timeout_seconds=timeout_seconds
            )
            counts[name] = scanned_and_matching_rows(rows[0][1])
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            return ValidationOutcome(source.id, table_id, check_id, "error", f"{name} filter query failed: {exc}")
    wide_scanned, _ = counts["wide"]
    scanned, matching = counts["narrow"]
    if scanned == 0:
        status, detail = "empty", f"API returned zero rows for: {pushed_filter['narrow']}"
    elif matching < scanned:
        status = "breaking"
        detail = f"API ignored the filter: {scanned - matching} of {scanned} returned rows do not match: {pushed_filter['narrow']}"
    elif scanned >= wide_scanned:
        status = "breaking"
        detail = f"filter did not narrow the API result: narrow={scanned} rows, wide={wide_scanned} rows"
    else:
        status, detail = "ok", f"API returned narrow={scanned} rows, wide={wide_scanned} rows"
    return ValidationOutcome(source.id, table_id, check_id, status, detail)


def scanned_and_matching_rows(plan_json: str) -> tuple[int, int]:
    """Read (rows the scan produced, rows left after DuckDB's own filter) from an EXPLAIN ANALYZE plan."""
    node = json.loads(plan_json)["operator"][0]
    while node["type"] in {"RESULT_COLLECTOR", "EXPLAIN_ANALYZE"}:
        node = node["children"][0]
    matching = node["intermediate_rows"]
    while node.get("children"):
        # DuckDB rewrites `col IN (five or more values)` into a MARK hash join against an
        # in-memory COLUMN_DATA_SCAN of the literals. That operand is not a source scan,
        # so follow the other input instead of treating the join as two scans.
        children = [child for child in node["children"] if child["type"] != "COLUMN_DATA_SCAN"]
        if len(children) != 1:
            raise ValueError(f"expected a plan with one scan, found {node['type']} with {len(node['children'])} inputs")
        node = children[0]
    return node["intermediate_rows"], matching


def _facade_sql(source: Source, table: dict[str, Any], query: str) -> str:
    """Prefix ``query`` with the setup statements (SET ...) of the table's first validation pair."""
    validations = _mapping_list(table.get("validations"))
    setup = split_sql_statements(str(validations[0].get("odd_sql", "")))[:-1] if validations else []
    return normalize_odd_sql(";\n".join([*setup, query]), auth_setting=source.auth.get("duckdb_setting"))


def compare_validation_pair(
    source: Source,
    table_id: str,
    validation_id: str,
    direct_sql: str,
    odd_sql: str,
    *,
    compare: str,
    install_repository: str | None,
    timeout_seconds: int,
) -> ValidationOutcome:
    try:
        direct = _rows_with_timeout(
            normalize_direct_sql(source, direct_sql),
            install_repository=install_repository if direct_sql_needs_odd(direct_sql) else None,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return ValidationOutcome(source.id, table_id, validation_id, "error", f"direct_sql failed: {exc}")
    try:
        odd = _rows_with_timeout(
            normalize_odd_sql(odd_sql, auth_setting=source.auth.get("duckdb_setting")),
            install_repository=install_repository,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001
        return ValidationOutcome(source.id, table_id, validation_id, "error", f"odd_sql failed: {exc}", direct_rows=len(direct))

    detail = _compare_rows(direct, odd, compare)
    status = "ok" if detail is None else "mismatch"
    return ValidationOutcome(source.id, table_id, validation_id, status, detail or "", direct_rows=len(direct), odd_rows=len(odd))


ODD_CATALOG_SETUP = (
    "LOAD open_data_duck",
    "ATTACH IF NOT EXISTS ':memory:' AS odd (TYPE open_data_duck)",
)


def normalize_direct_sql(source: Source, direct_sql: str) -> str:
    """Make ``direct_sql`` runnable on a bare DuckDB with no extensions installed.

    Every httpfs-backed source writes ``LOAD httpfs;`` in ``direct_sql`` and none writes
    ``INSTALL httpfs;`` — the facade installs its own requirements, the control query does
    not. On a fresh CI runner ``LOAD`` therefore fails with ``Extension ... not found``.
    Prepend ``INSTALL <ext>`` for each entry in ``requirements.duckdb_extensions`` (with its
    ``FROM <repository>`` when declared); INSTALL is idempotent so author-written ones stay.
    """
    installs = [_install_statement(extension) for extension in _declared_extensions(source)]
    return ";\n".join([*installs, *split_sql_statements(_with_source_api_key(source, direct_sql))])


_KEY_PLACEHOLDER_RE = re.compile(r"<your [^'<>]*key>", re.IGNORECASE)


def _with_source_api_key(source: Source, sql: str) -> str:
    """Replace the registry's ``'<your ... key>'`` hint with the key from ``auth.env_var``.

    ``direct_sql`` runs on bare DuckDB, so unlike ``odd_sql`` nothing resolves the key for it.
    """
    env_var = source.auth.get("env_var")
    key = os.environ.get(env_var) if isinstance(env_var, str) and env_var else None
    if not key:
        return sql
    return _KEY_PLACEHOLDER_RE.sub(lambda _: key, sql)


_LOAD_ODD_RE = re.compile(r"^\s*LOAD\s+open_data_duck\s*$", re.IGNORECASE)


def direct_sql_needs_odd(direct_sql: str) -> bool:
    """True when the control query itself runs ``LOAD open_data_duck``.

    Sources built on a native ODD wrapper (``open_data_pxweb_v1_post``,
    ``open_data_nasa_power_daily_point_get``, ``open_data_bls_series`` ...) have no
    plain-DuckDB reader to compare against, so their ``direct_sql`` loads the extension
    and calls the wrapper directly. On a fresh runner that LOAD fails with
    ``Extension ... open_data_duck.duckdb_extension not found`` unless the gate installs
    the PR-built artifact first, exactly as it does for ``odd_sql``.
    """
    return any(_LOAD_ODD_RE.match(statement) for statement in split_sql_statements(direct_sql))


def _declared_extensions(source: Source) -> list[tuple[str, str | None]]:
    declared: list[tuple[str, str | None]] = []
    for entry in source.requirements.get("duckdb_extensions", []) or []:
        if isinstance(entry, str):
            name, repository = entry, None
        elif isinstance(entry, dict) and entry.get("name"):
            name, repository = str(entry["name"]), entry.get("repository")
        else:
            continue
        pair = (name, str(repository) if repository else None)
        if pair not in declared:
            declared.append(pair)
    return declared


def _install_statement(extension: tuple[str, str | None]) -> str:
    name, repository = extension
    return f"INSTALL {name} FROM {repository}" if repository else f"INSTALL {name}"


def normalize_odd_sql(odd_sql: str, *, auth_setting: str | None = None) -> str:
    """Make ``odd_sql`` runnable whether or not the author included the catalog setup.

    65 of 81 queryable sources start ``odd_sql`` with ``LOAD open_data_duck; ATTACH ... AS odd``;
    the rest rely on the caller. The canary tolerates both, so the gate does too: drop any
    author-written LOAD/ATTACH-as-odd statements and inject one idempotent setup. With
    ``auth_setting``, ``SET <auth_setting> = ...`` is dropped as well: the registry value is a
    placeholder and the key comes from ``auth.env_var`` in the environment.
    """
    kept = [
        statement
        for statement in split_sql_statements(odd_sql)
        if not _is_odd_catalog_setup(statement)
    ]
    kept = drop_auth_setting_statements(kept, auth_setting)
    return ";\n".join([*ODD_CATALOG_SETUP, *kept])


def _is_odd_catalog_setup(statement: str) -> bool:
    folded = " ".join(statement.strip().rstrip(";").casefold().split())
    if folded == "load open_data_duck":
        return True
    return folded.startswith("attach") and " as odd " in f"{folded} " and "open_data_duck" in folded


def _compare_rows(direct: list[tuple[Any, ...]], odd: list[tuple[Any, ...]], compare: str) -> str | None:
    """Return None when the row sets agree under ``compare``, otherwise a one-line explanation."""
    if compare == "count":
        if len(direct) != len(odd):
            return f"row count differs: direct={len(direct)} odd={len(odd)}"
        return None
    normalized_direct = [_normalize_row(row) for row in direct]
    normalized_odd = [_normalize_row(row) for row in odd]
    if compare == "set":
        normalized_direct.sort()
        normalized_odd.sort()
    if len(normalized_direct) != len(normalized_odd):
        return f"row count differs: direct={len(direct)} odd={len(odd)}"
    if not normalized_direct:
        return "both queries returned zero rows; a validation pair must prove at least one row"
    for index, (left, right) in enumerate(zip(normalized_direct, normalized_odd)):
        if left != right:
            return f"row {index} differs: direct={left!r} odd={right!r}"
    return None


def _normalize_row(row: tuple[Any, ...]) -> tuple[str, ...]:
    # Compare as strings so INTEGER vs BIGINT vs VARCHAR-from-CSV do not create false mismatches;
    # the canary owns type contracts via columns_hint.
    return tuple("" if value is None else str(value) for value in row)


def _rows_with_timeout(sql: str, *, install_repository: str | None, timeout_seconds: int) -> list[tuple[Any, ...]]:
    import multiprocessing as mp
    from queue import Empty

    queue: mp.Queue = mp.Queue()
    process = mp.Process(target=_rows_worker, args=(sql, install_repository, queue))
    process.start()
    try:
        status, payload = _wait(process, queue, timeout_seconds)
    finally:
        if process.is_alive():
            process.terminate()
        process.join(5)
    if status != "ok":
        raise RuntimeError(str(payload))
    return [tuple(row) for row in payload]


def _wait(process: Any, queue: Any, timeout_seconds: int) -> tuple[str, Any]:
    import time
    from queue import Empty

    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            return queue.get(timeout=0.25)
        except Empty:
            pass
        if not process.is_alive():
            try:
                return queue.get(timeout=1)
            except Empty:
                return "error", "query worker exited without a result"
        if time.monotonic() >= deadline:
            return "error", f"query timed out after {timeout_seconds}s"


def _rows_worker(sql: str, install_repository: str | None, queue: Any) -> None:
    try:
        queue.put(("ok", [list(row) for row in fetch_rows(sql, install_repository=install_repository)]))
    except Exception as exc:  # noqa: BLE001 - serialized back to parent
        queue.put(("error", f"{type(exc).__name__}: {exc}"))


def fetch_rows(sql: str, *, install_repository: str | None) -> list[tuple[Any, ...]]:
    import duckdb

    statements = split_sql_statements(sql)
    if not statements:
        raise ValueError("SQL must contain at least one statement")
    configure_gdal_ca_bundle()
    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": "true"})
    try:
        connection.execute(DUCKDB_HELPERS_PATH.read_text(encoding="utf-8"))
        if install_repository:
            connection.execute(f"FORCE INSTALL open_data_duck FROM '{install_repository}'")
        for statement in statements[:-1]:
            connection.execute(statement)
        return connection.execute(statements[-1]).fetchall()
    finally:
        connection.close()


def _auth_available(source: Source) -> bool:
    import os

    env_var = source.auth.get("env_var")
    return bool(isinstance(env_var, str) and env_var and os.environ.get(env_var))


def _source_file_for(source: Source, registry_path: Path) -> Path | None:
    sources_dir = registry_path.parent / "sources"
    for suffix in SOURCE_FILE_SUFFIXES:
        candidate = sources_dir / f"{source.id}{suffix}"
        if candidate.exists():
            return candidate
    return None


def _result_breaking(result: dict[str, Any]) -> bool:
    return result.get("status") == "breaking" or any(
        isinstance(issue, dict) and issue.get("severity") == "breaking" for issue in result.get("issues", [])
    )


def format_report(report: GateReport) -> str:
    lines = [f"Source PR gate: {'PASS' if report.passed else 'FAIL'} for {', '.join(report.source_ids) or '(no sources)'}"]
    for outcome in report.validations:
        marker = {"ok": "ok ", "skipped": "-- "}.get(outcome.status, "XX ")
        status = f" [{outcome.status}]" if outcome.status in {"breaking", "empty"} else ""
        rows = "" if outcome.direct_rows is None else f" rows direct={outcome.direct_rows} odd={outcome.odd_rows}"
        lines.append(f"  {marker}validation {outcome.validation_id}{status}{rows} {outcome.detail}".rstrip())
    for result in report.canary:
        marker = "XX " if _result_breaking(result) else "ok "
        issues = "; ".join(str(issue.get("message", "")) for issue in result.get("issues", []) if isinstance(issue, dict))
        lines.append(f"  {marker}canary {result.get('table_ref')} [{result.get('status')}] {issues}".rstrip())
    return "\n".join(lines)


def dump_report(report: GateReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
