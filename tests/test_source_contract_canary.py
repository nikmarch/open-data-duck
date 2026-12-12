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

    assert report["summary"] == {"breaking": 0, "checked": 1, "info": 0, "ok": 1, "skipped": 0}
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
