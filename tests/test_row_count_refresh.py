from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from odd.registry import validate_registry
from odd.registry_model import Source, load_sources
from odd.registry_renderers import (
    format_row_estimate,
    render_site_source_page_html,
    render_site_sources_html,
    render_source_detail,
)
from odd.row_count_refresh import (
    apply_report,
    build_report,
    measure_table,
    set_table_row_estimate,
    table_row_basis,
)

SOURCE_YAML = """\
# Open Data Duck source definition.
id: local.rows
name: Local rows
status: candidate
source_type: other
categories:
- other
geography:
- level: global
authority: Local
license_url: https://example.com/license
attribution: Local.
tables:
- id: first
  ref: odd.local.latest.first
  description: First table.
  columns_hint:
    id: Row id.
  validations:
  - id: odd.local.latest.first
    direct_sql: |
      SELECT 1;
    odd_sql: |
      LOAD open_data_duck;
      ATTACH ':memory:' AS odd (TYPE open_data_duck);
      SELECT * FROM odd.local.latest.first;
- id: second
  ref: odd.local.latest.second
  description: Second table.
  warnings:
  - 'Smoke sample: the facade is a fixed sample of 7 rows.'
  validations:
  - id: odd.local.latest.second
    direct_sql: SELECT 1;
    odd_sql: SELECT * FROM odd.local.latest.second;
discovery:
  namespace: odd.local.latest
  discover_sql: SELECT 'first' AS name, 'read_parquet' AS reader, 'https://example.com/x.parquet' AS path
"""


def _source(tables: list[dict[str, Any]]) -> Source:
    return Source(
        id="local.rows",
        name="Local rows",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.com/license",
        attribution="Local.",
        tables=tables,
        requirements={},
        auth={},
        release={},
        discovery={"namespace": "odd.local.latest", "discover_sql": "SELECT 1"},
    )


def _registry_with_table_fields(tmp_path: Path, **fields: Any) -> tuple[Path, Path]:
    source = yaml.safe_load(SOURCE_YAML)
    source["tables"][0].update(fields)
    registry_path = tmp_path / "sources.yml"
    registry_path.write_text(yaml.safe_dump({"sources": [source]}), encoding="utf-8")
    schema_path = tmp_path / "source.schema.json"
    schema_path.write_text(Path("schema/source.schema.json").read_text(encoding="utf-8"), encoding="utf-8")
    return registry_path, schema_path


def test_registry_accepts_complete_row_estimate(tmp_path: Path) -> None:
    registry, schema = _registry_with_table_fields(
        tmp_path, rows_estimate=8137, rows_as_of="2026-12-13", rows_basis="full"
    )

    assert validate_registry(registry, schema) == []


@pytest.mark.parametrize(
    "fields",
    [
        {"rows_basis": "full"},
        {"rows_estimate": 10},
        {"rows_estimate": 10, "rows_basis": "full"},
        {"rows_as_of": "2026-12-13", "rows_basis": "sample"},
    ],
)
def test_registry_rejects_partial_row_estimate(tmp_path: Path, fields: dict[str, Any]) -> None:
    registry, schema = _registry_with_table_fields(tmp_path, **fields)

    messages = [error.format() for error in validate_registry(registry, schema)]

    assert any("must be set together with" in message for message in messages), messages


@pytest.mark.parametrize(
    "fields",
    [
        {"rows_estimate": -1, "rows_as_of": "2026-12-13", "rows_basis": "full"},
        {"rows_estimate": 1, "rows_as_of": "2026-12-13", "rows_basis": "guess"},
        {"rows_estimate": 1, "rows_as_of": "13/12/2026", "rows_basis": "full"},
        {"rows_estimate": "8k", "rows_as_of": "2026-12-13", "rows_basis": "full"},
    ],
)
def test_registry_rejects_invalid_row_estimate_values(tmp_path: Path, fields: dict[str, Any]) -> None:
    registry, schema = _registry_with_table_fields(tmp_path, **fields)

    assert validate_registry(registry, schema) != []


def test_registry_rejects_unquoted_yaml_date(tmp_path: Path) -> None:
    registry_path, schema_path = _registry_with_table_fields(tmp_path)
    registry_path.write_text(
        registry_path.read_text(encoding="utf-8").replace(
            "  ref: odd.local.latest.first\n",
            "  ref: odd.local.latest.first\n    rows_estimate: 5\n    rows_as_of: 2026-12-13\n    rows_basis: full\n",
            1,
        ),
        encoding="utf-8",
    )
    assert "rows_as_of: 2026-12-13" in registry_path.read_text(encoding="utf-8")

    messages = [error.format() for error in validate_registry(registry_path, schema_path)]

    assert any("rows_as_of" in message for message in messages), messages


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "~0 rows"),
        (999, "~999 rows"),
        (8137, "~8.1k rows"),
        (100_000, "~100k rows"),
        (999_950, "~1M rows"),
        (2_544_125_628, "~2.5B rows"),
    ],
)
def test_format_row_estimate_compacts_counts(value: int, expected: str) -> None:
    assert format_row_estimate({"rows_estimate": value}) == expected


def test_format_row_estimate_includes_date_and_basis_and_never_invents() -> None:
    table = {"rows_estimate": 8137, "rows_as_of": "2026-12-13", "rows_basis": "full"}

    assert format_row_estimate(table) == "~8.1k rows (2026-12-13, full)"
    assert format_row_estimate({}) is None
    assert format_row_estimate({"rows_estimate": None}) is None


def test_source_pages_and_detail_render_row_estimate() -> None:
    table = {
        "id": "feeds",
        "ref": "odd.local.latest.feeds",
        "description": "Feeds.",
        "rows_estimate": 8137,
        "rows_as_of": "2026-12-13",
        "rows_basis": "full",
    }
    source = _source([table, {"id": "unknown", "ref": "odd.local.latest.unknown", "description": "No count."}])

    expected = "~8.1k rows (2026-12-13, full)"
    assert expected in render_site_source_page_html(source)
    assert expected in render_site_sources_html([source])
    assert f"Rows: {expected}" in render_source_detail(source)
    assert render_source_detail(source).count("Rows:") == 1


def test_table_row_basis_rules() -> None:
    assert table_row_basis({"description": "Every row."}) == "full"
    assert table_row_basis({"description": "x", "warnings": ["The facade is a fixed sample of the API."]}) == "sample"
    assert table_row_basis({"description": "ABS Data API fixed CSV sample. One row is one quarter."}) == "sample"
    # A smoke-test note on a full table is not a bounded facade.
    assert table_row_basis({"description": "x", "warnings": ["Smoke sample (2026-12-13): 37,345 rows."]}) == "full"
    assert table_row_basis({"description": "x", "rows_basis": "sample"}) == "sample"
    # A reviewer's correction is sticky.
    assert table_row_basis({"description": "x", "warnings": ["fixed sample"], "rows_basis": "full"}) == "full"
    assert table_row_basis({"description": "x", "rows_basis": "upstream-reported"}) is None


def test_table_row_basis_treats_capped_discovery_as_sample() -> None:
    soda = _source([])
    soda = Source(**{**soda.__dict__, "discovery": {"namespace": "odd.local.latest", "discover_sql": "SELECT 'https://x/resource.csv?$limit=50000' AS path"}})

    assert table_row_basis({"description": "Every row."}, soda) == "sample"
    assert table_row_basis({"description": "Every row."}, _source([])) == "full"


def test_measure_table_reports_basis_count_and_setup(monkeypatch: Any) -> None:
    seen: dict[str, Any] = {}

    def counter(sql: str, *, setup_sql: list[str], timeout_seconds: int) -> int:
        seen.update(sql=sql, setup_sql=setup_sql, timeout_seconds=timeout_seconds)
        return 42

    table = yaml.safe_load(SOURCE_YAML)["tables"][0]
    result = measure_table(_source([table]), table, install_repository=None, timeout_seconds=7, counter=counter)

    assert result.status == "measured"
    assert result.rows_estimate == 42
    assert result.rows_basis == "full"
    assert "SELECT count(*) FROM odd.local.latest.first" in seen["sql"]
    # LOAD/ATTACH from odd_sql is not replayed on top of the count query's own ATTACH.
    assert seen["setup_sql"] == []
    assert seen["timeout_seconds"] == 7


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (TimeoutError("count(*) timed out after 7s"), "timeout"),
        (RuntimeError("HTTP Error: Unable to connect to URL 'x': 503 (Service Unavailable) returned HTTP 503 "), "unreachable"),
        (RuntimeError("Binder Error: column missing"), "failed"),
    ],
)
def test_measure_table_classifies_failures(error: Exception, status: str) -> None:
    def counter(sql: str, *, setup_sql: list[str], timeout_seconds: int) -> int:
        raise error

    table = yaml.safe_load(SOURCE_YAML)["tables"][0]
    result = measure_table(_source([table]), table, install_repository=None, counter=counter)

    assert result.status == status
    assert result.rows_estimate is None


def test_upstream_reported_table_is_never_measured() -> None:
    def counter(sql: str, *, setup_sql: list[str], timeout_seconds: int) -> int:
        raise AssertionError("must not count upstream-reported tables")

    table = dict(yaml.safe_load(SOURCE_YAML)["tables"][0], rows_basis="upstream-reported")
    assert measure_table(_source([table]), table, install_repository=None, counter=counter).status == "skipped"


def test_set_table_row_estimate_inserts_after_ref_and_keeps_rest_of_file() -> None:
    updated = set_table_row_estimate(SOURCE_YAML, "second", rows_estimate=7, rows_as_of="2026-12-14", rows_basis="sample")

    assert "  ref: odd.local.latest.second\n  rows_estimate: 7\n  rows_as_of: '2026-12-14'\n  rows_basis: sample\n" in updated
    assert updated.startswith("# Open Data Duck source definition.\n")
    removed = [line for line in SOURCE_YAML.splitlines() if line not in updated.splitlines()]
    assert removed == []
    assert len(updated.splitlines()) == len(SOURCE_YAML.splitlines()) + 3


def test_set_table_row_estimate_replaces_previous_values() -> None:
    once = set_table_row_estimate(SOURCE_YAML, "first", rows_estimate=1, rows_as_of="2026-12-01", rows_basis="full")
    twice = set_table_row_estimate(once, "first", rows_estimate=2, rows_as_of="2026-12-08", rows_basis="full")

    parsed = yaml.safe_load(twice)["tables"][0]
    assert (parsed["rows_estimate"], parsed["rows_as_of"], parsed["rows_basis"]) == (2, "2026-12-08", "full")
    assert twice.count("rows_estimate:") == 1


def test_set_table_row_estimate_rejects_unknown_table() -> None:
    with pytest.raises(ValueError, match="not found"):
        set_table_row_estimate(SOURCE_YAML, "missing", rows_estimate=1, rows_as_of="2026-12-01", rows_basis="full")


def test_set_table_row_estimate_handles_every_registry_table() -> None:
    sources_dir = Path("registry/sources")
    for source in load_sources(Path("registry/sources.yml")):
        text = (sources_dir / f"{source.id}.yml").read_text(encoding="utf-8")
        for table in source.tables:
            if table.get("ref"):
                set_table_row_estimate(text, str(table["id"]), rows_estimate=1, rows_as_of="2026-12-14", rows_basis="full")


def test_build_and_apply_report_writes_only_measured_tables(tmp_path: Path) -> None:
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    (sources_dir / "local.rows.yml").write_text(SOURCE_YAML, encoding="utf-8")
    registry = tmp_path / "sources.yml"
    registry.write_text("sources_dir: sources\n", encoding="utf-8")

    def counter(sql: str, *, setup_sql: list[str], timeout_seconds: int) -> int:
        if "second" in sql:
            raise TimeoutError("count(*) timed out after 1s")
        return 1234

    report = build_report(registry, install_repository=None, counter=counter, jobs=2)
    assert report["summary"]["measured"] == 1
    assert report["summary"]["timeout"] == 1

    changed = apply_report(report, sources_dir, as_of=date(2026, 12, 14))

    assert changed == [sources_dir / "local.rows.yml"]
    tables = yaml.safe_load(changed[0].read_text(encoding="utf-8"))["tables"]
    assert (tables[0]["rows_estimate"], tables[0]["rows_as_of"], tables[0]["rows_basis"]) == (1234, "2026-12-14", "full")
    assert "rows_estimate" not in tables[1]


def test_count_rows_with_timeout_counts_and_times_out() -> None:
    from odd.row_count_refresh import count_rows_with_timeout

    assert count_rows_with_timeout("SELECT count(*) FROM range(12345)", setup_sql=[], timeout_seconds=60) == 12345
    with pytest.raises(TimeoutError, match="timed out after 1s"):
        count_rows_with_timeout(
            "SELECT count(*) FROM range(10000000000) a, range(10000000000) b", setup_sql=[], timeout_seconds=1
        )


def test_row_count_workflow_is_weekly_dispatchable_and_opens_one_pr() -> None:
    workflow = yaml.safe_load(Path(".github/workflows/row-count-refresh.yml").read_text(encoding="utf-8"))
    triggers = workflow[True]  # PyYAML reads the `on:` key as boolean True

    assert "workflow_dispatch" in triggers
    assert triggers["schedule"][0]["cron"].split()[-1] == "1"
    steps = workflow["jobs"]["refresh"]["steps"]
    commands = "\n".join(str(step.get("run", "")) for step in steps)
    assert "scripts/row_count_refresh.py" in commands
    assert "--apply" in commands
    assert "--table-timeout-seconds" in commands
    pr_step = next(step for step in steps if str(step.get("uses", "")).startswith("peter-evans/create-pull-request"))
    assert pr_step["with"]["branch"] == "automation/row-count-refresh"
    assert pr_step["with"]["add-paths"] == "registry/sources/*.yml"
