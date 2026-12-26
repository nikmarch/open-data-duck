from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

import odd.source_pr_gate as gate
from odd.registry_model import Source
from odd.source_pr_gate import (
    ValidationOutcome,
    changed_source_ids,
    compare_validation_pair,
    descriptive_only_change,
    format_report,
    normalize_odd_sql,
    run_gate,
)

REGISTRY = Path("registry/sources.yml")
WORKFLOW = Path(".github/workflows/extension-sqllogictest.yml")
DISTRIBUTION_WORKFLOW = Path(".github/workflows/MainDistributionPipeline.yml")


def _source(**overrides: Any) -> Source:
    base: dict[str, Any] = dict(
        id="local.gate",
        name="Local gate",
        status="candidate",
        source_type="other",
        authority="Local",
        license_url="https://example.invalid/license",
        attribution="Local",
        tables=[
            {
                "id": "rows",
                "ref": "odd.local.latest.rows",
                "columns_hint": {"id": "x", "name": "y"},
                "validations": [
                    {
                        "id": "odd.local.latest.rows",
                        "direct_sql": "SELECT 1 AS id, 'a' AS name",
                        "odd_sql": "SELECT id, name FROM odd.local.latest.rows",
                        "compare": "exact",
                    }
                ],
            }
        ],
        requirements={},
        auth={},
        release={},
        discovery={},
    )
    base.update(overrides)
    return Source(**base)


def _fake_rows(mapping: dict[str, list[tuple[Any, ...]]]):
    def fake(sql: str, *, install_repository: str | None, timeout_seconds: int) -> list[tuple[Any, ...]]:
        for needle, rows in mapping.items():
            if needle in sql:
                return rows
        raise RuntimeError(f"no fake rows for: {sql}")

    return fake


def test_changed_source_ids_maps_registry_files_and_ignores_everything_else() -> None:
    ids = changed_source_ids(
        [
            "registry/sources/fdic.bankfind-institutions.yml",
            "registry/sources/does-not-exist.yml",
            "tests/sources/test_fdic.py",
            "odd/cli.py",
            "registry/sources.yml",
        ],
        REGISTRY,
    )
    assert ids == ["fdic.bankfind-institutions"]


def test_validation_pair_ok_when_rows_match(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "_rows_with_timeout", _fake_rows({"SELECT 1": [(1, "a")], "FROM odd.": [(1, "a")]}))
    outcome = compare_validation_pair(
        _source(), "rows", "odd.local.latest.rows", "SELECT 1 AS id, 'a' AS name", "SELECT id, name FROM odd.local.latest.rows",
        compare="exact", install_repository=None, timeout_seconds=5,
    )
    assert outcome.status == "ok"
    assert (outcome.direct_rows, outcome.odd_rows) == (1, 1)


def test_validation_pair_mismatch_when_facade_differs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "_rows_with_timeout", _fake_rows({"SELECT 1": [(1, "a")], "FROM odd.": [(1, "b")]}))
    outcome = compare_validation_pair(
        _source(), "rows", "v", "SELECT 1 AS id, 'a' AS name", "SELECT id, name FROM odd.local.latest.rows",
        compare="exact", install_repository=None, timeout_seconds=5,
    )
    assert outcome.status == "mismatch"
    assert "row 0 differs" in outcome.detail


def test_validation_pair_rejects_zero_rows_on_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "_rows_with_timeout", _fake_rows({"SELECT 1": [], "FROM odd.": []}))
    outcome = compare_validation_pair(
        _source(), "rows", "v", "SELECT 1 AS id", "SELECT id FROM odd.local.latest.rows",
        compare="exact", install_repository=None, timeout_seconds=5,
    )
    assert outcome.status == "mismatch"
    assert "zero rows" in outcome.detail


def test_validation_pair_set_compare_ignores_order_and_strings_types(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "_rows_with_timeout", _fake_rows({"SELECT 1": [(2, "b"), (1, "a")], "FROM odd.": [("1", "a"), ("2", "b")]}))
    outcome = compare_validation_pair(
        _source(), "rows", "v", "SELECT 1 AS id", "SELECT id FROM odd.local.latest.rows",
        compare="set", install_repository=None, timeout_seconds=5,
    )
    assert outcome.status == "ok"


def test_validation_pair_reports_odd_sql_error_with_direct_row_count(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(sql: str, *, install_repository: str | None, timeout_seconds: int) -> list[tuple[Any, ...]]:
        if "FROM odd." in sql:
            raise RuntimeError("Catalog Error: schema does not exist")
        return [(1, "a")]

    monkeypatch.setattr(gate, "_rows_with_timeout", fake)
    outcome = compare_validation_pair(
        _source(), "rows", "v", "SELECT 1 AS id", "SELECT id FROM odd.local.latest.rows",
        compare="exact", install_repository=None, timeout_seconds=5,
    )
    assert outcome.status == "error"
    assert "odd_sql failed" in outcome.detail
    assert outcome.direct_rows == 1


def test_validation_pair_installs_declared_extensions_before_direct_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def fake(sql: str, *, install_repository: str | None, timeout_seconds: int) -> list[tuple[Any, ...]]:
        seen["odd" if "FROM odd." in sql else "direct"] = sql
        return [(1,)]

    monkeypatch.setattr(gate, "_rows_with_timeout", fake)
    source = _source(requirements={"duckdb_extensions": ["httpfs", {"name": "zipfs", "repository": "community"}]})
    outcome = compare_validation_pair(
        source, "rows", "v", "LOAD httpfs;\nLOAD zipfs;\nSELECT 1 AS id", "SELECT id FROM odd.local.latest.rows",
        compare="exact", install_repository=None, timeout_seconds=5,
    )
    assert outcome.status == "ok"
    assert [s.strip() for s in seen["direct"].split(";\n")] == [
        "INSTALL httpfs",
        "INSTALL zipfs FROM community",
        "LOAD httpfs",
        "LOAD zipfs",
        "SELECT 1 AS id",
    ]
    # The facade side installs its own requirements; nothing is injected there.
    assert "INSTALL httpfs" not in seen["odd"]


def test_validation_pair_installs_odd_for_direct_sql_that_loads_the_extension(monkeypatch: pytest.MonkeyPatch) -> None:
    """Native-wrapper sources (PxWeb POST, NASA POWER, BLS/FRED series) have no plain-DuckDB
    control reader: their direct_sql runs ``LOAD open_data_duck`` and calls the wrapper. The
    gate must install the PR-built artifact for that side too, or it dies with
    ``Extension ... open_data_duck.duckdb_extension not found`` on a fresh runner."""
    seen: dict[str, str | None] = {}

    def fake(sql: str, *, install_repository: str | None, timeout_seconds: int) -> list[tuple[Any, ...]]:
        seen["odd" if "FROM odd." in sql else "direct"] = install_repository
        return [(1,)]

    monkeypatch.setattr(gate, "_rows_with_timeout", fake)
    source = _source(requirements={"duckdb_extensions": ["httpfs"]})
    outcome = compare_validation_pair(
        source, "rows", "v",
        "LOAD httpfs;\nLOAD open_data_duck;\nSELECT 1 AS id FROM open_data_pxweb_v1_post('https://x/api/v1/t', '{}')",
        "SELECT id FROM odd.local.latest.rows",
        compare="exact", install_repository="/tmp/pr-artifact", timeout_seconds=5,
    )
    assert outcome.status == "ok"
    assert seen == {"direct": "/tmp/pr-artifact", "odd": "/tmp/pr-artifact"}

    # A plain-reader control query still runs on bare DuckDB: no ODD install on the direct side.
    seen.clear()
    outcome = compare_validation_pair(
        source, "rows", "v", "LOAD httpfs;\nSELECT 1 AS id", "SELECT id FROM odd.local.latest.rows",
        compare="exact", install_repository="/tmp/pr-artifact", timeout_seconds=5,
    )
    assert outcome.status == "ok"
    assert seen == {"direct": None, "odd": "/tmp/pr-artifact"}


def test_direct_sql_needs_odd_matches_only_a_load_statement() -> None:
    assert gate.direct_sql_needs_odd("LOAD httpfs;\n  load OPEN_DATA_DUCK ;\nSELECT 1")
    assert not gate.direct_sql_needs_odd("LOAD httpfs;\nSELECT 'LOAD open_data_duck' AS note")
    assert not gate.direct_sql_needs_odd("SELECT * FROM read_csv('https://x/open_data_duck.csv')")


def test_normalize_direct_sql_substitutes_the_key_placeholder_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source(auth={"type": "api_key", "env_var": "CENSUS_API_KEY", "duckdb_setting": "odd_census_api_key"})
    sql = "SELECT * FROM read_json('https://example.com/data?key=<your Census API key>')"

    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    assert gate.normalize_direct_sql(source, sql) == sql

    monkeypatch.setenv("CENSUS_API_KEY", "k3y")
    assert gate.normalize_direct_sql(source, sql) == "SELECT * FROM read_json('https://example.com/data?key=k3y')"


def test_normalize_direct_sql_without_requirements_is_a_no_op() -> None:
    sql = "SELECT 1 AS id, 'a' AS name"
    assert gate.normalize_direct_sql(_source(), sql) == sql
    assert gate.normalize_direct_sql(_source(requirements={"duckdb_extensions": []}), sql) == sql


@pytest.mark.skipif(
    os.environ.get("ODD_DUCKDB_NETWORK_TESTS") != "1",
    reason="set ODD_DUCKDB_NETWORK_TESTS=1 to install DuckDB extensions from the remote repository",
)
def test_fetch_rows_runs_load_httpfs_direct_sql_on_a_bare_extension_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Reproduces the CI runner: a fresh extension directory where httpfs was never installed.
    import duckdb

    real_connect = duckdb.connect

    def connect(database: str, *, config: dict[str, str]) -> Any:
        return real_connect(database, config={**config, "extension_directory": str(tmp_path)})

    monkeypatch.setattr(duckdb, "connect", connect)
    source = _source(requirements={"duckdb_extensions": ["httpfs"]})
    direct_sql = "LOAD httpfs;\nSELECT 1 AS id"
    with pytest.raises(Exception, match="not found"):
        gate.fetch_rows(direct_sql, install_repository=None)
    assert gate.fetch_rows(gate.normalize_direct_sql(source, direct_sql), install_repository=None) == [(1,)]


def test_run_gate_skips_metadata_only_and_fails_on_canary_breaking(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sources = [_source(), _source(id="local.meta", status="metadata-only", tables=[{"id": "t", "description": "d"}])]
    monkeypatch.setattr(gate, "load_sources", lambda path: sources)
    monkeypatch.setattr(gate, "_rows_with_timeout", _fake_rows({"SELECT 1": [(1, "a")], "FROM odd.": [(1, "a")]}))

    class FakeResult:
        def to_dict(self) -> dict[str, Any]:
            return {
                "source_id": "local.gate",
                "table_ref": "odd.local.latest.rows",
                "status": "breaking",
                "issues": [{"severity": "breaking", "classification": "missing-column", "message": "missing expected column: name"}],
            }

    monkeypatch.setattr(gate, "check_source", lambda source, **kwargs: [FakeResult()])
    report = run_gate(tmp_path / "sources.yml", ["local.gate", "local.meta"])

    assert [v.status for v in report.validations] == ["ok"]
    assert report.canary_breaking
    assert not report.passed
    text = format_report(report)
    assert text.startswith("Source PR gate: FAIL")
    assert "missing expected column: name" in text


def test_run_gate_passes_when_validations_and_canary_agree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gate, "load_sources", lambda path: [_source()])
    monkeypatch.setattr(gate, "_rows_with_timeout", _fake_rows({"SELECT 1": [(1, "a")], "FROM odd.": [(1, "a")]}))

    class OkResult:
        def to_dict(self) -> dict[str, Any]:
            return {"source_id": "local.gate", "table_ref": "odd.local.latest.rows", "status": "ok", "issues": []}

    monkeypatch.setattr(gate, "check_source", lambda source, **kwargs: [OkResult()])
    report = run_gate(tmp_path / "sources.yml", ["local.gate"])
    assert report.passed
    assert report.to_dict()["summary"] == {
        "validations": 1,
        "validation_ok": 1,
        "validation_skipped": 0,
        "validation_failed": 0,
        "canary_checked": 1,
        "canary_breaking": 0,
    }


def test_run_gate_rejects_unknown_source_id(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gate, "load_sources", lambda path: [_source()])
    with pytest.raises(ValueError, match="unknown source ids: nope"):
        run_gate(tmp_path / "sources.yml", ["nope"])


def test_auth_required_source_without_key_is_skipped_not_failed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ODD_GATE_TEST_KEY", raising=False)
    source = _source(auth={"required": True, "env_var": "ODD_GATE_TEST_KEY"})
    monkeypatch.setattr(gate, "load_sources", lambda path: [source])
    report = run_gate(tmp_path / "sources.yml", ["local.gate"], skip_canary=True)
    assert [v.status for v in report.validations] == ["skipped"]
    assert report.passed


def test_sqllogictest_workflow_gates_source_prs_against_the_native_pr_artifact() -> None:
    # The gate runs against the extension from the native warm-ccache build, not the
    # manylinux container build, so source-only PRs do not wait for the Docker image.
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "source-pr-gate:" in text
    # zarbazan-infra auto-merge requires this check by name.
    assert "name: Source PR gate (validation pairs + canary probe)" in text
    assert "needs: duckdb-extension-sqllogictest" in text
    assert "if: github.event_name == 'pull_request'" in text
    assert "scripts/source_pr_gate.py" in text
    assert '--base "origin/${BASE_REF}"' in text
    assert '--install-repository "${PWD}/custom-extension-repository"' in text
    assert "--allow-empty" in text
    assert text.count("name: open_data_duck-native-linux_amd64") == 2  # upload + download
    # The released duckdb v2.0.0 package only loads extensions stamped with its version;
    # the tagless submodule checkout would otherwise stamp the bare commit hash.
    assert "OVERRIDE_GIT_DESCRIBE: v2.0.0" in text
    assert "source-pr-gate:" not in DISTRIBUTION_WORKFLOW.read_text(encoding="utf-8")


def test_source_workflows_expose_ca_bundle_for_rdf_extension_libcurl() -> None:
    link = "sudo ln -sf /etc/ssl/certs/ca-certificates.crt /etc/pki/tls/certs/ca-bundle.crt"
    for workflow, run_marker in (
        (WORKFLOW, "scripts/source_pr_gate.py"),
        (Path(".github/workflows/source-contract-canary.yml"), "scripts/source_contract_canary.py"),
    ):
        text = workflow.read_text(encoding="utf-8")
        assert link in text, workflow
        # The link step must come before the run step that invokes the script (the path may
        # also appear earlier in the workflow's trigger list).
        assert text.index(link) < text.index(f"uv run python {run_marker}"), workflow


def test_normalize_odd_sql_injects_idempotent_catalog_setup_once() -> None:
    bare = "SELECT a FROM odd.x.latest.t ORDER BY a LIMIT 5;"
    with_setup = "LOAD open_data_duck;\nATTACH ':memory:' AS odd (TYPE open_data_duck);\nSELECT a FROM odd.x.latest.t ORDER BY a LIMIT 5;"
    for sql in (bare, with_setup):
        statements = [s.strip() for s in normalize_odd_sql(sql).split(";\n")]
        assert statements[0] == "LOAD open_data_duck"
        assert statements[1] == "ATTACH IF NOT EXISTS ':memory:' AS odd (TYPE open_data_duck)"
        assert statements[2:] == ["SELECT a FROM odd.x.latest.t ORDER BY a LIMIT 5"]


def test_normalize_odd_sql_keeps_real_setup_statements() -> None:
    sql = "LOAD open_data_duck; SET odd_fred_api_key = 'x'; ATTACH ':memory:' AS odd (TYPE open_data_duck); SELECT 1 FROM odd.a.latest.b"
    statements = [s.strip() for s in normalize_odd_sql(sql).split(";\n")]
    assert statements[2] == "SET odd_fred_api_key = 'x'"
    assert statements[-1] == "SELECT 1 FROM odd.a.latest.b"


def test_normalize_odd_sql_drops_the_placeholder_api_key_setting_for_keyed_sources() -> None:
    sql = "LOAD open_data_duck; SET odd_census_api_key = '<your Census API key>'; SET VARIABLE y = 2; ATTACH ':memory:' AS odd (TYPE open_data_duck); SELECT 1 FROM odd.a.latest.b"
    statements = [s.strip() for s in normalize_odd_sql(sql, auth_setting="odd_census_api_key").split(";\n")]
    assert statements[2:] == ["SET VARIABLE y = 2", "SELECT 1 FROM odd.a.latest.b"]


BASE_SOURCE_YAML = """\
id: local.rows
name: Local rows
status: candidate
source_type: other
authority: Local
tables:
- id: first
  ref: odd.local.latest.first
"""


def test_descriptive_only_change_ignores_categories_but_not_data_fields() -> None:
    with_categories = BASE_SOURCE_YAML.replace("source_type: other\n", "source_type: other\ncategories:\n- trade\n")
    assert descriptive_only_change(BASE_SOURCE_YAML, with_categories)
    assert descriptive_only_change(with_categories, with_categories.replace("- trade", "- elections"))
    assert not descriptive_only_change(BASE_SOURCE_YAML, with_categories.replace("odd.local.latest.first", "odd.local.latest.second"))
    assert not descriptive_only_change(None, with_categories)  # new source: always probe
    assert not descriptive_only_change(BASE_SOURCE_YAML, "not: [valid")  # unparsable: let the gate look


def test_changed_paths_skip_sources_whose_only_change_is_descriptive(monkeypatch: pytest.MonkeyPatch) -> None:
    head = {"registry/sources/a.yml": BASE_SOURCE_YAML.replace("source_type: other\n", "source_type: other\ncategories:\n- trade\n"),
            "registry/sources/b.yml": BASE_SOURCE_YAML.replace("latest.first", "latest.second")}
    base = {"registry/sources/a.yml": BASE_SOURCE_YAML, "registry/sources/b.yml": BASE_SOURCE_YAML}
    monkeypatch.setattr(gate, "_git_diff_names", lambda base_ref, repo_root: ["registry/sources/a.yml", "registry/sources/b.yml", "odd/cli.py"])
    monkeypatch.setattr(gate, "_git_show", lambda base_ref, path, repo_root: base.get(path))
    monkeypatch.setattr(gate, "_read_head", lambda path, repo_root: head.get(path))
    assert gate.changed_paths_from_git("origin/main") == ["registry/sources/b.yml", "odd/cli.py"]


def _api_response(path: Path, rows: list[dict[str, Any]]) -> str:
    path.write_text(json.dumps(rows), encoding="utf-8")
    return f"read_json('{path}')"


def _run_locally(monkeypatch: pytest.MonkeyPatch, responses: dict[str, str]) -> list[str]:
    """Run gate SQL in plain DuckDB, reading the fixture response whose key appears in the query."""
    executed: list[str] = []

    def fake(sql: str, *, install_repository: str | None, timeout_seconds: int) -> list[tuple[Any, ...]]:
        query = sql.split(";\n")[-1]
        executed.append(query)
        response = next(relation for needle, relation in responses.items() if needle in query)
        return gate.fetch_rows(query.replace("odd.local.latest.rows", response), install_repository=None)

    monkeypatch.setattr(gate, "_rows_with_timeout", fake)
    return executed


def _gate_table(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **table_fields: Any) -> gate.GateReport:
    source = _source()
    source.tables[0].update(table_fields, validations=[])
    monkeypatch.setattr(gate, "load_sources", lambda path: [source])
    return run_gate(tmp_path / "sources.yml", ["local.gate"], skip_canary=True)


def test_gate_fails_on_an_all_null_key_column_and_names_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rows = [{"id": 1, "name": None}, {"id": None, "name": None}]
    _run_locally(monkeypatch, {"odd.local": _api_response(tmp_path / "rows.json", rows)})
    report = _gate_table(monkeypatch, tmp_path, key_columns=["id", "name"])
    assert not report.passed
    assert "[breaking] key column is NULL in all 2 sampled rows: name" in format_report(report)


def test_gate_passes_when_each_key_column_has_a_value(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rows = [{"id": 1, "name": None}, {"id": None, "name": "b"}]
    _run_locally(monkeypatch, {"odd.local": _api_response(tmp_path / "rows.json", rows)})
    report = _gate_table(monkeypatch, tmp_path, key_columns=["id", "name"])
    assert [v.status for v in report.validations] == ["ok"]
    assert report.passed


def test_gate_reports_an_empty_table_separately_from_null_columns(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _run_locally(monkeypatch, {"odd.local": "(SELECT 'a' AS name WHERE false)"})
    report = _gate_table(monkeypatch, tmp_path, key_columns=["name"])
    assert [(v.status, v.detail) for v in report.validations] == [("empty", "table returned zero rows")]
    assert not report.passed


def test_gate_runs_no_value_checks_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    executed = _run_locally(monkeypatch, {})
    assert _gate_table(monkeypatch, tmp_path).passed
    assert executed == []


API_ROWS = [{"id": series, "year": year} for series in ("a", "b") for year in (2023, 2024)]
WIDE = "year BETWEEN 2023 AND 2024"
NARROW = "id = 'a' AND year = 2024"


@pytest.mark.parametrize(
    ("narrow_response", "status", "detail"),
    [
        ([{"id": "a", "year": 2024}], "ok", "API returned narrow=1 rows, wide=4 rows"),
        (API_ROWS, "breaking", f"API ignored the filter: 3 of 4 returned rows do not match: {NARROW}"),
        # The API applied `id` but ignored `year`: fewer rows than wide, but not all of them match.
        (API_ROWS[:2], "breaking", f"API ignored the filter: 1 of 2 returned rows do not match: {NARROW}"),
        ([{"id": "a", "year": 2024}] * 4, "breaking", "filter did not narrow the API result: narrow=4 rows, wide=4 rows"),
    ],
)
def test_gate_catches_an_api_that_ignores_its_filter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, narrow_response: list[dict[str, Any]], status: str, detail: str
) -> None:
    responses = {
        WIDE: _api_response(tmp_path / "wide.json", API_ROWS),
        NARROW: _api_response(tmp_path / "narrow.json", narrow_response),
    }
    _run_locally(monkeypatch, responses)
    report = _gate_table(monkeypatch, tmp_path, pushed_filter={"wide": WIDE, "narrow": NARROW})
    assert [(v.status, v.detail) for v in report.validations] == [(status, detail)]
    assert report.passed is (status == "ok")


def test_gate_reports_an_empty_filtered_api_result_separately(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    empty = "(SELECT 'a' AS id, year::INTEGER AS year FROM range(0) AS t(year))"
    _run_locally(monkeypatch, {WIDE: _api_response(tmp_path / "wide.json", API_ROWS), NARROW: empty})
    report = _gate_table(monkeypatch, tmp_path, pushed_filter={"wide": WIDE, "narrow": NARROW})
    assert [v.status for v in report.validations] == ["empty"]
    assert not report.passed


def test_key_column_check_sends_the_filter_a_parameterized_table_needs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    executed = _run_locally(monkeypatch, {"odd.local": _api_response(tmp_path / "rows.json", API_ROWS)})
    _gate_table(monkeypatch, tmp_path, key_columns=["id"], pushed_filter={"wide": WIDE, "narrow": NARROW})
    assert f"WHERE {NARROW} LIMIT" in executed[0]


def test_pushed_filter_probe_skips_offline_fixture_hosts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    executed = _run_locally(monkeypatch, {})
    api = {"dialect": "socrata", "path": "https://fixture.invalid/x.csv?$where={where}", "filters": {}}
    report = _gate_table(monkeypatch, tmp_path, api=api, pushed_filter={"wide": WIDE, "narrow": NARROW})
    assert [(v.status, v.detail) for v in report.validations] == [("skipped", "api.path host is a reserved .invalid name")]
    assert report.passed
    assert executed == []


def test_pushed_filter_plan_reader_follows_the_scan_through_an_in_list_mark_join() -> None:
    # `geo IN (five or more codes)` becomes HASH_JOIN(MARK) over the scan and a COLUMN_DATA_SCAN of
    # the literals; the literal side is not a source scan and must not fail the probe (#1528 gate).
    import duckdb

    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT 'EA' AS geo UNION ALL SELECT 'DE' UNION ALL SELECT 'XX'")
    plan = con.execute(
        "EXPLAIN (ANALYZE, FORMAT JSON) SELECT * FROM t WHERE geo IN ('EA', 'EU', 'DE', 'FR', 'IT')"
    ).fetchone()[1]
    assert "HASH_JOIN" in plan
    assert gate.scanned_and_matching_rows(plan) == (3, 2)


def test_open_data_api_query_tables_declare_pushed_filter() -> None:
    for source in gate.load_sources(REGISTRY):
        for table in source.tables:
            if "api" in table:
                assert set(table["pushed_filter"]) == {"wide", "narrow"}, table.get("ref")


def test_value_checks_keep_validation_setup_but_not_the_placeholder_key() -> None:
    source = _source(auth={"duckdb_setting": "odd_x_api_key"})
    table = {"validations": [{"odd_sql": "SET odd_x_api_key = '<your key>'; SET VARIABLE y = 2; SELECT 1 FROM odd.a.latest.b"}]}
    statements = [s.strip() for s in gate._facade_sql(source, table, "SELECT 2").split(";\n")]
    assert statements == [*gate.ODD_CATALOG_SETUP, "SET VARIABLE y = 2", "SELECT 2"]


def test_bls_and_fred_series_declare_value_checks() -> None:
    tables = {table.get("ref"): table for source in gate.load_sources(REGISTRY) for table in source.tables}
    for ref in ("odd.bls.latest.series", "odd.fred.latest.series"):
        assert "value" in tables[ref]["key_columns"]
        assert set(tables[ref]["pushed_filter"]) == {"wide", "narrow"}


def test_canary_and_gate_pass_keyed_source_secrets_into_their_step_env() -> None:
    canary_workflow = Path(".github/workflows/source-contract-canary.yml").read_text(encoding="utf-8")
    gate_workflow = WORKFLOW.read_text(encoding="utf-8")
    for env_var in ("FRED_API_KEY", "CENSUS_API_KEY", "BLS_API_KEY"):
        line = f"{env_var}: ${{{{ secrets.{env_var} }}}}"
        assert line in canary_workflow, f"canary workflow must pass {env_var}"
        assert line in gate_workflow, f"source PR gate must pass {env_var}"
