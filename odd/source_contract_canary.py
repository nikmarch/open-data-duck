from __future__ import annotations

import hashlib
import importlib
import json
import multiprocessing as mp
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Empty
from typing import Any, Callable, MutableMapping
from urllib.parse import quote, unquote, urlsplit
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

import yaml

from odd.registry_model import Source, load_sources, _mapping_list
from odd.schema_manifest import SchemaColumn, canonical_type, split_sql_statements

DUCKDB_HELPERS_PATH = Path(__file__).resolve().parents[1] / "sql" / "open_data_duck.sql"
DEFAULT_INSTALL_REPOSITORY = "https://nikmarch.github.io/open-data-duck/extensions"
# Optional `http://[user:pass@]host:port` proxy. Only tables an upstream refuses (HTTP 401/403,
# typically a CDN blocking GitHub runner IPs) are retried through it; unset keeps today's behavior.
HTTP_PROXY_ENV_VAR = "CANARY_HTTP_PROXY"
# A refused table is first HEAD-probed through the proxy (a few KB). The proxied schema read is
# skipped when the file is a whole-archive read or larger than this: DuckDB has to pull the full
# ZIP/gzip stream to find a member, so a `LIMIT 0` on a 300 MB archive costs 300 MB of quota.
PROXY_SCHEMA_PROBE_MAX_BYTES = 8 * 1024 * 1024
_WHOLE_FILE_SUFFIXES = (".zip", ".gz", ".bz2", ".zst", ".xz", ".7z")
CONTRACT_LABEL = "source-contract-broken"
UNREACHABLE_LABEL = "upstream-unreachable"
# Keeps repo-kanban workers off an unreachable-upstream issue. A person removes it: an agent
# cannot fix a server that is down.
UNREACHABLE_HOLD_LABEL = "blocked"
# An upstream that stays unreachable this many daily runs becomes a real contract issue.
UNREACHABLE_ESCALATION_DAYS = 3
# The registry comes from `main`, the extension from GitHub Pages, which publishes some minutes
# after a merge. A table newer than this may be missing from the extension; an older one means
# publishing is stuck.
NOT_PUBLISHED_YET = "not-published-yet"
PUBLISH_GRACE = timedelta(hours=24)
# GDAL inside the DuckDB spatial extension ships its own libcurl whose compiled-in
# CA path does not exist on Debian/Ubuntu hosts, so `/vsicurl/` HTTPS opens fail
# with a bare "Could not open GDAL dataset" unless a CA bundle is pointed at
# explicitly. These env vars are honoured by GDAL's curl HTTP layer.
GDAL_CA_BUNDLE_ENV_VARS = ("CURL_CA_BUNDLE", "SSL_CERT_FILE")
SYSTEM_CA_BUNDLE_CANDIDATES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/pki/tls/cacert.pem",
    "/etc/ssl/cert.pem",
    "/usr/lib/ssl/cert.pem",
)


@dataclass(frozen=True)
class ContractIssue:
    severity: str
    classification: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "severity": self.severity,
            "classification": self.classification,
            "message": self.message,
        }


@dataclass(frozen=True)
class HttpProxy:
    """DuckDB httpfs proxy settings parsed from a `http://[user:pass@]host[:port]` URL."""

    host: str
    username: str | None = None
    password: str | None = None

    @classmethod
    def from_url(cls, url: str | None) -> HttpProxy | None:
        if url is None or not url.strip():
            return None
        url = url.strip()
        parsed = urlsplit(url if "://" in url else f"http://{url}")
        if parsed.scheme != "http":
            raise ValueError(f"{HTTP_PROXY_ENV_VAR} scheme {parsed.scheme!r} is not supported; DuckDB speaks plain HTTP to a proxy")
        if not parsed.hostname:
            raise ValueError(f"{HTTP_PROXY_ENV_VAR} must include a proxy host")
        host = parsed.hostname if parsed.port is None else f"{parsed.hostname}:{parsed.port}"
        return cls(
            host=host,
            username=unquote(parsed.username) if parsed.username else None,
            password=unquote(parsed.password) if parsed.password else None,
        )

    def setup_statements(self) -> list[str]:
        statements = [f"SET http_proxy = {_sql_literal(self.host)}"]
        if self.username is not None:
            statements.append(f"SET http_proxy_username = {_sql_literal(self.username)}")
        if self.password is not None:
            statements.append(f"SET http_proxy_password = {_sql_literal(self.password)}")
        return statements

    def url(self) -> str:
        """`http://[user:pass@]host[:port]` for urllib's ProxyHandler."""
        auth = ""
        if self.username is not None:
            auth = quote(self.username, safe="")
            if self.password is not None:
                auth += ":" + quote(self.password, safe="")
            auth += "@"
        return f"http://{auth}{self.host}"


def http_proxy_from_env(environ: MutableMapping[str, str] | None = None) -> HttpProxy | None:
    env = os.environ if environ is None else environ
    return HttpProxy.from_url(env.get(HTTP_PROXY_ENV_VAR))


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


@dataclass(frozen=True)
class TableContractResult:
    source_id: str
    table_id: str
    table_ref: str
    status: str
    expected_columns: list[str]
    current_columns: list[SchemaColumn]
    issues: list[ContractIssue]
    error: str | None = None
    validation_id: str | None = None
    via_proxy: bool = False

    @property
    def breaking(self) -> bool:
        return self.status == "breaking" or any(issue.severity == "breaking" for issue in self.issues)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "source_id": self.source_id,
            "table_id": self.table_id,
            "table_ref": self.table_ref,
            "status": self.status,
            "expected_columns": self.expected_columns,
            "current_columns": [column.to_dict() for column in self.current_columns],
            "issues": [issue.to_dict() for issue in self.issues],
        }
        if self.error:
            data["error"] = self.error
        if self.validation_id:
            data["validation_id"] = self.validation_id
        if self.via_proxy:
            data["via_proxy"] = True
        return data


def build_report(
    registry_path: Path,
    *,
    source_ids: list[str] | None = None,
    install_repository: str | None = DEFAULT_INSTALL_REPOSITORY,
    table_timeout_seconds: int = 120,
    jobs: int = 1,
    http_proxy: HttpProxy | None = None,
    shard: tuple[int, int] | None = None,
    progress: Callable[[str], None] | None = None,
    repo: str | None = None,
) -> dict[str, Any]:
    """Check every table; `progress` gets one line up front and one per table as it completes.

    `shard=(index, count)` restricts the run to the sources whose `shard_of` bucket is `index`,
    so `count` runs spread over a day together cover the whole registry exactly once.
    """
    all_sources = load_sources(registry_path)
    sources = _shard_sources(_selected_sources(all_sources, source_ids or []), shard)
    work = [
        (source, table)
        for source in sources
        if should_check_source(source)
        for table in source.tables
        if table.get("ref") and _table_contract_sql(table)
    ]
    jobs = max(1, jobs)
    if progress:
        scope = f" (shard {shard[0]}/{shard[1]})" if shard else ""
        progress(f"Checking {len(work)} tables from {len({source.id for source, _ in work})} sources with {jobs} jobs{scope}")

    unpublished = _unpublished_tables(
        work,
        install_repository=install_repository,
        timeout_seconds=table_timeout_seconds,
        repo=repo,
        progress=progress,
    )

    def check(item: tuple[Source, dict[str, Any]]) -> tuple[TableContractResult, float]:
        started = time.monotonic()
        if issue := unpublished.get(str(item[1]["ref"])):
            return _unpublished_result(*item, issue), time.monotonic() - started
        result = check_table(
            item[0],
            item[1],
            install_repository=install_repository,
            table_timeout_seconds=table_timeout_seconds,
            http_proxy=http_proxy,
        )
        return result, time.monotonic() - started

    # Each check runs the inspection in its own subprocess, so a thread pool only
    # overlaps the upstream round trips. Futures are collected in registry order;
    # progress lines go out in completion order so a long run shows it is alive.
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(check, item) for item in work]
        for done, future in enumerate(as_completed(futures), start=1):
            if progress:
                progress(_progress_line(done, len(futures), *future.result()))
        results = [future.result()[0] for future in futures]
    summary = {
        "checked": len(results),
        "breaking": sum(1 for result in results if result.breaking),
        "ok": sum(1 for result in results if result.status == "ok"),
        "info": sum(1 for result in results if result.status == "info"),
        "skipped": sum(1 for result in results if result.status == "skipped"),
        "unreachable": sum(1 for result in results if result.status == "unreachable"),
    }
    if http_proxy is not None:
        summary["via_proxy"] = sum(1 for result in results if result.via_proxy)
    selected = {source.id for source in sources}
    unchecked = {
        provider_of(str(table["ref"]))
        for source in all_sources
        if source.id not in selected and should_check_source(source)
        for table in source.tables
        if table.get("ref")
    }
    report: dict[str, Any] = {
        "generated_at": _utc_now(),
        "summary": summary,
        "partial_providers": sorted(unchecked & {provider_of(str(table["ref"])) for _, table in work}),
        "results": [result.to_dict() for result in results],
    }
    if shard is not None:
        report["shard"] = {"index": shard[0], "count": shard[1]}
    return report


def published_table_refs(install_repository: str, *, timeout_seconds: int = 120) -> set[str]:
    """Table refs embedded in the extension that `install_repository` serves right now."""
    queue: mp.Queue[tuple[str, Any]] = mp.Queue()
    process = mp.Process(target=_published_table_refs_worker, args=(install_repository, queue))
    process.start()
    try:
        status, payload = _wait_for_worker_result(process, queue, timeout_seconds=timeout_seconds)
    finally:
        if process.is_alive():
            process.terminate()
        process.join(5)
    if status != "ok":
        raise RuntimeError(str(payload))
    if not payload:
        raise RuntimeError("the published extension lists no tables")
    return set(payload)


def _published_table_refs_worker(install_repository: str, queue: mp.Queue[tuple[str, Any]]) -> None:
    try:
        connection = _import_duckdb().connect(":memory:", config={"allow_unsigned_extensions": "true"})
        try:
            connection.execute(f"FORCE INSTALL open_data_duck FROM {_sql_literal(install_repository)}")
            connection.execute("LOAD open_data_duck")
            rows = connection.execute("SELECT table_reference FROM open_data_tables()").fetchall()
        finally:
            connection.close()
        queue.put(("ok", [str(row[0]) for row in rows]))
    except Exception as exc:  # noqa: BLE001 - serialized back to parent process
        queue.put(("error", str(exc)))


def tables_landed_at(source_id: str, table_refs: set[str], *, repo: str | None = None) -> dict[str, datetime]:
    """When each table ref landed in the source's registry file on the default branch.

    The file's oldest commit dates the source, not a table added later, so this walks the file's
    commits from the newest back to the first one without the ref. Refs whose history cannot be
    read are left out. Asks the GitHub API because the workflow checkout is shallow.
    """
    # `gh` fills {owner}/{repo} from the checkout.
    api = f"repos/{repo or '{owner}/{repo}'}"
    path = f"registry/sources/{quote(source_id)}.yml"
    landed: dict[str, datetime] = {}
    pending = set(table_refs)
    since: datetime | None = None
    try:
        for commit in json.loads(_gh(["api", f"{api}/commits?path={path}&per_page=100"])):
            raw = _gh(["api", "-H", "Accept: application/vnd.github.raw", f"{api}/contents/{path}?ref={commit['sha']}"])
            present = {table.get("ref") for table in _mapping_list(yaml.safe_load(raw).get("tables"))}
            if since is not None:
                landed.update(dict.fromkeys(pending - present, since))
            pending &= present
            if not pending:
                return landed
            since = datetime.fromisoformat(commit["commit"]["committer"]["date"].replace("Z", "+00:00"))
    except (OSError, subprocess.CalledProcessError, ValueError, LookupError, TypeError, AttributeError, yaml.YAMLError):
        return landed
    if since is not None:
        landed.update(dict.fromkeys(pending, since))
    return landed


def _unpublished_tables(
    work: list[tuple[Source, dict[str, Any]]],
    *,
    install_repository: str | None,
    timeout_seconds: int,
    repo: str | None,
    progress: Callable[[str], None] | None,
) -> dict[str, ContractIssue]:
    """Selected table refs the published extension does not contain, with the verdict for each."""
    if not install_repository or not work:
        return {}
    try:
        published = published_table_refs(install_repository, timeout_seconds=timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - without the list every table is checked
        if progress:
            progress(f"Could not list published tables, checking every table: {exc}")
        return {}
    missing: dict[str, set[str]] = {}
    for source, table in work:
        if (table_ref := str(table["ref"])) not in published:
            missing.setdefault(source.id, set()).add(table_ref)
    now = datetime.now(UTC)
    verdicts: dict[str, ContractIssue] = {}
    for source_id, table_refs in missing.items():
        landed = tables_landed_at(source_id, table_refs, repo=repo)
        verdicts.update({table_ref: _unpublished_issue(landed.get(table_ref), now) for table_ref in table_refs})
    return verdicts


def _unpublished_issue(landed_at: datetime | None, now: datetime) -> ContractIssue:
    if landed_at is None:
        message = "table is missing from the published extension and its merge time is unknown"
    elif now - landed_at < PUBLISH_GRACE:
        message = f"table landed on main at {landed_at.isoformat()}; the published extension does not contain it yet"
        return ContractIssue("info", NOT_PUBLISHED_YET, message)
    else:
        message = (
            f"table landed on main at {landed_at.isoformat()} but is still missing from the published extension; "
            "check the GitHub Pages workflow"
        )
    return ContractIssue("breaking", "inspection-failed", message)


def _unpublished_result(source: Source, table: dict[str, Any], issue: ContractIssue) -> TableContractResult:
    table_ref = str(table["ref"])
    validation = _table_contract_validation(table) or {}
    return TableContractResult(
        source_id=source.id,
        table_id=str(table.get("id", table_ref.rsplit(".", 1)[-1])),
        table_ref=table_ref,
        validation_id=str(validation.get("id", table_ref)),
        status="breaking" if issue.severity == "breaking" else "skipped",
        expected_columns=sorted(str(name) for name in table.get("columns_hint", {})),
        current_columns=[],
        issues=[issue],
        error=issue.message,
    )


def _progress_line(done: int, total: int, result: TableContractResult, seconds: float) -> str:
    line = f"[{done}/{total}] {result.source_id}/{result.table_id} {result.status} {seconds:.0f}s"
    if result.via_proxy:
        line += " via proxy"
    if result.error:
        line += f": {result.error.splitlines()[0][:200]}"
    return line


def should_check_source(source: Source) -> bool:
    if source.status in {"metadata-only", "connector-blocked", "deprecated"}:
        return False
    if source.auth.get("required") and not _auth_available(source):
        return False
    return any(_table_contract_sql(table) for table in source.tables if table.get("ref"))


def check_source(
    source: Source,
    *,
    install_repository: str | None = DEFAULT_INSTALL_REPOSITORY,
    table_timeout_seconds: int = 120,
    http_proxy: HttpProxy | None = None,
) -> list[TableContractResult]:
    return [
        check_table(
            source,
            table,
            install_repository=install_repository,
            table_timeout_seconds=table_timeout_seconds,
            http_proxy=http_proxy,
        )
        for table in source.tables
        if table.get("ref") and _table_contract_sql(table)
    ]


def check_table(
    source: Source,
    table: dict[str, Any],
    *,
    install_repository: str | None = DEFAULT_INSTALL_REPOSITORY,
    table_timeout_seconds: int = 120,
    schema_inspection_attempts: int = 2,
    http_proxy: HttpProxy | None = None,
    head: Callable[..., UpstreamHead] | None = None,
) -> TableContractResult:
    table_ref = str(table.get("ref", ""))
    table_id = str(table.get("id", table_ref.rsplit(".", 1)[-1]))
    validation = _table_contract_validation(table)
    validation_id = str(validation.get("id", table_ref)) if validation else table_ref
    expected_columns = sorted(str(name) for name in dict(table.get("columns_hint", {})).keys())
    sql = _table_contract_schema_sql(table_ref, where=_required_filter_where(table))
    setup_sql = table_setup_sql(source, table, install_repository=install_repository)

    via_proxy = False
    head_only: UpstreamHead | None = None
    try:
        try:
            current_columns = inspect_table_schema_with_retries(
                sql,
                setup_sql=setup_sql,
                timeout_seconds=table_timeout_seconds,
                attempts=schema_inspection_attempts,
            )
        except Exception as direct_exc:  # noqa: BLE001 - decides between proxy retry and report
            if http_proxy is None or not is_access_refused_error(direct_exc):
                raise
            # The upstream answered but refused this client, usually a CDN blocking the runner's
            # IP range. Retry through the proxy, cheapest probe first: a HEAD on the refused URL
            # (a few KB) proves the file is still there and tells its size. The proxied schema read
            # only follows when it is cheap; a `LIMIT 0` on a ZIP or gzip member still streams the
            # whole archive, so large and whole-file reads stop at the HEAD. If the proxy fails too,
            # report the direct error so the result is never worse than without a proxy. The
            # extension install stays direct: GitHub Pages does not block runners.
            refused_url = refused_url_from_error(direct_exc)
            if refused_url:
                try:
                    probe = (head or probe_upstream_head)(refused_url, http_proxy, timeout_seconds=table_timeout_seconds)
                except Exception:  # noqa: BLE001 - the direct failure is the one worth reporting
                    raise direct_exc from None
                if not probe.ok:
                    raise direct_exc from None
                if not probe.schema_read_affordable:
                    head_only = probe
                    via_proxy = True
                    current_columns = []
            if head_only is None:
                try:
                    current_columns = inspect_table_schema_with_retries(
                        sql,
                        setup_sql=_with_proxy_setup(setup_sql, http_proxy),
                        timeout_seconds=table_timeout_seconds,
                        attempts=1,
                    )
                except Exception:  # noqa: BLE001 - the direct failure is the one worth reporting
                    raise direct_exc from None
                via_proxy = True
    except Exception as exc:  # noqa: BLE001 - captured in machine-readable report
        error = str(exc)
        web_page = None if is_upstream_access_error(exc) else redirected_web_page(exc)
        if web_page:
            error = f"upstream redirected the data file to a web page: {web_page}\n{error}"
        if web_page or is_upstream_access_error(exc):
            return TableContractResult(
                source_id=source.id,
                table_id=table_id,
                table_ref=table_ref,
                validation_id=validation_id,
                status="unreachable",
                expected_columns=expected_columns,
                current_columns=[],
                issues=[ContractIssue("warning", UNREACHABLE_LABEL, f"upstream unreachable: {error}")],
                error=error,
            )
        return TableContractResult(
            source_id=source.id,
            table_id=table_id,
            table_ref=table_ref,
            validation_id=validation_id,
            status="breaking",
            expected_columns=expected_columns,
            current_columns=[],
            issues=[ContractIssue("breaking", "inspection-failed", f"schema inspection failed: {exc}")],
            error=str(exc),
        )

    if head_only is not None:
        issues = [ContractIssue("info", "proxy-head-only", head_only.describe())]
    else:
        issues = compare_table_columns(expected_columns, current_columns)
    status = _status_for_issues(issues)
    return TableContractResult(
        source_id=source.id,
        table_id=table_id,
        table_ref=table_ref,
        validation_id=validation_id,
        status=status,
        expected_columns=expected_columns,
        current_columns=current_columns,
        issues=issues,
        via_proxy=via_proxy,
    )


@dataclass(frozen=True)
class UpstreamHead:
    """Result of a proxied HEAD on the URL an upstream refused directly."""

    url: str
    status: int
    content_length: int | None = None
    etag: str | None = None
    last_modified: str | None = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def whole_file_read(self) -> bool:
        """True when DuckDB must stream the whole object to read a schema (archives, gzip)."""
        path = urlsplit(self.url).path.lower()
        return path.endswith(_WHOLE_FILE_SUFFIXES)

    @property
    def schema_read_affordable(self) -> bool:
        if self.whole_file_read:
            return False
        if self.content_length is None:
            return False
        return self.content_length <= PROXY_SCHEMA_PROBE_MAX_BYTES

    def describe(self) -> str:
        size = f"{self.content_length} bytes" if self.content_length is not None else "unknown size"
        stamp = self.last_modified or self.etag or "no validator"
        reason = "whole-archive read" if self.whole_file_read else f"over {PROXY_SCHEMA_PROBE_MAX_BYTES} bytes"
        return (
            f"upstream refuses the runner IP; proxied HEAD {self.status} ({size}, {stamp}) confirms the file; "
            f"schema read skipped to save proxy quota ({reason})"
        )


def refused_url_from_error(error: Exception | str) -> str | None:
    """Pull the URL out of a DuckDB `HTTP GET error on '<url>' (HTTP 403 ...)` message."""
    match = re.search(r"HTTP (?:GET|HEAD) error on '([^']+)'", str(error))
    return match.group(1) if match else None


def probe_upstream_head(url: str, http_proxy: HttpProxy, *, timeout_seconds: int = 30) -> UpstreamHead:
    """HEAD `url` through `http_proxy` (CONNECT tunnel); costs headers only, never a body."""
    proxy_url = http_proxy.url()
    opener = build_opener(ProxyHandler({"http": proxy_url, "https": proxy_url}))
    request = Request(url, method="HEAD", headers={"User-Agent": "open-data-duck-canary"})
    try:
        with opener.open(request, timeout=min(timeout_seconds, 60)) as response:
            headers = response.headers
            status = response.status
    except HTTPError as exc:
        return UpstreamHead(url=url, status=exc.code)
    length = headers.get("Content-Length")
    return UpstreamHead(
        url=url,
        status=status,
        content_length=int(length) if length and length.isdigit() else None,
        etag=headers.get("ETag"),
        last_modified=headers.get("Last-Modified"),
    )


def _with_proxy_setup(setup_sql: list[str], http_proxy: HttpProxy) -> list[str]:
    """Apply the proxy settings after the extension install but before any upstream access."""
    install, rest = [], []
    for statement in setup_sql:
        (install if _normalize_sql_statement(statement).startswith("force install ") else rest).append(statement)
    return [*install, *http_proxy.setup_statements(), *rest]


TRANSIENT_UPSTREAM_ATTEMPTS = 4
TRANSIENT_UPSTREAM_BACKOFF_SECONDS = (5.0, 15.0, 30.0)
_TRANSIENT_HTTP_STATUSES = ("408", "425", "429", "500", "502", "503", "504")
_TRANSIENT_ERROR_MARKERS = (
    "timed out",
    "timeout",
    "connection error",
    "could not establish connection",
    "connection reset",
    "failure when receiving data from the peer",
    "failure when sending data to the peer",
    "connection refused",
    "could not resolve hostname",
    "temporarily unavailable",
    # DuckDB httpfs aborts a read when the ETag differs between requests for the same file,
    # e.g. a CDN answering one request with W/"x" and the next with "x" (stac.overturemaps.org).
    "this likely means the remote file has changed",
    # DuckDB 2.0 httpfs wording for the same event: the ranged read carries If-Match with the
    # ETag seen on open and the server answers 412 (results.aec.gov.au behind CloudFront).
    "changed after it was opened",
)


def is_transient_upstream_error(error: Exception | str) -> bool:
    """Return True when a schema inspection failure looks like a flaky upstream, not a contract change.

    Common Crawl's CDX index, for example, answers HTTP HEAD with intermittent 504/400 while the
    registry columns are unchanged. Those failures deserve a paced retry instead of a GitHub issue.
    """
    message = str(error).lower()
    for status in _TRANSIENT_HTTP_STATUSES:
        if f"returned http {status}" in message or f"http {status} " in message:
            return True
    return any(marker in message for marker in _TRANSIENT_ERROR_MARKERS)


# Access refusals: the upstream answered but would not serve this client (often a CDN
# blocking CI runner IPs). 404/410 stay breaking because a vanished file is a real
# contract change.
_ACCESS_DENIED_HTTP_STATUSES = ("401", "403")


def is_access_refused_error(error: Exception | str) -> bool:
    """Return True when the upstream answered with HTTP 401/403, i.e. it refused this client.

    This is the only failure the optional HTTP proxy fallback retries: a different egress IP can
    fix a CDN block, but not a timeout, a 5xx, or a missing file.
    """
    message = str(error).lower()
    return any(f"http {status}" in message for status in _ACCESS_DENIED_HTTP_STATUSES)


def is_upstream_access_error(error: Exception | str) -> bool:
    """Return True when a failure says the upstream could not be reached, not that its schema changed.

    Covers the transient errors that `is_transient_upstream_error` retries, plus HTTP 401/403
    refusals. Such failures are reported as `unreachable` and only escalate to a contract issue
    after `UNREACHABLE_ESCALATION_DAYS` consecutive daily runs.
    """
    return is_transient_upstream_error(error) or is_access_refused_error(error)


def redirected_web_page(error: Exception | str) -> str | None:
    """Return the final URL when the data file named in `error` now redirects to a web page.

    During an outage some hosts (results.aec.gov.au) redirect every file to their home page. DuckDB
    follows the redirect and then fails to parse HTML, which looks like a schema change. Errors that
    carry an HTTP status already say what happened, so they are not probed.
    """
    message = str(error)
    # DuckDB also quotes a truncated copy of the SQL; only a URL with its closing quote is complete.
    match = re.search(r"""(["'])(https?://[^\s"']+)\1""", message)
    if not match or re.search(r"\bHTTP \d{3}\b", message):
        return None
    url = match.group(2)
    try:
        with urlopen(Request(url, headers={"User-Agent": "open-data-duck-canary"}), timeout=30) as response:
            final_url = response.geturl()
            is_html = response.headers.get_content_type() == "text/html"
    except (OSError, ValueError):
        return None
    return final_url if is_html and final_url != url else None


def inspect_table_schema_with_retries(
    sql: str,
    *,
    setup_sql: list[str] | None = None,
    timeout_seconds: int = 120,
    attempts: int = 2,
    transient_attempts: int = TRANSIENT_UPSTREAM_ATTEMPTS,
    backoff_seconds: tuple[float, ...] | None = None,
    sleep: Any = time.sleep,
    clock: Any = time.monotonic,
) -> list[SchemaColumn]:
    """Inspect a table schema, retrying transient upstream failures with a pause between attempts.

    Every error gets `attempts` back-to-back tries. Errors that look like upstream flakiness
    (HTTP 5xx/429, connection resets) get up to `transient_attempts` tries with
    `backoff_seconds` between them, so a single bad gateway response does not open an issue.

    Two limits keep a dead upstream from eating the run: an inspection that hits
    `timeout_seconds` is not retried at all (one full wait is the evidence; the unreachable
    issue escalates only after days), and transient retries stop once `timeout_seconds` of
    wall time has gone into the table. A 503 that DuckDB already retried internally takes
    over a minute per attempt, so without the budget one table could cost nine minutes.
    """
    # Resolved at call time so tests (and operators) can override the module constant.
    if backoff_seconds is None:
        backoff_seconds = TRANSIENT_UPSTREAM_BACKOFF_SECONDS
    last_error: Exception | None = None
    max_attempts = max(1, attempts)
    started = clock()
    attempt = 0
    while attempt < max_attempts:
        attempt += 1
        try:
            return inspect_table_schema_with_timeout(sql, setup_sql=setup_sql, timeout_seconds=timeout_seconds)
        except TimeoutError:
            raise
        except Exception as exc:  # noqa: BLE001 - final failure is reported in the canary result
            last_error = exc
            if is_transient_upstream_error(exc):
                max_attempts = max(max_attempts, transient_attempts)
                if attempt < max_attempts:
                    pause = backoff_seconds[min(attempt - 1, len(backoff_seconds) - 1)] if backoff_seconds else 0.0
                    if clock() - started + pause >= timeout_seconds:
                        break
                    sleep(pause)
    if last_error is None:  # pragma: no cover - max(1, attempts) guarantees at least one try
        raise RuntimeError("schema inspection failed without an exception")
    raise last_error


def inspect_table_schema_with_timeout(
    sql: str,
    *,
    setup_sql: list[str] | None = None,
    timeout_seconds: int = 120,
) -> list[SchemaColumn]:
    queue: mp.Queue[tuple[str, Any]] = mp.Queue()
    process = mp.Process(target=_inspect_table_schema_worker, args=(sql, setup_sql or [], queue))
    process.start()
    try:
        status, payload = _wait_for_worker_result(process, queue, timeout_seconds=timeout_seconds)
    finally:
        if process.is_alive():
            process.terminate()
        process.join(5)
    if status == "ok":
        return [SchemaColumn.from_mapping(column) for column in payload]
    raise RuntimeError(str(payload))


def _wait_for_worker_result(
    process: mp.Process,
    queue: mp.Queue[tuple[str, Any]],
    *,
    timeout_seconds: int,
) -> tuple[str, Any]:
    # Drain the queue while the worker is still running. Joining first deadlocks on
    # wide schemas: the worker cannot exit until its result is flushed through the
    # queue pipe, and the pipe only drains when the parent reads from it.
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            return queue.get(timeout=min(0.25, max(0.0, deadline - time.monotonic())))
        except Empty:
            pass
        if not process.is_alive():
            try:
                return queue.get(timeout=1)
            except Empty as exc:
                raise RuntimeError("schema inspection worker exited without a result") from exc
        if time.monotonic() >= deadline:
            raise TimeoutError(f"schema inspection timed out after {timeout_seconds}s")


def inspect_table_schema(sql: str, *, setup_sql: list[str] | None = None) -> list[SchemaColumn]:
    try:
        duckdb = _import_duckdb()
    except ImportError as exc:  # pragma: no cover - exercised only without dev extra
        raise RuntimeError("DuckDB is required for source contract inspection; install the dev extra") from exc

    statements = split_sql_statements(sql)
    if not statements:
        raise ValueError("SQL must contain at least one statement")

    configure_gdal_ca_bundle()
    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": "true"})
    try:
        connection.execute(DUCKDB_HELPERS_PATH.read_text(encoding="utf-8"))
        for statement in setup_sql or []:
            connection.execute(statement)
        for statement in statements[:-1]:
            connection.execute(statement)
        rows = connection.execute("SELECT name, duckdb_type, nullable FROM open_data_schema(?)", [statements[-1]]).fetchall()
    finally:
        connection.close()

    return [SchemaColumn(name=str(row[0]), duckdb_type=canonical_type(str(row[1])), nullable=bool(row[2])) for row in rows]


def configure_gdal_ca_bundle(
    environ: MutableMapping[str, str] | None = None,
    candidates: tuple[str, ...] = SYSTEM_CA_BUNDLE_CANDIDATES,
) -> str | None:
    """Point GDAL's bundled libcurl at the system CA bundle for `/vsicurl/` HTTPS.

    Returns the bundle path that was applied, or None when nothing changed. Any
    CA variable the caller already exported is respected and left untouched.
    """

    env = os.environ if environ is None else environ
    if any(env.get(name) for name in GDAL_CA_BUNDLE_ENV_VARS):
        return None
    for candidate in candidates:
        if Path(candidate).is_file():
            for name in GDAL_CA_BUNDLE_ENV_VARS:
                env[name] = candidate
            return candidate
    return None


def _inspect_table_schema_worker(sql: str, setup_sql: list[str], queue: mp.Queue[tuple[str, Any]]) -> None:
    try:
        queue.put(("ok", [column.to_dict() for column in inspect_table_schema(sql, setup_sql=setup_sql)]))
    except Exception as exc:  # noqa: BLE001 - serialized back to parent process
        queue.put(("error", str(exc)))


def compare_table_columns(expected_columns: list[str], current_columns: list[SchemaColumn]) -> list[ContractIssue]:
    issues: list[ContractIssue] = []
    current_names = {column.name for column in current_columns}
    for name in expected_columns:
        if name not in current_names:
            issues.append(ContractIssue("breaking", "missing-column", f"missing expected column: {name}"))
    added = sorted(current_names - set(expected_columns)) if expected_columns else []
    if added:
        issues.append(ContractIssue("info", "added-column", f"observed extra columns: {', '.join(added)}"))
    return issues


def sync_github_issues(
    report: dict[str, Any],
    *,
    repo: str | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
    escalation_days: int = UNREACHABLE_ESCALATION_DAYS,
) -> list[str]:
    """Create/update/close canary issues. Escalation actions start with `escalate`."""
    actions: list[str] = []
    now = now or datetime.now(UTC)
    generated_at = str(report.get("generated_at", ""))
    results = [result for result in report.get("results", []) if isinstance(result, dict) and result.get("table_ref")]
    # An unpublished table was not checked, so it is no evidence for opening, updating or closing
    # an issue, and its provider was only partly seen.
    unpublished = [result for result in results if _primary_label(result) == NOT_PUBLISHED_YET]
    results = [result for result in results if _primary_label(result) != NOT_PUBLISHED_YET]
    by_provider: dict[str, list[dict[str, Any]]] = {}
    by_source: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        by_provider.setdefault(provider_of(str(result["table_ref"])), []).append(result)
        by_source.setdefault(str(result["source_id"]), []).append(result)
    partial = set(report.get("partial_providers", []))
    partial |= {provider_of(str(result["table_ref"])) for result in unpublished}
    partial_sources = {str(result["source_id"]) for result in unpublished}
    open_unreachable = _list_issues(repo=repo, label=UNREACHABLE_LABEL)
    for provider, provider_results in by_provider.items():
        actions.extend(
            _sync_unreachable_provider(
                provider,
                provider_results,
                partial=provider in partial,
                open_issues=open_unreachable,
                generated_at=generated_at,
                repo=repo,
                dry_run=dry_run,
                now=now,
                escalation_days=escalation_days,
            )
        )
    open_broken = _list_issues(repo=repo, label=CONTRACT_LABEL)
    for source_id, source_results in by_source.items():
        actions.extend(
            _sync_broken_source(
                source_id,
                source_results,
                partial=source_id in partial_sources,
                open_issues=open_broken,
                generated_at=generated_at,
                repo=repo,
                dry_run=dry_run,
            )
        )
    return actions


def provider_of(table_ref: str) -> str:
    """`odd.<provider>.<release>.<table>` -> `<provider>`."""
    parts = table_ref.split(".")
    return parts[1] if len(parts) > 1 else table_ref


def _tracked_issues(open_issues: list[dict[str, Any]], titles: set[str]) -> list[dict[str, Any]]:
    """Issues with one of `titles`, or the older per-table `<title> / <table>` shape, oldest first."""
    return sorted(
        (issue for issue in open_issues if issue["title"].split(" / ")[0] in titles), key=lambda issue: issue["number"]
    )


def _consolidate(
    issue: dict[str, Any], duplicates: list[dict[str, Any]], *, scope: str, repo: str | None, dry_run: bool
) -> list[str]:
    actions: list[str] = []
    for duplicate in duplicates:
        actions.append(f"consolidate #{duplicate['number']} into #{issue['number']}: {duplicate['title']}")
        if not dry_run:
            comment = f"Tracked once per {scope}. Continuing in #{issue['number']}."
            _gh(["issue", "close", str(duplicate["number"]), "--comment", comment], repo=repo)
    return actions


def _sync_broken_source(
    source_id: str,
    results: list[dict[str, Any]],
    *,
    partial: bool,
    open_issues: list[dict[str, Any]],
    generated_at: str,
    repo: str | None,
    dry_run: bool,
) -> list[str]:
    """Keep one contract issue per source: its tables share one registry file, so one fix."""
    title = issue_title(source_id)
    tracked = _tracked_issues(open_issues, {title})
    breaking = [result for result in results if result.get("status") != "unreachable" and _result_breaking(result)]
    if not breaking:
        if partial:
            # A skipped table was not checked, so the source is not known to be green.
            return [f"keep #{issue['number']} (partial run): {issue['title']}" for issue in tracked]
        # An access failure is not evidence of a schema change. Reclassify it.
        unreachable = next((result for result in results if result.get("status") == "unreachable"), None)
        verb, comment = "close", "Source contract canary is green again."
        if unreachable:
            tracking = unreachable_issue_title(provider_of(str(unreachable["table_ref"])))
            verb = "reclassify"
            comment = f"Reclassified as an upstream access failure, not a contract change. Tracking in `{tracking}`."
        for issue in tracked:
            if not dry_run:
                _gh(["issue", "close", str(issue["number"]), "--comment", comment], repo=repo)
        return [f"{verb} #{issue['number']}: {issue['title']}" for issue in tracked]

    body = issue_body(source_id, breaking, report_generated_at=generated_at)
    if not tracked:
        if not dry_run:
            create = ["issue", "create", "--title", title, "--body-file", "-", "--label", CONTRACT_LABEL]
            for label in sorted({_primary_label(result) for result in breaking}):
                create += ["--label", label]
            _gh(create, repo=repo, input_text=body)
        return [f"create: {title}"]

    issue, *duplicates = tracked
    number = str(issue["number"])
    actions = _consolidate(issue, duplicates, scope="source", repo=repo, dry_run=dry_run)
    if not dry_run:
        _gh(["issue", "edit", number, "--title", title, "--body-file", "-"], repo=repo, input_text=body)
        comment = "Source contract is still failing; issue body updated with the latest canary output."
        _gh(["issue", "comment", number, "--body", comment], repo=repo)
    return [*actions, f"update #{number}: {title}"]


def _sync_unreachable_provider(
    provider: str,
    results: list[dict[str, Any]],
    *,
    partial: bool,
    open_issues: list[dict[str, Any]],
    generated_at: str,
    repo: str | None,
    dry_run: bool,
    now: datetime,
    escalation_days: int,
) -> list[str]:
    """Keep one unreachable issue per provider: an outage takes down the host, not one table."""
    title = unreachable_issue_title(provider)
    # Older issues were filed per source id; fold those into the provider issue.
    titles = {title, *(unreachable_issue_title(str(result["source_id"])) for result in results)}
    tracked = _tracked_issues(open_issues, titles)
    unreachable = [result for result in results if result.get("status") == "unreachable"]
    if partial and tracked:
        # This run did not see all of the provider's sources, so it cannot close or rewrite this.
        return [f"keep #{issue['number']} (partial run): {issue['title']}" for issue in tracked]
    actions: list[str] = []
    if not unreachable:
        for issue in tracked:
            actions.append(f"close #{issue['number']}: {issue['title']}")
            if not dry_run:
                _gh(["issue", "close", str(issue["number"]), "--comment", "Upstream is reachable again."], repo=repo)
        return actions

    body = unreachable_issue_body(provider, unreachable, report_generated_at=generated_at, escalation_days=escalation_days)
    if not tracked:
        actions.append(f"create unreachable: {title}")
        if not dry_run:
            create = ["issue", "create", "--title", title, "--body-file", "-"]
            create += ["--label", UNREACHABLE_LABEL, "--label", UNREACHABLE_HOLD_LABEL]
            _gh(create, repo=repo, input_text=body)
        return actions

    # The oldest issue survives, so its age still drives escalation.
    issue, *duplicates = tracked
    number = str(issue["number"])
    actions.extend(_consolidate(issue, duplicates, scope="provider", repo=repo, dry_run=dry_run))
    if not dry_run:
        _gh(["issue", "edit", number, "--title", title, "--body-file", "-"], repo=repo, input_text=body)

    age_days = _issue_age_days(issue, now)
    if CONTRACT_LABEL in issue["labels"]:
        actions.append(f"escalate (still unreachable) #{number}: {title}")
        comment = f"Still unreachable at `{generated_at}`."
    # Runs land at the same hour daily, so run N happens about N-1 days after the first.
    elif age_days is not None and age_days >= escalation_days - 1 - 0.25:
        actions.append(f"escalate #{number}: {title}")
        if not dry_run:
            _gh(["issue", "edit", number, "--add-label", CONTRACT_LABEL], repo=repo)
        comment = (
            f"Upstream has been unreachable for {escalation_days} daily runs. Escalated to `{CONTRACT_LABEL}`: "
            "check whether the URL moved, the source now blocks automated clients, or the facade needs a different endpoint. "
            f"Remove `{UNREACHABLE_HOLD_LABEL}` to let an agent work on it."
        )
    else:
        actions.append(f"update unreachable #{number}: {title}")
        comment = f"Still unreachable at `{generated_at}`: {len(unreachable)} table(s), listed in the issue body."
    if not dry_run:
        _gh(["issue", "comment", number, "--body", comment], repo=repo)
    return actions


def unreachable_issue_title(provider: str) -> str:
    return f"Source upstream unreachable: {provider}"


def unreachable_issue_body(
    provider: str, unreachable: list[dict[str, Any]], *, report_generated_at: str, escalation_days: int
) -> str:
    lines = [
        "Daily source contract canary could not reach this provider's upstream.",
        "",
        "This is not a schema change. The canary keeps checking daily, closes this issue when every table",
        f"answers again, and escalates it to `{CONTRACT_LABEL}` after {escalation_days} consecutive failing days.",
        "",
        f"- Provider: `{provider}`",
        f"- Last checked: `{report_generated_at}`",
        f"- Unreachable tables: {len(unreachable)}",
    ]
    for result in unreachable:
        lines.extend(["", f"`{result.get('table_ref')}` (source `{result.get('source_id')}`)", "```", str(result.get("error") or "no error text"), "```"])
    return _fit_issue_body("\n".join(lines))


def _issue_age_days(issue: dict[str, Any], now: datetime) -> float | None:
    created = issue.get("createdAt")
    if not isinstance(created, str) or not created:
        return None
    created_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
    return (now - created_at).total_seconds() / 86400


def issue_title(source_id: str) -> str:
    return f"Source contract broken: {source_id}"


def issue_body(source_id: str, results: list[dict[str, Any]], *, report_generated_at: str) -> str:
    lines = [
        "Daily source contract canary found a breaking source contract.",
        "",
        f"- Source: `{source_id}`",
        f"- Broken tables: {len(results)}",
        f"- Report generated: `{report_generated_at}`",
        "",
        "Next step:",
        "- If upstream changed intentionally, update the registry columns/schema and facade SQL.",
        "- If ODD broke, fix the facade/reader plumbing.",
    ]
    for result in results:
        lines.extend(["", *_broken_table_lines(result)])
    return _fit_issue_body("\n".join(lines))


def _fit_issue_body(body: str) -> str:
    """GitHub rejects issue bodies over 65,536 characters."""
    body = body.rstrip()
    return (body if len(body) <= 60_000 else body[:60_000] + "\n\n[truncated, see the canary report]") + "\n"


def _broken_table_lines(result: dict[str, Any]) -> list[str]:
    issues = result.get("issues", []) if isinstance(result.get("issues"), list) else []
    issue_lines = [f"- {issue.get('severity', 'unknown')}: {issue.get('message', '')}" for issue in issues if isinstance(issue, dict)]
    expected = result.get("expected_columns", []) if isinstance(result.get("expected_columns"), list) else []
    current = result.get("current_columns", []) if isinstance(result.get("current_columns"), list) else []
    current_lines = [
        f"- {column.get('name')}: {column.get('duckdb_type')}"
        for column in current
        if isinstance(column, dict)
    ]
    body = [
        f"## `{result.get('table_ref')}`",
        "",
        f"- Table: `{result.get('table_id')}`",
        f"- Validation: `{result.get('validation_id', '')}`",
        "",
        "Issues:",
        *(issue_lines or ["- schema inspection failed without structured issue output"]),
        "",
        "Expected columns from registry `columns_hint`:",
        *(f"- `{name}`" for name in expected),
        "",
        "Observed schema:",
        *(current_lines or ["- unavailable"]),
    ]
    if result.get("error"):
        body.extend(["", "Raw error:", "```", str(result["error"]), "```"])
    return body


def _selected_sources(sources: list[Source], source_ids: list[str]) -> list[Source]:
    if not source_ids:
        return sources
    wanted = set(source_ids)
    return [source for source in sources if source.id in wanted]


def shard_key(source: Source) -> str:
    """What a source is sharded by: its `odd.<provider>` namespace, falling back to the source id.

    Unreachable issues are tracked per provider, and a provider such as `hdx_hapi` spans ten source
    ids. Keeping every source of a provider in one shard means a shard run sees the whole provider,
    so it can open and close that provider's issue on its own.
    """
    for table in source.tables:
        ref = str(table.get("ref", ""))
        if ref:
            return provider_of(ref)
    return source.id


def shard_of(key: str, shard_count: int) -> int:
    """Stable bucket for a shard key: the same key always lands in the same shard.

    Hash-based rather than position-based so adding or removing a source never moves any other
    source to a different hour; a new source is covered within one day with no bookkeeping.
    """
    if shard_count < 1:
        raise ValueError("shard count must be at least 1")
    return int(hashlib.sha1(key.encode("utf-8")).hexdigest(), 16) % shard_count


def parse_shard(value: str) -> tuple[int, int]:
    """`<index>/<count>` -> (index, count), zero-based index."""
    match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", value)
    if not match:
        raise ValueError(f"shard must look like <index>/<count>, got {value!r}")
    index, count = int(match.group(1)), int(match.group(2))
    if count < 1 or index >= count:
        raise ValueError(f"shard index {index} is outside 0..{count - 1}")
    return index, count


def _shard_sources(sources: list[Source], shard: tuple[int, int] | None) -> list[Source]:
    if shard is None:
        return sources
    index, count = shard
    return [source for source in sources if shard_of(shard_key(source), count) == index]


def _import_duckdb() -> Any:
    duckdb = importlib.import_module("duckdb")
    if hasattr(duckdb, "connect"):
        return duckdb

    # Running repo scripts from the checkout can import the DuckDB git submodule
    # directory (`./duckdb`) instead of the installed Python wheel. Remove only
    # the checkout paths long enough to import the wheel, then restore sys.path.
    repo_root = Path(__file__).resolve().parents[1]
    original_sys_path = list(sys.path)
    sys.modules.pop("duckdb", None)
    try:
        filtered: list[str] = []
        for entry in original_sys_path:
            candidate = Path(entry or os.getcwd()).resolve()
            if candidate in {repo_root, repo_root / "duckdb"}:
                continue
            filtered.append(entry)
        sys.path = filtered
        duckdb = importlib.import_module("duckdb")
    finally:
        sys.path = original_sys_path
    if not hasattr(duckdb, "connect"):
        raise ImportError("installed DuckDB Python package was not found")
    return duckdb


def _auth_available(source: Source) -> bool:
    env_var = source.auth.get("env_var")
    if isinstance(env_var, str) and env_var:
        return bool(os.environ.get(env_var))
    return False


def _table_contract_validation(table: dict[str, Any]) -> dict[str, Any] | None:
    for validation in _mapping_list(table.get("validations")):
        if isinstance(validation.get("odd_sql"), str) and validation.get("odd_sql", "").strip():
            return validation
    return None


def _table_contract_sql(table: dict[str, Any]) -> str | None:
    validation = _table_contract_validation(table)
    if not validation:
        return None
    return str(validation.get("odd_sql", "")).strip() or None


def _required_filter_where(table: dict[str, Any]) -> str | None:
    """pushed_filter.narrow for api tables with a required filter; they refuse to run without one."""
    api = table.get("api")
    filters = api.get("filters") if isinstance(api, dict) else None
    if not isinstance(filters, dict) or not any(isinstance(spec, dict) and spec.get("required") for spec in filters.values()):
        return None
    pushed_filter = table.get("pushed_filter")
    narrow = pushed_filter.get("narrow") if isinstance(pushed_filter, dict) else None
    return str(narrow).strip() if narrow else None


def _table_contract_schema_sql(table_ref: str, *, where: str | None = None) -> str:
    if not table_ref.strip():
        raise ValueError("table ref is required for source contract inspection")
    where_clause = f" WHERE {where}" if where else ""
    return "\n".join(
        [
            "LOAD open_data_duck;",
            "ATTACH ':memory:' AS odd (TYPE open_data_duck);",
            f"SELECT * FROM {table_ref}{where_clause} LIMIT 0",
        ]
    )


def table_setup_sql(source: Source, table: dict[str, Any], *, install_repository: str | None) -> list[str]:
    """Statements to run before querying the table: the extension install plus its validation setup."""
    install = [f"FORCE INSTALL open_data_duck FROM '{install_repository}'"] if install_repository else []
    setup = _setup_statements_from_sql(_table_contract_sql(table) or "", table_ref=str(table.get("ref", "")))
    return [*install, *drop_auth_setting_statements(setup, source.auth.get("duckdb_setting"))]


def drop_auth_setting_statements(statements: list[str], auth_setting: Any) -> list[str]:
    """Drop `SET <auth.duckdb_setting> = ...` from validation setup; the environment supplies the key.

    Registry `odd_sql` carries a placeholder such as `SET odd_fred_api_key = '<your FRED API key>'`.
    The extension treats any non-template value as a real key, so running that statement would
    shadow `auth.env_var` with the placeholder and the request would fail with a bad key.
    """
    if not isinstance(auth_setting, str) or not auth_setting:
        return statements
    pattern = re.compile(rf"^set\s+{re.escape(auth_setting)}\s*=", re.IGNORECASE)
    return [statement for statement in statements if not pattern.match(statement.strip())]


def _setup_statements_from_sql(sql: str, *, table_ref: str | None = None) -> list[str]:
    statements = split_sql_statements(sql)
    if len(statements) <= 1:
        return []
    setup_statements = statements[:-1]
    if table_ref:
        duplicated_schema_setup = {
            _normalize_sql_statement(statement) for statement in split_sql_statements(_table_contract_schema_sql(table_ref))[:-1]
        }
        setup_statements = [
            statement for statement in setup_statements if _normalize_sql_statement(statement) not in duplicated_schema_setup
        ]
    return setup_statements


def _normalize_sql_statement(statement: str) -> str:
    return " ".join(statement.strip().rstrip(";").casefold().split())


def _status_for_issues(issues: list[ContractIssue]) -> str:
    if any(issue.severity == "breaking" for issue in issues):
        return "breaking"
    if issues:
        return "info"
    return "ok"


def _result_breaking(result: dict[str, Any]) -> bool:
    return result.get("status") == "breaking" or any(
        isinstance(issue, dict) and issue.get("severity") == "breaking"
        for issue in result.get("issues", [])
    )


def _primary_label(result: dict[str, Any]) -> str:
    issues = result.get("issues", []) if isinstance(result.get("issues"), list) else []
    for issue in issues:
        if isinstance(issue, dict) and issue.get("classification"):
            return str(issue["classification"])
    return "schema-changed"


def _list_issues(*, repo: str | None = None, label: str) -> list[dict[str, Any]]:
    args = ["issue", "list", "--state", "open", "--label", label, "--json", "number,title,labels,createdAt", "--limit", "500"]
    return [
        {
            "number": int(issue["number"]),
            "title": str(issue.get("title", "")),
            "labels": [item.get("name") for item in issue.get("labels", []) if isinstance(item, dict)],
            "createdAt": issue.get("createdAt"),
        }
        for issue in json.loads(_gh(args, repo=repo) or "[]")
        if isinstance(issue, dict)
    ]


def _gh(args: list[str], *, repo: str | None = None, input_text: str | None = None) -> str:
    command = ["gh", *args]
    if repo:
        command.extend(["--repo", repo])
    completed = subprocess.run(
        command,
        input=input_text,
        text=True,
        capture_output=True,
        check=True,
    )
    return completed.stdout


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
