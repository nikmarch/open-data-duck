"""Weekly per-table row-count refresh for `tables[].rows_estimate` / `rows_as_of` / `rows_basis`.

The refresh measures each queryable table through its ODD facade with `count(*)` in a
separate process with a timeout, then rewrites only the three `rows_*` lines of the table
in `registry/sources/<source-id>.yml`. Failures and timeouts keep the previous values.

Basis rules:
- `upstream-reported` tables are left alone: the number comes from the publisher, not ODD.
- tables whose registry text says the facade is a fixed/bounded/smoke sample (or that are
  already marked `sample`) are recorded as `sample`; the count describes the slice.
- everything else is recorded as `full`.
"""

from __future__ import annotations

import multiprocessing as mp
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable

import yaml

from odd.registry_model import Source, load_sources
from odd.source_contract_canary import (
    DEFAULT_INSTALL_REPOSITORY,
    DUCKDB_HELPERS_PATH,
    _import_duckdb,
    _setup_statements_from_sql,
    _table_contract_sql,
    _wait_for_worker_result,
    auth_setting,
    configure_gdal_ca_bundle,
    is_upstream_access_error,
    should_check_source,
)

ROW_FIELDS = ("rows_estimate", "rows_as_of", "rows_basis")
SAMPLE_TEXT = re.compile(
    r"\b(?:fixed|bounded|validation)[- ](?:[\w-]+[- ]){0,3}?sample\b"
    r"|\bsample (?:facade|table)\b"
    r"|\bfacade is a fixed\b",
    re.IGNORECASE,
)
# Discovery paths that cap the rows they return (SODA $limit, ArcGIS resultRecordCount, SQL LIMIT n).
BOUNDED_DISCOVERY = re.compile(r"[$]limit=|resultRecordCount=|\bLIMIT\s+\d+", re.IGNORECASE)


@dataclass(frozen=True)
class RowCountResult:
    source_id: str
    table_id: str
    table_ref: str
    status: str  # measured | skipped | timeout | unreachable | failed
    rows_basis: str | None = None
    rows_estimate: int | None = None
    error: str | None = None
    seconds: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {key: value for key, value in self.__dict__.items() if value is not None}


def table_row_basis(table: dict[str, Any], source: Source | None = None) -> str | None:
    """Return the basis ODD would record, or None when ODD must not measure this table.

    An existing `full` / `sample` basis in the registry wins, so a reviewer corrects a wrong
    first guess once. The first guess is `sample` when the registry text calls the facade a
    fixed/bounded sample or the source's discovery SQL caps its rows; otherwise `full`.
    ("Smoke sample: ..." notes alone do not count: many full tables record their smoke test that way.)
    """
    existing = table.get("rows_basis")
    if existing == "upstream-reported":
        return None
    if existing in {"full", "sample"}:
        return str(existing)
    text = " ".join([str(table.get("description", "")), *(str(item) for item in table.get("warnings") or [])])
    if SAMPLE_TEXT.search(text):
        return "sample"
    if source is not None and BOUNDED_DISCOVERY.search(str(source.discovery.get("discover_sql", ""))):
        return "sample"
    return "full"


def count_sql(table_ref: str) -> str:
    return "\n".join(
        [
            "LOAD open_data_duck;",
            "ATTACH ':memory:' AS odd (TYPE open_data_duck);",
            f"SELECT count(*) FROM {table_ref}",
        ]
    )


def measure_table(
    source: Source,
    table: dict[str, Any],
    *,
    install_repository: str | None = DEFAULT_INSTALL_REPOSITORY,
    timeout_seconds: int = 120,
    counter: Callable[..., int] | None = None,
) -> RowCountResult:
    table_ref = str(table.get("ref", ""))
    table_id = str(table.get("id", table_ref.rsplit(".", 1)[-1]))
    basis = table_row_basis(table, source)
    if basis is None:
        return RowCountResult(source.id, table_id, table_ref, "skipped", error="rows_basis is upstream-reported")
    setup_sql: list[str] = []
    if install_repository:
        setup_sql.append(f"FORCE INSTALL open_data_duck FROM '{install_repository}'")
    setup_sql.extend(
        _setup_statements_from_sql(_table_contract_sql(table) or "", table_ref=table_ref, auth_setting=auth_setting(source))
    )
    started = datetime.now(UTC)
    try:
        rows = (counter or count_rows_with_timeout)(count_sql(table_ref), setup_sql=setup_sql, timeout_seconds=timeout_seconds)
    except TimeoutError as exc:
        return RowCountResult(source.id, table_id, table_ref, "timeout", basis, error=str(exc), seconds=_elapsed(started))
    except Exception as exc:  # noqa: BLE001 - reported per table, never aborts the run
        status = "unreachable" if is_upstream_access_error(exc) else "failed"
        return RowCountResult(source.id, table_id, table_ref, status, basis, error=str(exc), seconds=_elapsed(started))
    return RowCountResult(source.id, table_id, table_ref, "measured", basis, int(rows), seconds=_elapsed(started))


def count_rows_with_timeout(sql: str, *, setup_sql: list[str], timeout_seconds: int) -> int:
    # build_report runs tables on a thread pool; fork() from a threaded parent can deadlock,
    # so each count runs in a freshly spawned interpreter.
    context = mp.get_context("spawn")
    queue = context.Queue()
    process = context.Process(target=_count_rows_worker, args=(sql, setup_sql, queue))
    process.start()
    try:
        try:
            status, payload = _wait_for_worker_result(process, queue, timeout_seconds=timeout_seconds)  # type: ignore[arg-type]
        except TimeoutError as exc:
            raise TimeoutError(f"count(*) timed out after {timeout_seconds}s") from exc
    finally:
        if process.is_alive():
            process.terminate()
        process.join(5)
    if status == "ok":
        return int(payload)
    raise RuntimeError(str(payload))


def _count_rows_worker(sql: str, setup_sql: list[str], queue: mp.Queue[tuple[str, Any]]) -> None:
    try:
        queue.put(("ok", count_rows(sql, setup_sql=setup_sql)))
    except Exception as exc:  # noqa: BLE001 - serialized back to parent process
        queue.put(("error", str(exc)))


def count_rows(sql: str, *, setup_sql: list[str]) -> int:
    duckdb = _import_duckdb()
    configure_gdal_ca_bundle()
    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": "true"})
    try:
        connection.execute(DUCKDB_HELPERS_PATH.read_text(encoding="utf-8"))
        for statement in setup_sql:
            connection.execute(statement)
        statements = [part.strip() for part in sql.split(";") if part.strip()]
        for statement in statements[:-1]:
            connection.execute(statement)
        row = connection.execute(statements[-1]).fetchone()
    finally:
        connection.close()
    if row is None:
        raise RuntimeError("count(*) returned no row")
    return int(row[0])


def build_report(
    registry_path: Path,
    *,
    source_ids: list[str] | None = None,
    install_repository: str | None = DEFAULT_INSTALL_REPOSITORY,
    table_timeout_seconds: int = 120,
    jobs: int = 4,
    counter: Callable[..., int] | None = None,
) -> dict[str, Any]:
    wanted = set(source_ids or [])
    work = [
        (source, table)
        for source in load_sources(registry_path)
        if (not wanted or source.id in wanted) and should_check_source(source)
        for table in source.tables
        if table.get("ref") and _table_contract_sql(table)
    ]
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        results = list(
            pool.map(
                lambda item: measure_table(
                    item[0],
                    item[1],
                    install_repository=install_repository,
                    timeout_seconds=table_timeout_seconds,
                    counter=counter,
                ),
                work,
            )
        )
    statuses = ("measured", "skipped", "timeout", "unreachable", "failed")
    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "summary": {"checked": len(results), **{status: sum(1 for r in results if r.status == status) for status in statuses}},
        "results": [result.to_dict() for result in results],
    }


def apply_report(report: dict[str, Any], sources_dir: Path, *, as_of: date) -> list[Path]:
    """Write measured rows_* values into the per-source YAML files. Returns changed paths."""
    by_source: dict[str, list[dict[str, Any]]] = {}
    for result in report.get("results", []):
        if result.get("status") == "measured":
            by_source.setdefault(str(result["source_id"]), []).append(result)
    changed: list[Path] = []
    for source_id, results in sorted(by_source.items()):
        path = sources_dir / f"{source_id}.yml"
        original = path.read_text(encoding="utf-8")
        text = original
        for result in results:
            text = set_table_row_estimate(
                text,
                str(result["table_id"]),
                rows_estimate=int(result["rows_estimate"]),
                rows_as_of=as_of.isoformat(),
                rows_basis=str(result["rows_basis"]),
            )
        if text != original:
            path.write_text(text, encoding="utf-8")
            changed.append(path)
    return changed


def set_table_row_estimate(text: str, table_id: str, *, rows_estimate: int, rows_as_of: str, rows_basis: str) -> str:
    """Set the rows_* keys of one `tables[]` item without reformatting the rest of the YAML file.

    The three lines are placed right after the table's `ref:` line. The result is re-parsed and
    must equal the original document plus exactly these three keys, or a ValueError is raised.
    """
    lines = text.splitlines(keepends=True)
    start, end, key_indent = _table_item_span(lines, table_id)
    kept: list[str] = []
    ref_index: int | None = None
    for offset, line in enumerate(lines[start:end]):
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        is_item_key = indent == key_indent or (offset == 0 and stripped.startswith("- "))
        if indent == key_indent and stripped.split(":", 1)[0] in ROW_FIELDS:
            continue
        kept.append(line)
        key = stripped[2:] if offset == 0 and stripped.startswith("- ") else stripped
        if is_item_key and key.startswith("ref:"):
            ref_index = len(kept)
    if ref_index is None:
        raise ValueError(f"table {table_id!r} has no ref: line")
    pad = " " * key_indent
    inserted = [
        f"{pad}rows_estimate: {rows_estimate}\n",
        f"{pad}rows_as_of: '{rows_as_of}'\n",
        f"{pad}rows_basis: {rows_basis}\n",
    ]
    kept[ref_index:ref_index] = inserted
    updated = "".join(lines[:start] + kept + lines[end:])
    _assert_only_row_fields_changed(text, updated, table_id, rows_estimate, rows_as_of, rows_basis)
    return updated


def _table_item_span(lines: list[str], table_id: str) -> tuple[int, int, int]:
    tables_line = next((index for index, line in enumerate(lines) if line.rstrip() == "tables:"), None)
    if tables_line is None:
        raise ValueError("source file has no top-level tables: key")
    item_pattern = re.compile(rf"- id: ['\"]?{re.escape(table_id)}['\"]?")
    item_indent = -1
    start = -1
    for index in range(tables_line + 1, len(lines)):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        is_item = line.lstrip(" ").startswith("- ")
        if item_indent < 0:
            if not is_item:
                break
            item_indent = indent
        if indent < item_indent or (indent == item_indent and not is_item):
            # a top-level key ends the tables list
            if start >= 0:
                return start, index, item_indent + 2
            break
        if indent == item_indent and is_item:
            if start >= 0:
                return start, index, item_indent + 2
            if item_pattern.fullmatch(line.strip()):
                start = index
    if start < 0:
        raise ValueError(f"table {table_id!r} not found")
    return start, len(lines), item_indent + 2


def _assert_only_row_fields_changed(
    before: str, after: str, table_id: str, rows_estimate: int, rows_as_of: str, rows_basis: str
) -> None:
    old = yaml.safe_load(before)
    new = yaml.safe_load(after)
    for table in old.get("tables", []):
        if table.get("id") == table_id:
            for field in ROW_FIELDS:
                table.pop(field, None)
            table.update({"rows_estimate": rows_estimate, "rows_as_of": rows_as_of, "rows_basis": rows_basis})
    if old != new:
        raise ValueError(f"refusing to write {table_id!r}: YAML edit changed more than rows_* fields")


def _elapsed(started: datetime) -> float:
    return round((datetime.now(UTC) - started).total_seconds(), 1)
