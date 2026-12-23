from __future__ import annotations

from typing import Any

from odd.registry_model import Source
import odd.source_contract_canary as canary
from odd.source_contract_canary import (
    build_report,
    check_table,
    compare_table_columns,
    issue_body,
    issue_title,
)
from odd.schema_manifest import SchemaColumn


def test_compare_table_columns_flags_missing_expected_column() -> None:
    issues = compare_table_columns(
        ["id", "name"],
        [SchemaColumn("id", "INTEGER", nullable=True)],
    )

    assert [issue.classification for issue in issues] == ["missing-column"]
    assert all(issue.severity == "breaking" for issue in issues)


def test_check_table_uses_table_ref_as_daily_contract(monkeypatch: Any) -> None:
    def fake_inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        assert setup_sql == []
        assert "FROM odd.local.latest.rows" in sql
        assert "row_count" not in sql
        return [SchemaColumn("id", "INTEGER", nullable=True), SchemaColumn("name", "VARCHAR", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", fake_inspect)
    source = Source(
        id="local.contract",
        name="Local contract",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.com/license",
        attribution="Local fixture.",
        requirements={},
        auth={},
        release={},
        discovery={"namespace": "odd.local.latest", "discover_sql": "SELECT 1"},
        tables=[],
    )
    table = {
        "id": "rows",
        "ref": "odd.local.latest.rows",
        "description": "Rows.",
        "columns_hint": {"id": "Identifier.", "name": "Name."},
        "validations": [
            {
                "id": "odd.local.latest.rows",
                "odd_sql": "SELECT count(*) AS row_count FROM odd.local.latest.rows;",
            }
        ],
    }

    result = check_table(source, table, install_repository=None)

    assert result.status == "ok"
    assert [column.name for column in result.current_columns] == ["id", "name"]


def test_check_table_drops_setup_already_added_by_contract_schema(monkeypatch: Any) -> None:
    def fake_inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        assert "FROM odd.local.latest.rows" in sql
        assert setup_sql == ["SET VARIABLE local_release = '2026'"]
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", fake_inspect)
    source = Source(
        id="local.contract",
        name="Local contract",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.com/license",
        attribution="Local fixture.",
        requirements={},
        auth={},
        release={},
        discovery={"namespace": "odd.local.latest", "discover_sql": "SELECT 1"},
        tables=[],
    )
    table = {
        "id": "rows",
        "ref": "odd.local.latest.rows",
        "description": "Rows.",
        "columns_hint": {"id": "Identifier."},
        "validations": [
            {
                "id": "odd.local.latest.rows",
                "odd_sql": """
                    LOAD open_data_duck;
                    ATTACH ':memory:' AS odd (TYPE open_data_duck);
                    SET VARIABLE local_release = '2026';
                    SELECT count(*) AS row_count FROM odd.local.latest.rows;
                """,
            }
        ],
    }

    result = check_table(source, table, install_repository=None)

    assert result.status == "ok"


def test_check_table_retries_transient_schema_inspection_failure(monkeypatch: Any) -> None:
    source = Source(
        id="local.contract",
        name="Local contract",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.com/license",
        attribution="Local fixture.",
        requirements={},
        auth={},
        release={},
        discovery={"namespace": "odd.local.latest", "discover_sql": "SELECT 1"},
        tables=[],
    )
    table = {
        "id": "rows",
        "ref": "odd.local.latest.rows",
        "description": "Rows.",
        "columns_hint": {"id": "Identifier."},
        "validations": [
            {
                "id": "odd.local.latest.rows",
                "odd_sql": "SELECT 1::INTEGER AS id;",
            }
        ],
    }
    calls = 0

    def flaky_inspection(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary GDAL network open failure")
        assert "FROM odd.local.latest.rows" in sql
        assert "SELECT 1::INTEGER AS id" not in sql
        assert setup_sql == []
        assert timeout_seconds == 120
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", flaky_inspection)

    result = check_table(source, table, install_repository=None)

    assert calls == 2
    assert result.status == "ok"
    assert [column.name for column in result.current_columns] == ["id"]


def test_is_transient_upstream_error_recognizes_gateway_and_network_failures() -> None:
    cdx_504 = (
        "HTTP Error: Request returned HTTP 504 for HTTP HEAD to "
        "'https://index.commoncrawl.org/CC-MAIN-2025-47-index?url=example.com&output=json'"
    )
    assert canary.is_transient_upstream_error(RuntimeError(cdx_504))
    assert canary.is_transient_upstream_error("IO Error: Request returned HTTP 503 for HTTP GET to 'https://x'")
    assert canary.is_transient_upstream_error(TimeoutError("schema inspection timed out after 120s"))
    assert canary.is_transient_upstream_error("IO Error: Could not resolve hostname error for HTTP HEAD to 'https://x'")
    assert canary.is_transient_upstream_error(
        "IO Error: Failure when receiving data from the peer error for HTTP HEAD to 'https://transtats.bts.gov/x.zip'"
    )

    assert not canary.is_transient_upstream_error("HTTP Error: Request returned HTTP 404 for HTTP HEAD to 'https://x'")
    assert not canary.is_transient_upstream_error("Binder Error: Referenced column \"offset\" not found")
    assert not canary.is_transient_upstream_error('Parser Error: syntax error at or near ","')


def test_inspect_table_schema_with_retries_backs_off_on_transient_upstream_errors(monkeypatch: Any) -> None:
    calls = 0
    sleeps: list[float] = []

    def flaky_inspection(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        nonlocal calls
        calls += 1
        if calls < 4:
            raise RuntimeError(f"HTTP Error: Request returned HTTP 504 for HTTP HEAD to 'https://index.commoncrawl.org/x' (attempt {calls})")
        return [SchemaColumn("urlkey", "VARCHAR", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", flaky_inspection)

    columns = canary.inspect_table_schema_with_retries(
        "SELECT * FROM odd.commoncrawl.latest.cdx_index_records",
        attempts=2,
        transient_attempts=4,
        backoff_seconds=(1.0, 2.0, 3.0),
        sleep=sleeps.append,
    )

    assert calls == 4
    assert sleeps == [1.0, 2.0, 3.0]
    assert [column.name for column in columns] == ["urlkey"]


def test_inspect_table_schema_with_retries_does_not_back_off_on_contract_errors(monkeypatch: Any) -> None:
    calls = 0
    sleeps: list[float] = []

    def broken_inspection(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        nonlocal calls
        calls += 1
        raise RuntimeError('Binder Error: Referenced column "offset" not found')

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", broken_inspection)

    try:
        canary.inspect_table_schema_with_retries(
            "SELECT * FROM odd.local.latest.rows",
            attempts=2,
            transient_attempts=4,
            backoff_seconds=(1.0, 2.0, 3.0),
            sleep=sleeps.append,
        )
    except RuntimeError as exc:
        assert "offset" in str(exc)
    else:  # pragma: no cover - the inspection must fail
        raise AssertionError("expected the contract error to propagate")

    assert calls == 2
    assert sleeps == []


def test_inspect_table_schema_with_retries_gives_up_after_transient_attempts(monkeypatch: Any) -> None:
    calls = 0
    sleeps: list[float] = []

    def always_504(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        nonlocal calls
        calls += 1
        raise RuntimeError("HTTP Error: Request returned HTTP 504 for HTTP HEAD to 'https://index.commoncrawl.org/x'")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", always_504)

    try:
        canary.inspect_table_schema_with_retries(
            "SELECT * FROM odd.commoncrawl.latest.cdx_index_records",
            attempts=2,
            transient_attempts=3,
            backoff_seconds=(1.0,),
            sleep=sleeps.append,
        )
    except RuntimeError as exc:
        assert "HTTP 504" in str(exc)
    else:  # pragma: no cover - the inspection must fail
        raise AssertionError("expected the transient error to propagate after the last attempt")

    assert calls == 3
    assert sleeps == [1.0, 1.0]


def test_check_table_reports_extra_columns_as_info(monkeypatch: Any) -> None:
    def fake_inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        assert "FROM rows" in sql
        assert setup_sql == ["CREATE TEMP VIEW rows AS SELECT 1::INTEGER AS id, 'a'::VARCHAR AS name"]
        return [SchemaColumn("id", "INTEGER", nullable=True), SchemaColumn("name", "VARCHAR", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", fake_inspect)
    source = Source(
        id="local.contract",
        name="Local contract",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.com/license",
        attribution="Local fixture.",
        requirements={},
        auth={},
        release={},
        discovery={"namespace": "odd.local.latest", "discover_sql": "SELECT 1"},
        tables=[],
    )
    table = {
        "id": "rows",
        "ref": "rows",
        "description": "Rows.",
        "columns_hint": {"id": "Identifier."},
        "validations": [
            {
                "id": "odd.local.latest.rows",
                "odd_sql": """
                    CREATE TEMP VIEW rows AS SELECT 1::INTEGER AS id, 'a'::VARCHAR AS name;
                    SELECT count(*) AS row_count FROM rows;
                """,
            }
        ],
    }

    result = check_table(source, table, install_repository=None)

    assert result.status == "info"
    assert [(issue.severity, issue.classification) for issue in result.issues] == [("info", "added-column")]


def test_build_report_skips_metadata_only_sources(tmp_path: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(
        canary,
        "inspect_table_schema_with_timeout",
        lambda sql, *, setup_sql=None, timeout_seconds=120: [SchemaColumn("id", "INTEGER", nullable=True)],
    )
    registry = tmp_path / "sources.yml"
    registry.write_text(
        """
sources:
  - id: local.metadata
    name: Local metadata
    status: metadata-only
    source_type: other
    authority: Local
    license_url: https://example.com/license
    attribution: Local fixture.
    tables:
      - id: rows
        description: Rows.
        columns_hint:
          id: Identifier.
  - id: local.contract
    name: Local contract
    status: candidate
    source_type: other
    authority: Local
    license_url: https://example.com/license
    attribution: Local fixture.
    discovery:
      namespace: odd.local.latest
      discover_sql: SELECT 1
    tables:
      - id: rows
        ref: rows
        description: Rows.
        columns_hint:
          id: Identifier.
        validations:
          - id: odd.local.latest.rows
            odd_sql: |
              CREATE TEMP VIEW rows AS SELECT 1::INTEGER AS id;
              SELECT count(*) AS row_count FROM rows;
""".strip(),
        encoding="utf-8",
    )

    report = build_report(registry, install_repository=None)

    assert report["summary"] == {"breaking": 0, "checked": 1, "info": 0, "ok": 1, "skipped": 0, "unreachable": 0}
    assert report["results"][0]["source_id"] == "local.contract"


def test_check_table_attaches_odd_catalog_for_installed_extension(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    captured: dict[str, object] = {}

    def fake_inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        captured["sql"] = sql
        captured["setup_sql"] = setup_sql
        captured["timeout_seconds"] = timeout_seconds
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", fake_inspect)
    source = Source(
        id="local.contract",
        name="Local contract",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.com/license",
        attribution="Local fixture.",
        requirements={},
        auth={},
        release={},
        discovery={"namespace": "odd.local.latest", "discover_sql": "SELECT 1"},
        tables=[],
    )
    table = {
        "id": "rows",
        "ref": "odd.local.latest.rows",
        "description": "Rows.",
        "columns_hint": {"id": "Identifier."},
        "validations": [
            {
                "id": "odd.local.latest.rows",
                "odd_sql": "SELECT id FROM odd.local.latest.rows;",
            }
        ],
    }

    result = check_table(source, table, install_repository="https://example.com/extensions", table_timeout_seconds=30)

    assert result.status == "ok"
    assert captured == {
        "sql": "\n".join(
            [
                "LOAD open_data_duck;",
                "ATTACH ':memory:' AS odd (TYPE open_data_duck);",
                "SELECT * FROM odd.local.latest.rows LIMIT 0",
            ]
        ),
        "setup_sql": ["FORCE INSTALL open_data_duck FROM 'https://example.com/extensions'"],
        "timeout_seconds": 30,
    }


def test_inspect_table_schema_with_timeout_returns_wide_schema() -> None:
    # Deeply nested facades (SEC companyfacts) serialize to a result far larger than
    # the queue pipe buffer; the parent must drain the queue while the worker runs.
    column_count = 3000
    sql = "SELECT " + ", ".join(f"1 AS col_{index}" for index in range(column_count))

    columns = canary.inspect_table_schema_with_timeout(sql, setup_sql=[], timeout_seconds=30)

    assert len(columns) == column_count
    assert columns[0].name == "col_0"
    assert columns[-1].name == f"col_{column_count - 1}"


def test_inspect_table_schema_with_timeout_reports_worker_errors() -> None:
    try:
        canary.inspect_table_schema_with_timeout("SELECT * FROM missing_table_for_canary", setup_sql=[], timeout_seconds=30)
    except RuntimeError as exc:
        assert "missing_table_for_canary" in str(exc)
    else:  # pragma: no cover - the assertion above is the test
        raise AssertionError("expected a RuntimeError from the inspection worker")


def test_issue_title_and_body_are_source_table_scoped() -> None:
    result = {
        "source_id": "local.contract",
        "table_id": "rows",
        "table_ref": "odd.local.latest.rows",
        "validation_id": "odd.local.latest.rows",
        "expected_columns": ["id"],
        "current_columns": [],
        "issues": [{"severity": "breaking", "classification": "inspection-failed", "message": "schema inspection failed"}],
        "error": "missing_table",
    }

    assert issue_title(result) == "Source contract broken: local.contract / rows"
    body = issue_body(result, report_generated_at="2026-01-01T00:00:00Z")
    assert "`odd.local.latest.rows`" in body
    assert "missing_table" in body


def test_configure_gdal_ca_bundle_points_curl_at_first_existing_bundle(tmp_path: Any) -> None:
    bundle = tmp_path / "ca-certificates.crt"
    bundle.write_text("dummy", encoding="utf-8")
    environ: dict[str, str] = {}

    applied = canary.configure_gdal_ca_bundle(
        environ,
        candidates=(str(tmp_path / "missing.pem"), str(bundle)),
    )

    assert applied == str(bundle)
    assert environ == {"CURL_CA_BUNDLE": str(bundle), "SSL_CERT_FILE": str(bundle)}


def test_configure_gdal_ca_bundle_respects_existing_setting(tmp_path: Any) -> None:
    bundle = tmp_path / "ca-certificates.crt"
    bundle.write_text("dummy", encoding="utf-8")
    environ = {"SSL_CERT_FILE": "/custom/cert.pem"}

    assert canary.configure_gdal_ca_bundle(environ, candidates=(str(bundle),)) is None
    assert environ == {"SSL_CERT_FILE": "/custom/cert.pem"}


def test_configure_gdal_ca_bundle_without_bundle_is_noop(tmp_path: Any) -> None:
    environ: dict[str, str] = {}

    assert canary.configure_gdal_ca_bundle(environ, candidates=(str(tmp_path / "missing.pem"),)) is None
    assert environ == {}


def _unreachable_source() -> Source:
    return Source(
        id="local.contract",
        name="Local contract",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.com/license",
        attribution="Local fixture.",
        requirements={},
        auth={},
        release={},
        discovery={"namespace": "odd.local.latest", "discover_sql": "SELECT 1"},
        tables=[],
    )


_UNREACHABLE_TABLE = {
    "id": "rows",
    "ref": "odd.local.latest.rows",
    "description": "Rows.",
    "columns_hint": {"id": "Identifier."},
    "validations": [{"id": "odd.local.latest.rows", "odd_sql": "SELECT 1::INTEGER AS id;"}],
}


def test_is_upstream_access_error_covers_refusals_but_not_missing_files() -> None:
    assert canary.is_upstream_access_error(
        "HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 403 Forbidden)"
    )
    assert canary.is_upstream_access_error("HTTP Error: Request returned HTTP 502 for HTTP HEAD to 'https://x'")
    assert canary.is_upstream_access_error("schema inspection timed out after 120s")
    assert not canary.is_upstream_access_error("HTTP Error: HTTP GET error on 'https://x/a.zip' (HTTP 404 Not Found)")
    assert not canary.is_upstream_access_error('Binder Error: Referenced column "UNITID" not found')


_ETAG_FLIP_ERROR = (
    "Invalid Input Error: open_data_duck: could not resolve the latest release for 'overture.maps.release' "
    "(HTTP Error: ETag on reading file \"https://stac.overturemaps.org/catalog.json\" was initially "
    'W/"0b1ea473e09b2e727fdd036f718f2a40" and now it returned "0b1ea473e09b2e727fdd036f718f2a40", '
    "this likely means the remote file has changed."
)


def test_etag_change_mid_read_is_transient() -> None:
    assert canary.is_transient_upstream_error(_ETAG_FLIP_ERROR)
    assert canary.is_upstream_access_error(_ETAG_FLIP_ERROR)


def test_etag_change_mid_read_is_retried_then_succeeds(monkeypatch: Any) -> None:
    calls = {"count": 0}
    sleeps: list[float] = []

    def flaky(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls["count"] += 1
        if calls["count"] < 3:
            raise RuntimeError(_ETAG_FLIP_ERROR)
        return [SchemaColumn("id", "VARCHAR", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", flaky)

    columns = canary.inspect_table_schema_with_retries("SELECT 1", attempts=1, sleep=sleeps.append)

    assert [column.name for column in columns] == ["id"]
    assert calls["count"] == 3
    assert len(sleeps) == 2


def test_check_table_reports_access_refusal_as_unreachable_not_breaking(monkeypatch: Any) -> None:
    def refused(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 403 Forbidden)")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", refused)

    result = check_table(_unreachable_source(), _UNREACHABLE_TABLE, install_repository=None)

    assert result.status == "unreachable"
    assert not result.breaking
    assert [issue.classification for issue in result.issues] == ["upstream-unreachable"]


def test_check_table_keeps_missing_file_breaking(monkeypatch: Any) -> None:
    def missing(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 404 Not Found)")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", missing)

    result = check_table(_unreachable_source(), _UNREACHABLE_TABLE, install_repository=None)

    assert result.status == "breaking"
    assert result.breaking


def _unreachable_result() -> dict[str, Any]:
    return {
        "source_id": "local.contract",
        "table_id": "rows",
        "table_ref": "odd.local.latest.rows",
        "status": "unreachable",
        "issues": [{"severity": "warning", "classification": "upstream-unreachable", "message": "upstream unreachable"}],
        "error": "HTTP 403 Forbidden",
    }


def _fake_gh(open_issues: dict[str, list[dict[str, Any]]], calls: list[list[str]]) -> Any:
    import json as _json

    def fake(args: list[str], *, repo: str | None = None, input_text: str | None = None) -> str:
        calls.append(args)
        if args[:2] == ["issue", "list"]:
            label = args[args.index("--label") + 1]
            return _json.dumps(open_issues.get(label, []))
        return ""

    return fake


def test_sync_opens_held_unreachable_issue_instead_of_contract_issue(monkeypatch: Any) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(canary, "_gh", _fake_gh({}, calls))

    actions = canary.sync_github_issues({"generated_at": "2026-12-14T10:17:00Z", "results": [_unreachable_result()]})

    assert actions == ["create unreachable: Source upstream unreachable: local.contract / rows"]
    create = next(call for call in calls if call[:2] == ["issue", "create"])
    assert "upstream-unreachable" in create and "blocked" in create
    assert "source-contract-broken" not in create


def test_sync_reclassifies_existing_contract_issue_for_access_failure(monkeypatch: Any) -> None:
    calls: list[list[str]] = []
    contract = {"number": 660, "title": "Source contract broken: local.contract / rows", "labels": [], "createdAt": "2026-12-13T10:40:00Z"}
    monkeypatch.setattr(canary, "_gh", _fake_gh({"source-contract-broken": [contract]}, calls))

    actions = canary.sync_github_issues({"generated_at": "2026-12-14T10:17:00Z", "results": [_unreachable_result()]})

    assert actions[0] == "reclassify #660: Source contract broken: local.contract / rows"
    assert actions[1].startswith("create unreachable:")


def test_sync_escalates_after_three_daily_runs(monkeypatch: Any) -> None:
    from datetime import UTC, datetime

    calls: list[list[str]] = []
    held = {
        "number": 701,
        "title": "Source upstream unreachable: local.contract / rows",
        "labels": [{"name": "upstream-unreachable"}, {"name": "blocked"}],
        "createdAt": "2026-12-14T10:40:00Z",
    }
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": [held]}, calls))
    report = {"generated_at": "x", "results": [_unreachable_result()]}

    day2 = canary.sync_github_issues(report, now=datetime(2026, 12, 15, 10, 38, tzinfo=UTC))
    day3 = canary.sync_github_issues(report, now=datetime(2026, 12, 16, 10, 35, tzinfo=UTC))

    assert day2 == ["update unreachable #701: Source upstream unreachable: local.contract / rows"]
    assert day3 == ["escalate #701: Source upstream unreachable: local.contract / rows"]
    edit = next(call for call in calls if call[:2] == ["issue", "edit"])
    assert edit[edit.index("--add-label") + 1] == "source-contract-broken"
    assert edit[edit.index("--remove-label") + 1] == "blocked"


def test_sync_closes_unreachable_issue_when_upstream_recovers(monkeypatch: Any) -> None:
    calls: list[list[str]] = []
    held = {"number": 701, "title": "Source upstream unreachable: local.contract / rows", "labels": [], "createdAt": "2026-12-14T10:40:00Z"}
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": [held]}, calls))
    ok = {"source_id": "local.contract", "table_id": "rows", "table_ref": "odd.local.latest.rows", "status": "ok", "issues": []}

    actions = canary.sync_github_issues({"generated_at": "x", "results": [ok]})

    assert actions == ["close #701: Source upstream unreachable: local.contract / rows"]


def test_build_report_checks_tables_in_parallel_and_keeps_registry_order(tmp_path: Any, monkeypatch: Any) -> None:
    import threading
    import time

    active = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def slow_inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        with lock:
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
        time.sleep(0.2)
        with lock:
            active["now"] -= 1
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", slow_inspect)
    registry = tmp_path / "sources.yml"
    sources = "\n".join(
        f"""
  - id: local.s{index}
    name: Local {index}
    status: candidate
    source_type: other
    authority: Local
    license_url: https://example.com/license
    attribution: Local fixture.
    discovery:
      namespace: odd.local{index}.latest
      discover_sql: SELECT 1
    tables:
      - id: rows
        ref: rows{index}
        description: Rows.
        columns_hint:
          id: Identifier.
        validations:
          - id: odd.local{index}.latest.rows
            odd_sql: SELECT count(*) FROM rows{index};"""
        for index in range(4)
    )
    registry.write_text("sources:" + sources + "\n", encoding="utf-8")

    started = time.monotonic()
    report = build_report(registry, install_repository=None, jobs=4)
    elapsed = time.monotonic() - started

    assert active["peak"] >= 2, "tables were not inspected concurrently"
    assert elapsed < 0.6
    assert report["summary"]["checked"] == 4
    assert [result["source_id"] for result in report["results"]] == [f"local.s{i}" for i in range(4)]


def test_proxy_setup_statements_apply_duckdb_httpfs_proxy_settings() -> None:
    statements = canary.proxy_setup_statements("http://user:p'ss@proxy.example.com:8080")

    assert statements == [
        "SET http_proxy = 'proxy.example.com:8080'",
        "SET http_proxy_username = 'user'",
        "SET http_proxy_password = 'p''ss'",
    ]
    assert canary.proxy_setup_statements("http://proxy.example.com:3128") == ["SET http_proxy = 'proxy.example.com:3128'"]


def test_check_table_retries_http_403_through_proxy_and_marks_result(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        if not any(statement.startswith("SET http_proxy ") for statement in setup_sql or []):
            raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 403 Forbidden)")
        return [SchemaColumn(name="id", duckdb_type="INTEGER", nullable=False)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(
        _unreachable_source(), _UNREACHABLE_TABLE, install_repository=None, proxy_urls=["http://u:p@proxy.example.com:8080"]
    )

    assert result.status == "ok"
    assert result.via_proxy is True
    assert result.to_dict()["via_proxy"] is True
    assert calls[-1] == [
        "SET http_proxy = 'proxy.example.com:8080'",
        "SET http_proxy_username = 'u'",
        "SET http_proxy_password = 'p'",
    ]
    assert not any(statement.startswith("SET http_proxy") for statement in calls[0])


def test_check_table_falls_back_to_unreachable_when_proxy_also_fails(monkeypatch: Any) -> None:
    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        if any(statement.startswith("SET http_proxy ") for statement in setup_sql or []):
            raise RuntimeError("Could not establish connection to proxy")
        raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 403 Forbidden)")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(_unreachable_source(), _UNREACHABLE_TABLE, install_repository=None, proxy_urls=["http://proxy.example.com:8080"])

    assert result.status == "unreachable"
    assert result.via_proxy is False
    assert "via_proxy" not in result.to_dict()
    assert "HTTP 403 Forbidden" in result.to_dict()["error"]
    assert "proxy proxy.example.com: Could not establish connection to proxy" in result.to_dict()["error"]


def test_check_table_tries_each_proxy_in_turn(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        if "SET http_proxy = 'second.example.com:2'" in (setup_sql or []):
            return [SchemaColumn(name="id", duckdb_type="INTEGER", nullable=False)]
        raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 403 Forbidden)")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(
        _unreachable_source(),
        _UNREACHABLE_TABLE,
        install_repository=None,
        proxy_urls=["http://first.example.com:1", "http://second.example.com:2"],
    )

    assert result.status == "ok"
    assert result.via_proxy is True
    assert [call[0] for call in calls[2:]] == ["SET http_proxy = 'first.example.com:1'", "SET http_proxy = 'second.example.com:2'"]


def test_parse_proxy_urls_splits_on_commas_and_whitespace() -> None:
    assert canary.parse_proxy_urls("http://a:1, http://b:2\nhttp://c:3") == ["http://a:1", "http://b:2", "http://c:3"]
    assert canary.parse_proxy_urls("") == []
    assert canary.parse_proxy_urls(None) == []


def test_check_table_does_not_use_proxy_for_non_403_failures(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 404 Not Found)")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(_unreachable_source(), _UNREACHABLE_TABLE, install_repository=None, proxy_urls=["http://proxy.example.com:8080"])

    assert result.status == "breaking"
    assert "via_proxy" not in result.to_dict()
    assert not any(statement.startswith("SET http_proxy") for call in calls for statement in call)


def test_check_table_without_proxy_does_not_retry_403(monkeypatch: Any) -> None:
    calls: list[list[str]] = []

    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(list(setup_sql or []))
        raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 403 Forbidden)")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)

    result = check_table(_unreachable_source(), _UNREACHABLE_TABLE, install_repository=None)

    assert result.status == "unreachable"
    assert len(calls) == 2  # schema_inspection_attempts, no proxy attempt
    assert "via_proxy" not in result.to_dict()
