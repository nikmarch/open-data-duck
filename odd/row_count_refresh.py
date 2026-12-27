"""Weekly per-table row counts for `tables[].rows_estimate` / `rows_as_of` / `rows_basis`.

The hourly source contract canary counts each provider on one stable day per week
(`add_row_counts`) and saves the counts in its report. A weekly job collects those reports and
rewrites only the three `rows_*` lines of each table in `registry/sources/<source-id>.yml`
(`latest_counts`, `apply_counts`). Failures and timeouts keep the previous values.

Basis rules:
- `upstream-reported` tables are left alone: the number comes from the publisher, not ODD.
- tables whose registry text says the facade is a fixed/bounded/smoke sample (or that are
  already marked `sample`) are recorded as `sample`; the count describes the slice.
- everything else is recorded as `full`.

A `full` table that drops to 0 or loses more than half of its rows is recounted once. A confirmed
drop gets one `row-count-drop` issue per source and stays out of the registry until reviewed.
"""

from __future__ import annotations

import multiprocessing as mp
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

import yaml

from odd.registry_model import Source, load_sources
from odd.source_contract_canary import (
    DEFAULT_INSTALL_REPOSITORY,
    DUCKDB_HELPERS_PATH,
    _fit_issue_body,
    _gh,
    _import_duckdb,
    _list_issues,
    _required_filter_where,
    _tracked_issues,
    _wait_for_worker_result,
    configure_gdal_ca_bundle,
    is_upstream_access_error,
    shard_key,
    shard_of,
    table_setup_sql,
)

ROW_DROP_LABEL = "row-count-drop"
# Keeps repo-kanban workers off the issue: accepting a smaller count is a human decision.
ROW_DROP_HOLD_LABEL = "blocked"
COUNT_STATUSES = ("measured", "skipped", "timeout", "unreachable", "failed")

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
    status: str  # one of COUNT_STATUSES
    rows_basis: str | None = None
    rows_estimate: int | None = None
    previous_rows_estimate: int | None = None
    drop: bool | None = None  # True when a recount confirmed a suspicious drop
    counted_at: str | None = None
    error: str | None = None
    seconds: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {key: value for key, value in self.__dict__.items() if value is not None}


def count_day_of(source: Source) -> int:
    """The source's weekly count day, 0 = Sunday to 6 = Saturday (UTC), as in `date +%w`.

    Uses the provider key of the hourly shards, so all sources of a provider are counted in one
    run. 7 and 24 share no factor, so the day is independent of the hour.
    """
    return shard_of(shard_key(source), 7)


def is_row_drop(table: dict[str, Any], rows: int) -> bool:
    """True when `rows` is 0 or less than half of the registry's `full` count."""
    previous = table.get("rows_estimate")
    if table.get("rows_basis") != "full" or not isinstance(previous, int) or previous <= 0:
        return False
    return rows * 2 < previous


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
    basis = table_row_basis(table, source)
    if basis is None:
        return RowCountResult("skipped", error="rows_basis is upstream-reported")
    if _required_filter_where(table):
        return RowCountResult("skipped", basis, error="table needs a filter, so it cannot be counted whole")
    sql = count_sql(str(table["ref"]))
    setup_sql = table_setup_sql(source, table, install_repository=install_repository)
    count = counter or count_rows_with_timeout
    started = datetime.now(UTC)
    try:
        rows = int(count(sql, setup_sql=setup_sql, timeout_seconds=timeout_seconds))
        if is_row_drop(table, rows):
            # One short upstream answer is not a drop. If the recount fails, nothing is confirmed.
            rows = int(count(sql, setup_sql=setup_sql, timeout_seconds=timeout_seconds))
    except Exception as exc:  # noqa: BLE001 - reported per table, never aborts the run
        if isinstance(exc, TimeoutError):
            status = "timeout"
        else:
            status = "unreachable" if is_upstream_access_error(exc) else "failed"
        return RowCountResult(status, basis, error=str(exc), seconds=_elapsed(started))
    return RowCountResult(
        "measured",
        basis,
        rows,
        previous_rows_estimate=table.get("rows_estimate"),
        drop=is_row_drop(table, rows) or None,
        counted_at=datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        seconds=_elapsed(started),
    )


def count_rows_with_timeout(sql: str, *, setup_sql: list[str], timeout_seconds: int) -> int:
    # add_row_counts runs tables on a thread pool; fork() from a threaded parent can deadlock,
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


def add_row_counts(
    report: dict[str, Any],
    registry_path: Path,
    *,
    count_day: int | None = None,
    install_repository: str | None = DEFAULT_INSTALL_REPOSITORY,
    table_timeout_seconds: int = 120,
    jobs: int = 4,
    counter: Callable[..., int] | None = None,
    progress: Callable[[str], None] | None = None,
) -> None:
    """Count the canary report's tables that are due on `count_day` (None: all of them).

    Each due result gains a `row_count` entry. The contract status is never touched, so a slow or
    failing count cannot mark a source as broken.
    """
    tables = _tables_by_ref(registry_path)

    def count(result: dict[str, Any]) -> None:
        source, table = tables[result["table_ref"]]
        # `via_proxy` means the direct read was refused, and counts never go through the proxy.
        if result["status"] not in {"ok", "info"} or result.get("via_proxy"):
            row_count = RowCountResult("skipped", error="no direct schema read passed")
        else:
            row_count = measure_table(
                source,
                table,
                install_repository=install_repository,
                timeout_seconds=table_timeout_seconds,
                counter=counter,
            )
        result["row_count"] = row_count.to_dict()
        if progress:
            detail = row_count.error[:200].splitlines()[0] if row_count.error else f"{row_count.rows_estimate} rows"
            progress(f"count {result['table_ref']} {row_count.status}{' DROP' if row_count.drop else ''}: {detail}")

    due = [
        result
        for result in report["results"]
        if count_day is None or count_day_of(tables[result["table_ref"]][0]) == count_day
    ]
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        list(pool.map(count, due))
    counts = [result["row_count"] for result in due]
    report["row_counts"] = {
        "due": len(due),
        **{status: sum(1 for item in counts if item["status"] == status) for status in COUNT_STATUSES},
        "drop": sum(1 for item in counts if item.get("drop")),
    }


def _tables_by_ref(registry_path: Path) -> dict[str, tuple[Source, dict[str, Any]]]:
    return {
        str(table["ref"]): (source, table)
        for source in load_sources(registry_path)
        for table in source.tables
        if table.get("ref")
    }


# The issue body is the only memory of a drop between weekly counts, so its lines are parsed back.
_DROP_LINE = re.compile(r"^- `(?P<ref>odd\.[^`]+)`: \d+ -> (?P<rows>\d+) rows, counted \S+", re.MULTILINE)


def sync_row_drop_issues(
    report: dict[str, Any], registry_path: Path, *, repo: str | None = None, dry_run: bool = False
) -> list[str]:
    """Keep one `row-count-drop` issue per source with a confirmed drop.

    A listed table leaves the issue when a later count is no longer a drop, or when the registry
    accepts the lower value. A table that was not counted in this run stays listed. This also runs
    on days without counts, so an accepted value closes the issue at the next daily check.
    """
    tables = _tables_by_ref(registry_path)
    by_source: dict[str, list[dict[str, Any]]] = {}
    for result in report["results"]:
        by_source.setdefault(str(result["source_id"]), []).append(result)
    open_issues = _list_issues(repo=repo, label=ROW_DROP_LABEL)
    actions: list[str] = []
    for source_id, results in by_source.items():
        title = f"Row count dropped: {source_id}"
        tracked = _tracked_issues(open_issues, {title})
        number = str(tracked[0]["number"]) if tracked else ""
        body = _gh(["issue", "view", number, "--json", "body", "--jq", ".body"], repo=repo) if tracked else ""
        listed = {match["ref"]: match for match in _DROP_LINE.finditer(body)}
        counted = {
            str(result["table_ref"]): result["row_count"]
            for result in results
            if result.get("row_count", {}).get("status") == "measured"
        }
        dropped = {
            ref: match[0]
            for ref, match in listed.items()
            if ref not in counted and ref in tables and is_row_drop(tables[ref][1], int(match["rows"]))
        }
        for ref, count in counted.items():
            if count.get("drop"):
                before, after = count["previous_rows_estimate"], count["rows_estimate"]
                dropped[ref] = f"- `{ref}`: {before} -> {after} rows, counted {count['counted_at']}"
        if not dropped:
            if tracked:
                actions.append(f"close #{number}: {title}")
                if not dry_run:
                    comment = "The row count recovered, or the registry accepted the new value."
                    _gh(["issue", "close", number, "--comment", comment], repo=repo)
        elif not tracked:
            actions.append(f"create: {title}")
            if not dry_run:
                create = ["issue", "create", "--title", title, "--body-file", "-"]
                create += ["--label", ROW_DROP_LABEL, "--label", ROW_DROP_HOLD_LABEL]
                _gh(create, repo=repo, input_text=row_drop_issue_body(source_id, dropped))
        elif dropped != {ref: match[0] for ref, match in listed.items()}:
            actions.append(f"update #{number}: {title}")
            if not dry_run:
                _gh(["issue", "edit", number, "--body-file", "-"], repo=repo, input_text=row_drop_issue_body(source_id, dropped))
    return actions


def row_drop_issue_body(source_id: str, dropped: dict[str, str]) -> str:
    lines = [
        "The weekly row count found tables that are empty or lost more than half of their rows. A recount agreed.",
        "",
        f"Source: `{source_id}`",
        "",
        "Registry count -> new count:",
        "",
        *(dropped[ref] for ref in sorted(dropped)),
        "",
        "The source contract check only compares columns, so it does not catch this. The new counts stay out of the row-count PR.",
        "",
        "Next step:",
        "",
        "- If upstream or the facade lost rows by mistake, fix it. The issue closes when a later count recovers.",
        f"- If the new count is right, set `rows_estimate` and `rows_as_of` in `registry/sources/{source_id}.yml`. "
        "The next daily check closes the issue.",
    ]
    return _fit_issue_body("\n".join(lines))


def latest_counts(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The newest successful count of each table across canary reports."""
    newest: dict[tuple[str, str], dict[str, Any]] = {}
    for report in reports:
        for result in report.get("results", []):
            count = result.get("row_count", {})
            if count.get("status") != "measured":
                continue
            key = (str(result["source_id"]), str(result["table_id"]))
            # `counted_at` is always UTC in one fixed format, so text order is time order.
            if key not in newest or count["counted_at"] > newest[key]["counted_at"]:
                newest[key] = {"source_id": key[0], "table_id": key[1], **count}
    return [newest[key] for key in sorted(newest)]


def apply_counts(counts: list[dict[str, Any]], sources_dir: Path) -> tuple[list[Path], list[str]]:
    """Write counts into the per-source YAML files. Returns changed paths and one line per count left out."""
    changed: list[Path] = []
    left_out: list[str] = []
    by_source: dict[str, list[dict[str, Any]]] = {}
    for count in counts:
        by_source.setdefault(count["source_id"], []).append(count)
    for source_id, source_counts in by_source.items():
        path = sources_dir / f"{source_id}.yml"
        # A source or table can leave the registry between its count and the collection.
        original = text = path.read_text(encoding="utf-8") if path.is_file() else ""
        tables = {table.get("id"): table for table in (yaml.safe_load(original) or {}).get("tables", [])}
        for count in source_counts:
            name = f"{source_id}/{count['table_id']}"
            table = tables.get(count["table_id"])
            rows, as_of = int(count["rows_estimate"]), count["counted_at"][:10]
            if table is None:
                left_out.append(f"{name}: no longer in the registry")
            elif table.get("rows_basis") == "upstream-reported":
                left_out.append(f"{name}: rows_basis is upstream-reported")
            elif str(table.get("rows_as_of", "")) >= as_of:
                left_out.append(f"{name}: the registry already has a count from {table['rows_as_of']}")
            elif is_row_drop(table, rows):
                left_out.append(f"{name}: suspicious drop {table['rows_estimate']} -> {rows}, needs review")
            else:
                # A basis corrected in the registry after the count wins.
                basis = str(table.get("rows_basis") or count["rows_basis"])
                text = set_table_row_estimate(
                    text, count["table_id"], rows_estimate=rows, rows_as_of=as_of, rows_basis=basis
                )
        if text != original:
            path.write_text(text, encoding="utf-8")
            changed.append(path)
    return changed, left_out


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
