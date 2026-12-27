from __future__ import annotations

from pathlib import Path
from typing import Any

import dataclasses
import pytest

from odd.registry_model import Source, load_sources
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


@pytest.mark.parametrize(
    ("filters", "expected_where"),
    [
        ({"date": {"type": "timestamp", "required": True}, "name": {"type": "text"}}, " WHERE date >= DATE '2024-01-01'"),
        # Optional-only api tables read without a filter; the probe stays a plain LIMIT 0.
        ({"name": {"type": "text"}}, ""),
    ],
)
def test_check_table_probes_required_filter_api_tables_with_pushed_filter_narrow(  # type: ignore[no-untyped-def]
    monkeypatch, filters: dict, expected_where: str
) -> None:
    captured: dict[str, object] = {}

    def fake_inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        captured["sql"] = sql
        captured["setup_sql"] = setup_sql
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", fake_inspect)
    source = Source(
        id="local.api",
        name="Local api",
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
        "api": {"dialect": "socrata", "path": "https://example.com/x.csv?$where={where}", "filters": filters},
        "pushed_filter": {"wide": "date >= DATE '2023-01-01'", "narrow": "date >= DATE '2024-01-01'"},
        "validations": [{"id": "odd.local.latest.rows", "odd_sql": "SELECT id FROM odd.local.latest.rows;"}],
    }

    result = check_table(source, table, install_repository=None, table_timeout_seconds=30)

    assert result.status == "ok"
    assert str(captured["sql"]).splitlines()[-1] == f"SELECT * FROM odd.local.latest.rows{expected_where} LIMIT 0"
    assert captured["setup_sql"] == []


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


def test_issue_title_is_per_source_and_body_lists_tables() -> None:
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

    assert issue_title("local.contract") == "Source contract broken: local.contract"
    body = issue_body("local.contract", [result], report_generated_at="2026-01-01T00:00:00Z")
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


# DuckDB 2.0 httpfs wording: the ranged read sends If-Match with the ETag seen on open and the
# server answers 412 Precondition Failed (results.aec.gov.au behind CloudFront, issue #1328).
_ETAG_REJECTED_ERROR = (
    'HTTP Error: ETag on reading file "https://results.aec.gov.au/31496/Website/Downloads/'
    'HouseStateFirstPrefsByPollingPlaceDownload-31496-VIC.csv" changed after it was opened: '
    'the server rejected "05f776a689dd1:0"\n\nLINE 1: SELECT name, duckdb_type, nullable FROM open_data_schema(?)'
)


def test_etag_rejected_by_server_mid_read_is_transient() -> None:
    assert canary.is_transient_upstream_error(_ETAG_REJECTED_ERROR)
    assert canary.is_upstream_access_error(_ETAG_REJECTED_ERROR)
    assert not canary.is_access_refused_error(_ETAG_REJECTED_ERROR)


def test_check_table_reports_etag_rejection_as_unreachable_not_breaking(monkeypatch: Any) -> None:
    calls = {"count": 0}

    def rejected(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls["count"] += 1
        raise RuntimeError(_ETAG_REJECTED_ERROR)

    original_retries = canary.inspect_table_schema_with_retries

    def retries_without_pause(sql: str, **kwargs: Any) -> list[SchemaColumn]:
        return original_retries(sql, sleep=lambda seconds: None, **kwargs)

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", rejected)
    monkeypatch.setattr(canary, "inspect_table_schema_with_retries", retries_without_pause)

    result = check_table(_unreachable_source(), _UNREACHABLE_TABLE, install_repository=None)

    assert calls["count"] == canary.TRANSIENT_UPSTREAM_ATTEMPTS
    assert result.status == "unreachable"
    assert not result.breaking
    assert [issue.classification for issue in result.issues] == ["upstream-unreachable"]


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

    assert actions == ["create unreachable: Source upstream unreachable: local"]
    create = next(call for call in calls if call[:2] == ["issue", "create"])
    assert "upstream-unreachable" in create and "blocked" in create
    assert "source-contract-broken" not in create


def test_sync_reclassifies_existing_contract_issue_for_access_failure(monkeypatch: Any) -> None:
    calls: list[list[str]] = []
    contract = {"number": 660, "title": "Source contract broken: local.contract / rows", "labels": [], "createdAt": "2026-12-13T10:40:00Z"}
    monkeypatch.setattr(canary, "_gh", _fake_gh({"source-contract-broken": [contract]}, calls))

    actions = canary.sync_github_issues({"generated_at": "2026-12-14T10:17:00Z", "results": [_unreachable_result()]})

    assert actions == [
        "create unreachable: Source upstream unreachable: local",
        "reclassify #660: Source contract broken: local.contract / rows",
    ]


def test_sync_escalates_after_three_daily_runs(monkeypatch: Any) -> None:
    from datetime import UTC, datetime

    calls: list[list[str]] = []
    held = {
        "number": 701,
        "title": "Source upstream unreachable: local",
        "labels": [{"name": "upstream-unreachable"}, {"name": "blocked"}],
        "createdAt": "2026-12-14T10:40:00Z",
    }
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": [held]}, calls))
    report = {"generated_at": "x", "results": [_unreachable_result()]}

    day2 = canary.sync_github_issues(report, now=datetime(2026, 12, 15, 10, 38, tzinfo=UTC))
    day3 = canary.sync_github_issues(report, now=datetime(2026, 12, 16, 10, 35, tzinfo=UTC))

    assert day2 == ["update unreachable #701: Source upstream unreachable: local"]
    assert day3 == ["escalate #701: Source upstream unreachable: local"]
    edit = next(call for call in calls if call[:2] == ["issue", "edit"] and "--add-label" in call)
    assert edit[edit.index("--add-label") + 1] == "source-contract-broken"
    # An agent cannot fix a server that is down, so the hold stays until a person removes it.
    assert not any("--remove-label" in call for call in calls)


def test_sync_closes_unreachable_issue_when_upstream_recovers(monkeypatch: Any) -> None:
    calls: list[list[str]] = []
    held = {"number": 701, "title": "Source upstream unreachable: local", "labels": [], "createdAt": "2026-12-14T10:40:00Z"}
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": [held]}, calls))
    ok = {"source_id": "local.contract", "table_id": "rows", "table_ref": "odd.local.latest.rows", "status": "ok", "issues": []}

    actions = canary.sync_github_issues({"generated_at": "x", "results": [ok]})

    assert actions == ["close #701: Source upstream unreachable: local"]


def _held(number: int, title: str) -> dict[str, Any]:
    return {"number": number, "title": title, "labels": [{"name": "blocked"}], "createdAt": "2026-12-14T10:40:00Z"}


def test_sync_opens_one_unreachable_issue_per_source(monkeypatch: Any) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(canary, "_gh", _fake_gh({}, calls))
    other = {**_unreachable_result(), "table_id": "more", "table_ref": "odd.local.latest.more"}

    actions = canary.sync_github_issues({"generated_at": "x", "results": [_unreachable_result(), other]})

    assert actions == ["create unreachable: Source upstream unreachable: local"]
    body = canary.unreachable_issue_body(
        "local", [_unreachable_result(), other], report_generated_at="x", escalation_days=3
    )
    assert "odd.local.latest.rows" in body and "odd.local.latest.more" in body


def test_sync_folds_per_table_issues_into_the_oldest(monkeypatch: Any) -> None:
    from datetime import UTC, datetime

    calls: list[list[str]] = []
    title = "Source upstream unreachable: local"
    # `local.contract2` shares the prefix but is another source and must stay untouched.
    held = [_held(703, f"{title} / more"), _held(701, f"{title} / rows"), _held(702, f"{title}2 / rows")]
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": held}, calls))

    actions = canary.sync_github_issues(
        {"generated_at": "x", "results": [_unreachable_result()]}, now=datetime(2026, 12, 15, 10, 38, tzinfo=UTC)
    )

    assert actions == [f"consolidate #703 into #701: {title} / more", f"update unreachable #701: {title}"]
    assert [call[2] for call in calls if call[:2] == ["issue", "close"]] == ["703"]
    edit = next(call for call in calls if call[:2] == ["issue", "edit"])
    assert edit[2] == "701" and edit[edit.index("--title") + 1] == title


def test_sync_keeps_unreachable_issue_until_every_table_recovers(monkeypatch: Any) -> None:
    from datetime import UTC, datetime

    calls: list[list[str]] = []
    held = _held(701, "Source upstream unreachable: local")
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": [held]}, calls))
    ok = {**_unreachable_result(), "table_id": "more", "table_ref": "odd.local.latest.more", "status": "ok", "issues": []}

    actions = canary.sync_github_issues(
        {"generated_at": "x", "results": [ok, _unreachable_result()]}, now=datetime(2026, 12, 15, 10, 38, tzinfo=UTC)
    )

    assert actions == ["update unreachable #701: Source upstream unreachable: local"]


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


def test_build_report_reports_progress_per_table_as_it_completes(tmp_path: Any, monkeypatch: Any) -> None:
    def inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        if "rows1" in sql:
            raise RuntimeError("HTTP Error: HTTP GET error on 'https://example.com/a.zip' (HTTP 403 Forbidden)")
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", inspect)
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
        for index in range(3)
    )
    registry.write_text("sources:" + sources + "\n", encoding="utf-8")
    lines: list[str] = []

    report = build_report(registry, install_repository=None, jobs=2, progress=lines.append)

    assert lines[0] == "Checking 3 tables from 3 sources with 2 jobs"
    assert len(lines) == 4
    done = sorted(lines[1:])
    assert all(line.startswith("[") and "/3] local.s" in line for line in done)
    unreachable = next(line for line in done if "local.s1/rows" in line)
    assert " unreachable " in unreachable and "HTTP 403 Forbidden" in unreachable
    assert all(" ok " in line for line in done if "local.s1/rows" not in line)
    assert [result["source_id"] for result in report["results"]] == ["local.s0", "local.s1", "local.s2"]


def test_inspect_table_schema_with_retries_does_not_retry_an_inspection_timeout(monkeypatch: Any) -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    def timed_out(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(1)
        raise TimeoutError("schema inspection timed out after 120s")

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", timed_out)

    with pytest.raises(TimeoutError, match="timed out after 120s"):
        canary.inspect_table_schema_with_retries("SELECT 1", timeout_seconds=120, sleep=sleeps.append)

    assert len(calls) == 1
    assert sleeps == []


def test_inspect_table_schema_with_retries_stops_transient_retries_once_the_budget_is_spent(monkeypatch: Any) -> None:
    calls: list[int] = []
    sleeps: list[float] = []
    now = {"t": 1000.0}

    def slow_503(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(1)
        now["t"] += 80.0  # DuckDB's own retries make each 503 attempt take over a minute
        raise RuntimeError("HTTP Error: Request returned HTTP 503 for HTTP HEAD to 'https://example.com/a.csv'")

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now["t"] += seconds

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", slow_503)

    with pytest.raises(RuntimeError, match="HTTP 503"):
        canary.inspect_table_schema_with_retries("SELECT 1", timeout_seconds=120, sleep=sleep, clock=lambda: now["t"])

    assert len(calls) == 2  # 80s, sleep 5s, 80s = 165s; a third attempt would start past the 120s budget
    assert sleeps == [5.0]


def test_inspect_table_schema_with_retries_keeps_all_transient_attempts_when_they_are_fast(monkeypatch: Any) -> None:
    calls: list[int] = []
    now = {"t": 0.0}

    def fast_503(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        calls.append(1)
        now["t"] += 2.0
        raise RuntimeError("HTTP Error: Request returned HTTP 503 for HTTP HEAD to 'https://example.com/a.csv'")

    def sleep(seconds: float) -> None:
        now["t"] += seconds

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", fast_503)

    with pytest.raises(RuntimeError, match="HTTP 503"):
        canary.inspect_table_schema_with_retries("SELECT 1", timeout_seconds=120, sleep=sleep, clock=lambda: now["t"])

    assert len(calls) == canary.TRANSIENT_UPSTREAM_ATTEMPTS


def test_check_table_drops_the_placeholder_api_key_setting(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}

    def fake_inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        captured["setup_sql"] = setup_sql
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", fake_inspect)
    source = Source(
        id="fred.series-observations",
        name="FRED",
        status="verified",
        source_type="api",
        authority="St. Louis Fed",
        license_url="https://example.com/license",
        attribution="FRED.",
        requirements={},
        auth={"type": "api_key", "required": True, "duckdb_setting": "odd_fred_api_key", "env_var": "FRED_API_KEY"},
        release={},
        discovery={"namespace": "odd.fred.latest", "discover_sql": "SELECT 1"},
        tables=[],
    )
    table = {
        "id": "series",
        "ref": "odd.fred.latest.series",
        "description": "Series.",
        "columns_hint": {"id": "Identifier."},
        "validations": [
            {
                "id": "odd.fred.latest.series",
                "odd_sql": """
                    SET odd_fred_api_key = '<your FRED API key>';
                    SET VARIABLE fred_series = 'UNRATE';
                    SELECT series_id FROM odd.fred.latest.series LIMIT 5;
                """,
            }
        ],
    }

    result = check_table(source, table, install_repository=None)

    assert result.status == "ok"
    assert captured["setup_sql"] == ["SET VARIABLE fred_series = 'UNRATE'"]


def test_drop_auth_setting_statements_only_drops_that_setting() -> None:
    statements = ["SET odd_fred_api_key = 'abc'", "set ODD_FRED_API_KEY='x'", "SET VARIABLE a = 1", "SET odd_bls_api_key = 'k'"]

    assert canary.drop_auth_setting_statements(statements, "odd_fred_api_key") == ["SET VARIABLE a = 1", "SET odd_bls_api_key = 'k'"]
    assert canary.drop_auth_setting_statements(statements, None) == statements


def _result(source_id: str, table: str, status: str, provider: str = "local") -> dict[str, Any]:
    issues = []
    if status == "breaking":
        issues = [{"severity": "breaking", "classification": "schema-changed", "message": f"{table} lost a column"}]
    ref = f"odd.{provider}.latest.{table}"
    return {"source_id": source_id, "table_id": table, "table_ref": ref, "status": status, "issues": issues}


def test_sync_groups_unreachable_sources_by_provider(monkeypatch: Any) -> None:
    from datetime import UTC, datetime

    calls: list[list[str]] = []
    title = "Source upstream unreachable: "
    held = [_held(12, f"{title}abs.data-api.erp"), _held(11, f"{title}abs.data-api.cpi"), _held(13, f"{title}dst.trade")]
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": held}, calls))
    results = [
        _result("abs.data-api.cpi", "cpi", "unreachable", "abs"),
        _result("abs.data-api.erp", "erp", "unreachable", "abs"),
    ]

    actions = canary.sync_github_issues(
        {"generated_at": "x", "results": results}, now=datetime(2026, 12, 15, 10, 38, tzinfo=UTC)
    )

    assert actions == [f"consolidate #12 into #11: {title}abs.data-api.erp", f"update unreachable #11: {title}abs"]
    assert [call[2] for call in calls if call[:2] == ["issue", "close"]] == ["12"]


def test_partial_run_never_closes_or_rewrites_a_provider_issue(monkeypatch: Any) -> None:
    calls: list[list[str]] = []
    held = _held(11, "Source upstream unreachable: abs")
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": [held]}, calls))

    for status in ("ok", "unreachable"):
        report = {
            "generated_at": "x",
            "partial_providers": ["abs"],
            "results": [_result("abs.data-api.cpi", "cpi", status, "abs")],
        }
        assert canary.sync_github_issues(report) == ["keep #11 (partial run): Source upstream unreachable: abs"]
    assert all(call[:2] == ["issue", "list"] for call in calls)


def test_sync_files_one_contract_issue_per_source(monkeypatch: Any) -> None:
    results = [_result("a.one", "x", "breaking"), _result("a.one", "y", "breaking"), _result("a.one", "z", "ok")]
    report = {"generated_at": "x", "results": results}
    title = "Source contract broken: a.one"
    calls: list[list[str]] = []
    monkeypatch.setattr(canary, "_gh", _fake_gh({}, calls))
    assert canary.sync_github_issues(report) == [f"create: {title}"]
    body = canary.issue_body("a.one", results[:2], report_generated_at="x")
    assert "x lost a column" in body and "y lost a column" in body

    old = [_held(22, f"{title} / y"), _held(21, f"{title} / x"), _held(23, "Source contract broken: a.one2 / x")]
    monkeypatch.setattr(canary, "_gh", _fake_gh({"source-contract-broken": old}, calls))
    assert canary.sync_github_issues(report) == [f"consolidate #22 into #21: {title} / y", f"update #21: {title}"]


def test_contract_issue_stays_open_until_every_table_is_fixed(monkeypatch: Any) -> None:
    title = "Source contract broken: a.one"
    monkeypatch.setattr(canary, "_gh", _fake_gh({"source-contract-broken": [_held(21, title)]}, []))
    ok, broken = _result("a.one", "x", "ok"), _result("a.one", "y", "breaking")
    assert canary.sync_github_issues({"results": [ok, broken]}) == [f"update #21: {title}"]
    assert canary.sync_github_issues({"results": [ok]}) == [f"close #21: {title}"]


def test_build_report_marks_providers_with_unselected_sources(tmp_path: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(
        canary, "inspect_table_schema_with_timeout", lambda sql, **kwargs: [SchemaColumn("id", "INTEGER", nullable=True)]
    )
    refs = {"abs.cpi": "odd.abs.latest.cpi", "abs.erp": "odd.abs.latest.erp", "solo.x": "odd.solo.latest.x"}
    monkeypatch.setattr(
        canary,
        "load_sources",
        lambda path: [
            dataclasses.replace(
                _unreachable_source(),
                id=source_id,
                tables=[{**_UNREACHABLE_TABLE, "ref": ref, "validations": [{"id": ref, "odd_sql": f"SELECT 1 FROM {ref};"}]}],
            )
            for source_id, ref in refs.items()
        ],
    )

    def partial(ids: list[str]) -> list[str]:
        return canary.build_report(tmp_path, source_ids=ids, install_repository=None)["partial_providers"]

    assert partial([]) == []
    assert partial(["abs.cpi", "solo.x"]) == ["abs"]


@pytest.fixture
def upstream() -> Any:
    """A host that redirects /moved.csv to its home page, and serves HTML at /page.csv directly."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            redirect = {"/moved.csv": "/", "/renamed.csv": "/data.csv"}.get(self.path)
            self.send_response(302 if redirect else 200)
            if redirect:
                self.send_header("Location", redirect)
            self.send_header("Content-Type", "text/csv" if self.path == "/data.csv" else "text/html; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_redirected_web_page_only_matches_a_redirect_to_html(upstream: str) -> None:
    def sniff_error(path: str) -> str:
        return f'Error when sniffing file "{upstream}{path}".'

    assert canary.redirected_web_page(sniff_error("/moved.csv")) == f"{upstream}/"
    assert canary.redirected_web_page(sniff_error("/renamed.csv")) is None
    assert canary.redirected_web_page(sniff_error("/page.csv")) is None
    assert canary.redirected_web_page(f"HTTP 404 Not Found for '{upstream}/moved.csv'") is None
    assert canary.redirected_web_page("Binder Error: column not found") is None


def test_check_table_reports_redirect_to_web_page_as_unreachable(monkeypatch: Any, upstream: str) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f'Error when sniffing file "{upstream}/moved.csv".')

    monkeypatch.setattr(canary, "inspect_table_schema_with_retries", fail)
    source = next(source for source in canary.load_sources(canary.Path("registry/sources.yml")) if source.id == "aec.federal-elections")

    result = canary.check_table(source, source.tables[0], install_repository=None)

    assert result.status == "unreachable"
    assert not result.breaking
    assert "redirected the data file to a web page" in str(result.error)


# --- hourly shards -------------------------------------------------------------------------


def test_parse_shard_accepts_index_slash_count_and_rejects_out_of_range() -> None:
    assert canary.parse_shard("0/24") == (0, 24)
    assert canary.parse_shard(" 23 / 24 ") == (23, 24)
    for bad in ("24/24", "1/0", "a/b", "3", "-1/24"):
        with pytest.raises(ValueError):
            canary.parse_shard(bad)


def test_shard_of_is_stable_and_covers_every_bucket_once() -> None:
    assert canary.shard_of("cepii_baci", 24) == canary.shard_of("cepii_baci", 24)
    assert 0 <= canary.shard_of("anything", 24) < 24
    with pytest.raises(ValueError):
        canary.shard_of("x", 0)


def test_shard_key_groups_sources_by_provider_namespace() -> None:
    def source(source_id: str, ref: str | None) -> Source:
        return Source(
            id=source_id,
            name=source_id,
            status="candidate",
            source_type="other",
            authority="Local",
            license_url="https://example.com/license",
            attribution="Local fixture.",
            requirements={},
            auth={},
            release={},
            discovery={},
            tables=[{"id": "t", "ref": ref}] if ref else [{"id": "t"}],
        )

    a = source("hdx_hapi.population", "odd.hdx_hapi.latest.population")
    b = source("hdx_hapi.refugees", "odd.hdx_hapi.latest.refugees")
    assert canary.shard_key(a) == canary.shard_key(b) == "hdx_hapi"
    assert canary.shard_key(source("lonely.source", None)) == "lonely.source"


def test_registry_shards_partition_checked_sources_and_keep_providers_whole() -> None:
    sources = [source for source in load_sources(Path("registry/sources.yml")) if canary.should_check_source(source)]
    seen: dict[str, int] = {}
    provider_shards: dict[str, set[int]] = {}
    for index in range(24):
        for source in canary._shard_sources(sources, (index, 24)):
            assert source.id not in seen, f"{source.id} appears in shards {seen[source.id]} and {index}"
            seen[source.id] = index
            provider_shards.setdefault(canary.shard_key(source), set()).add(index)
    assert set(seen) == {source.id for source in sources}
    assert all(len(shards) == 1 for shards in provider_shards.values())
    # No shard should carry a wildly disproportionate share of the registry.
    sizes = [sum(1 for shard in seen.values() if shard == index) for index in range(24)]
    assert max(sizes) <= 3 * max(1, len(sources) // 24)


def test_build_report_shard_limits_sources_and_records_shard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = tmp_path / "sources.yml"
    registry.write_text(_SHARD_REGISTRY, encoding="utf-8")
    monkeypatch.setattr(
        canary,
        "inspect_table_schema_with_timeout",
        lambda sql, *, setup_sql=None, timeout_seconds=120: [SchemaColumn("id", "INTEGER", nullable=True)],
    )
    sources = load_sources(registry)
    shards = {source.id: canary.shard_of(canary.shard_key(source), 2) for source in sources}
    assert set(shards.values()) == {0, 1}, "fixture ids must land in different shards"

    for index in (0, 1):
        report = canary.build_report(registry, install_repository=None, shard=(index, 2))
        assert report["shard"] == {"index": index, "count": 2}
        assert {result["source_id"] for result in report["results"]} == {sid for sid, s in shards.items() if s == index}
        # The other shard's provider is marked partial so its issues are left alone.
        assert report["partial_providers"] == []

    full = canary.build_report(registry, install_repository=None)
    assert "shard" not in full
    assert len(full["results"]) == len(sources)


_SHARD_REGISTRY = """
sources:
  - id: alpha.one
    name: Alpha
    status: candidate
    source_type: other
    authority: Local
    license_url: https://example.com/license
    attribution: Local fixture.
    discovery:
      namespace: odd.alpha.latest
      discover_sql: SELECT 1
    tables:
      - id: rows
        ref: odd.alpha.latest.rows
        description: Rows.
        columns_hint:
          id: Identifier.
        validations:
          - id: odd.alpha.latest.rows
            odd_sql: SELECT 1::INTEGER AS id;
  - id: bravo.two
    name: Bravo
    status: candidate
    source_type: other
    authority: Local
    license_url: https://example.com/license
    attribution: Local fixture.
    discovery:
      namespace: odd.bravo.latest
      discover_sql: SELECT 1
    tables:
      - id: rows
        ref: odd.bravo.latest.rows
        description: Rows.
        columns_hint:
          id: Identifier.
        validations:
          - id: odd.bravo.latest.rows
            odd_sql: SELECT 1::INTEGER AS id;
  - id: charlie.three
    name: Charlie
    status: candidate
    source_type: other
    authority: Local
    license_url: https://example.com/license
    attribution: Local fixture.
    discovery:
      namespace: odd.charlie.latest
      discover_sql: SELECT 1
    tables:
      - id: rows
        ref: odd.charlie.latest.rows
        description: Rows.
        columns_hint:
          id: Identifier.
        validations:
          - id: odd.charlie.latest.rows
            odd_sql: SELECT 1::INTEGER AS id;
"""


def test_canary_workflow_runs_hourly_shards_and_still_allows_single_source_dispatch() -> None:
    workflow = Path(".github/workflows/source-contract-canary.yml").read_text(encoding="utf-8")
    assert 'cron: "17 * * * *"' in workflow, "the canary must run every hour, one shard per hour"
    assert 'cron: "17 10 * * *"' not in workflow
    assert "--shard \"$(date -u +%-H)/24\"" in workflow
    assert '[ "${GITHUB_EVENT_NAME}" = "schedule" ]' in workflow
    assert 'args+=(--source "${SOURCE_ID}")' in workflow
    assert 'args+=(--shard "${SHARD}")' in workflow
    assert "SHARD: ${{ inputs.shard }}" in workflow


_ALL_BUT_ALPHA = {"odd.bravo.latest.rows", "odd.charlie.latest.rows"}


def _build_with_published(
    monkeypatch: Any,
    tmp_path: Path,
    published: Any,
    landed_hours_ago: float | None,
    registry_text: str = _SHARD_REGISTRY,
) -> tuple[Any, list[str]]:
    """Run build_report over `registry_text`; returns the report and the probed SQL."""
    from datetime import UTC, datetime, timedelta

    def fake_published(install_repository: str, *, timeout_seconds: int = 120) -> set[str]:
        if isinstance(published, Exception):
            raise published
        return published

    def fake_inspect(sql: str, *, setup_sql: Any = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        probed.append(sql)
        if "odd.alpha.latest" in sql:
            raise RuntimeError('Binder Error: schema "alpha.latest" does not exist')
        return [SchemaColumn("id", "INTEGER", nullable=True)]

    probed: list[str] = []
    landed = None if landed_hours_ago is None else datetime.now(UTC) - timedelta(hours=landed_hours_ago)
    monkeypatch.setattr(canary, "published_table_refs", fake_published)
    monkeypatch.setattr(
        canary, "tables_landed_at", lambda source_id, table_refs, *, repo=None: dict.fromkeys(table_refs, landed) if landed else {}
    )
    monkeypatch.setattr(canary, "inspect_table_schema_with_timeout", fake_inspect)
    registry = tmp_path / "sources.yml"
    registry.write_text(registry_text, encoding="utf-8")
    return canary.build_report(registry, install_repository="https://example.com/ext"), probed


def _alpha(report: Any) -> tuple[str, str]:
    result = next(result for result in report["results"] if result["source_id"] == "alpha.one")
    return result["status"], result["issues"][0]["classification"]


def test_recently_merged_source_missing_from_extension_is_skipped(monkeypatch: Any, tmp_path: Path) -> None:
    report, probed = _build_with_published(monkeypatch, tmp_path, _ALL_BUT_ALPHA, 1)

    assert _alpha(report) == ("skipped", "not-published-yet")
    assert report["summary"]["skipped"] == 1 and report["summary"]["breaking"] == 0
    assert not any("odd.alpha.latest" in sql for sql in probed)
    assert any("odd.bravo.latest" in sql for sql in probed)


@pytest.mark.parametrize("landed_hours_ago", [25, None])
def test_source_missing_past_grace_or_of_unknown_age_is_breaking(
    monkeypatch: Any, tmp_path: Path, landed_hours_ago: float | None
) -> None:
    report, _ = _build_with_published(monkeypatch, tmp_path, _ALL_BUT_ALPHA, landed_hours_ago)

    # The classification becomes a GitHub label, so it must be one the workflow creates.
    assert _alpha(report) == ("breaking", "inspection-failed")
    assert report["summary"]["breaking"] == 1


@pytest.mark.parametrize("published", [{"odd.alpha.latest.rows", *_ALL_BUT_ALPHA}, RuntimeError("Pages is down")])
def test_published_source_or_unreadable_list_keeps_missing_schema_breaking(
    monkeypatch: Any, tmp_path: Path, published: Any
) -> None:
    report, probed = _build_with_published(monkeypatch, tmp_path, published, 1)

    assert _alpha(report) == ("breaking", "inspection-failed")
    assert any("odd.alpha.latest" in sql for sql in probed)


def test_sync_leaves_issues_alone_for_unpublished_tables(monkeypatch: Any) -> None:
    calls: list[list[str]] = []
    held = _held(11, "Source upstream unreachable: abs")
    broken = _held(21, "Source contract broken: abs.new")
    monkeypatch.setattr(canary, "_gh", _fake_gh({"upstream-unreachable": [held], "source-contract-broken": [broken]}, calls))
    skipped = {
        **_result("abs.new", "x", "skipped", "abs"),
        "issues": [{"severity": "info", "classification": "not-published-yet", "message": "not yet"}],
    }

    assert canary.sync_github_issues({"results": [skipped]}) == []
    # A sibling source that answers must not close the provider issue on a partial view either.
    sibling = _result("abs.cpi", "cpi", "ok", "abs")
    assert canary.sync_github_issues({"results": [skipped, sibling]}) == [
        "keep #11 (partial run): Source upstream unreachable: abs"
    ]
    assert all(call[:2] == ["issue", "list"] for call in calls)


@pytest.mark.parametrize(
    ("landed_hours_ago", "expected"),
    [(1, ("skipped", "not-published-yet")), (25, ("breaking", "inspection-failed")), (None, ("breaking", "inspection-failed"))],
)
def test_new_table_of_a_published_source_is_judged_by_its_own_age(
    monkeypatch: Any, tmp_path: Path, landed_hours_ago: float | None, expected: tuple[str, str]
) -> None:
    # bravo.two is already published and gains a second table.
    rows = _SHARD_REGISTRY.split("    tables:\n")[2].split("  - id: charlie.three")[0]
    extra = rows.replace("id: rows", "id: extra").replace("latest.rows", "latest.extra")
    registry = _SHARD_REGISTRY.replace(rows, rows + extra)
    published = {"odd.alpha.latest.rows", *_ALL_BUT_ALPHA}
    report, probed = _build_with_published(monkeypatch, tmp_path, published, landed_hours_ago, registry)

    results = {result["table_ref"]: result for result in report["results"]}
    new = results["odd.bravo.latest.extra"]
    assert (new["status"], new["issues"][0]["classification"]) == expected
    assert not any("odd.bravo.latest.extra" in sql for sql in probed)
    # Its published sibling is still checked.
    assert results["odd.bravo.latest.rows"]["status"] == "ok"
    assert any("odd.bravo.latest.rows" in sql for sql in probed)


@pytest.mark.parametrize("sibling_status", ["ok", "unreachable"])
def test_sync_keeps_a_source_issue_open_while_one_of_its_tables_is_unpublished(
    monkeypatch: Any, sibling_status: str
) -> None:
    calls: list[list[str]] = []
    broken = _held(21, "Source contract broken: abs.cpi")
    monkeypatch.setattr(canary, "_gh", _fake_gh({"source-contract-broken": [broken]}, calls))
    skipped = {
        **_result("abs.cpi", "new", "skipped", "abs"),
        "issues": [{"severity": "info", "classification": "not-published-yet", "message": "not yet"}],
    }
    report = {"results": [skipped, _result("abs.cpi", "cpi", sibling_status, "abs")]}

    assert "keep #21 (partial run): Source contract broken: abs.cpi" in canary.sync_github_issues(report)
    assert not any(call[:2] == ["issue", "close"] for call in calls)


def _fake_history(history: list[tuple[str, list[str] | None]]) -> Any:
    """`_gh` over a file history of (date, table refs), newest first; None makes that read fail."""
    import json
    import subprocess

    def gh(args: list[str]) -> str:
        if "/commits?" in args[-1]:
            return json.dumps([{"sha": str(n), "commit": {"committer": {"date": date}}} for n, (date, _) in enumerate(history)])
        refs = history[int(args[-1].rsplit("=", 1)[1])][1]
        if refs is None:
            raise subprocess.CalledProcessError(1, args)
        return json.dumps({"tables": [{"ref": ref} for ref in refs]})

    return gh


def test_tables_landed_at_dates_each_table_not_the_file(monkeypatch: Any) -> None:
    from datetime import UTC, datetime

    history: list[tuple[str, list[str] | None]] = [
        ("2026-12-26T16:00:00Z", ["old", "new"]),
        ("2026-12-25T16:00:00Z", ["old", "new"]),
        ("2026-12-20T08:00:00Z", ["old"]),
    ]
    monkeypatch.setattr(canary, "_gh", _fake_history(history))
    assert canary.tables_landed_at("a.one", {"old", "new", "absent"}) == {
        "new": datetime(2026, 12, 25, 16, tzinfo=UTC),
        "old": datetime(2026, 12, 20, 8, tzinfo=UTC),
    }

    # An unreadable older commit leaves the age unknown instead of too recent.
    monkeypatch.setattr(canary, "_gh", _fake_history([history[0], ("2026-12-25T16:00:00Z", None)]))
    assert canary.tables_landed_at("a.one", {"new"}) == {}

    monkeypatch.setattr(canary, "_gh", _fake_history([]))
    assert canary.tables_landed_at("a.one", {"new"}) == {}
