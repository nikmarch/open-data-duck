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


def test_check_table_reports_extra_columns_as_info(monkeypatch: Any) -> None:
    def fake_inspect(sql: str, *, setup_sql: list[str] | None = None, timeout_seconds: int = 120) -> list[SchemaColumn]:
        assert "FROM odd.local.latest.rows" in sql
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
        "columns_hint": {"id": "Identifier."},
        "validations": [
            {
                "id": "odd.local.latest.rows",
                "odd_sql": "SELECT 1::INTEGER AS id, 'a'::VARCHAR AS name;",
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
        ref: odd.local.latest.rows
        description: Rows.
        columns_hint:
          id: Identifier.
        validations:
          - id: odd.local.latest.rows
            odd_sql: SELECT 1::INTEGER AS id;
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
        "sql": "SELECT * FROM odd.local.latest.rows LIMIT 0;",
        "setup_sql": [
            "FORCE INSTALL open_data_duck FROM 'https://example.com/extensions'",
            "LOAD open_data_duck",
            "ATTACH ':memory:' AS odd (TYPE open_data_duck)",
        ],
        "timeout_seconds": 30,
    }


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
