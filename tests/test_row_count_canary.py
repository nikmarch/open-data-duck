"""Weekly counts inside the source contract canary, drop issues, and the weekly collector."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from odd.registry_model import Source, load_sources
from odd.row_count_refresh import (
    add_row_counts,
    apply_counts,
    count_day_of,
    is_row_drop,
    latest_counts,
    measure_table,
    set_table_row_estimate,
    sync_row_drop_issues,
)
from odd.source_contract_canary import shard_key, shard_of

FIRST = "odd.local.latest.first"
SECOND = "odd.local.latest.second"
SOURCE_YAML = f"""\
id: local.rows
name: Local rows
status: candidate
source_type: other
authority: Local
license_url: https://example.com/license
attribution: Local.
tables:
- id: first
  ref: {FIRST}
  description: First table.
  validations:
  - id: {FIRST}
    odd_sql: SELECT * FROM {FIRST};
- id: second
  ref: {SECOND}
  description: Second table.
  validations:
  - id: {SECOND}
    odd_sql: SELECT * FROM {SECOND};
"""


def _registry(tmp_path: Path, **first: Any) -> Path:
    """A registry with two tables; keywords set the first table's rows_* fields."""
    text = SOURCE_YAML
    if first:
        text = set_table_row_estimate(text, "first", **{"rows_as_of": "2026-12-01", "rows_basis": "full", **first})
    (tmp_path / "sources").mkdir(exist_ok=True)
    (tmp_path / "sources" / "local.rows.yml").write_text(text, encoding="utf-8")
    registry = tmp_path / "sources.yml"
    registry.write_text("sources_dir: sources\n", encoding="utf-8")
    return registry


def _first_table(registry: Path) -> dict[str, Any]:
    return load_sources(registry)[0].tables[0]


def _report(**first: Any) -> dict[str, Any]:
    """A canary report where both tables passed; keywords override the first table's result."""
    return {
        "results": [
            {"source_id": "local.rows", "table_id": "first", "table_ref": FIRST, "status": "ok", **first},
            {"source_id": "local.rows", "table_id": "second", "table_ref": SECOND, "status": "ok"},
        ]
    }


def _counter(*rows: int | Exception) -> Any:
    """Answers for successive counts of the first table; the second always has 7 rows."""
    answers = iter(rows)

    def count(sql: str, *, setup_sql: list[str], timeout_seconds: int) -> int:
        answer = next(answers) if FIRST in sql else 7
        if isinstance(answer, Exception):
            raise answer
        return answer

    return count


def _count(registry: Path, *rows: int | Exception, **first: Any) -> dict[str, Any]:
    report = _report(**first)
    add_row_counts(report, registry, install_repository=None, counter=_counter(*rows))
    return report


def _counted(rows: int, counted_at: str) -> dict[str, Any]:
    return _report(row_count={"status": "measured", "rows_basis": "full", "rows_estimate": rows, "counted_at": counted_at})


def test_count_day_is_stable_per_provider_and_spread_over_the_week(tmp_path: Path) -> None:
    sources = [source for source in load_sources(Path("registry/sources.yml")) if source.tables]
    days: dict[str, set[int]] = {}
    for source in sources:
        days.setdefault(shard_key(source), set()).add(count_day_of(source))

    assert all(len(provider_days) == 1 for provider_days in days.values())
    assert set.union(*days.values()) == set(range(7))
    # Providers that share an hour still spread over the week.
    assert len({count_day_of(source) for source in sources if shard_of(shard_key(source), 24) == 3}) > 1
    # Pinned: a changed hash would move every provider to another day.
    assert count_day_of(load_sources(_registry(tmp_path))[0]) == 1


def test_only_sources_due_on_the_count_day_are_counted(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    day = shard_of("local", 7)

    report = _report()
    add_row_counts(report, registry, count_day=(day + 1) % 7, install_repository=None, counter=_counter())
    assert report["row_counts"]["due"] == 0
    assert all("row_count" not in result for result in report["results"])

    add_row_counts(report, registry, count_day=day, install_repository=None, counter=_counter(1234))
    assert report["row_counts"]["measured"] == 2
    count = report["results"][0]["row_count"]
    assert (count["rows_estimate"], count["rows_basis"]) == (1234, "full")
    assert count["counted_at"].endswith("Z")


@pytest.mark.parametrize(
    "schema_read",
    [{"status": "breaking"}, {"status": "unreachable"}, {"status": "skipped"}, {"status": "ok", "via_proxy": True}],
)
def test_failed_or_proxied_schema_read_is_not_counted(tmp_path: Path, schema_read: dict[str, Any]) -> None:
    report = _count(_registry(tmp_path), 1234, **schema_read)

    assert report["results"][0]["row_count"]["status"] == "skipped"
    assert report["results"][1]["row_count"]["status"] == "measured"


def test_count_timeout_keeps_the_old_value_and_the_contract_status(tmp_path: Path) -> None:
    registry = _registry(tmp_path, rows_estimate=100)
    report = _count(registry, TimeoutError("count(*) timed out after 1s"))

    assert report["results"][0]["status"] == "ok"
    assert report["results"][0]["row_count"]["status"] == "timeout"
    apply_counts(latest_counts([report]), tmp_path / "sources")
    assert _first_table(registry)["rows_estimate"] == 100


def test_table_with_a_required_filter_is_not_counted(tmp_path: Path) -> None:
    source: Source = load_sources(_registry(tmp_path))[0]
    table = {
        **source.tables[0],
        "api": {"filters": {"year": {"required": True}}},
        "pushed_filter": {"wide": "year > 2000", "narrow": "year = 2024"},
    }

    assert measure_table(source, table, install_repository=None, counter=_counter(1)).status == "skipped"


@pytest.mark.parametrize(
    ("basis", "rows", "expected"),
    [("full", 0, True), ("full", 49, True), ("full", 50, False), ("full", 200, False), ("sample", 0, False)],
)
def test_row_drop_threshold(basis: str, rows: int, expected: bool) -> None:
    assert is_row_drop({"rows_estimate": 100, "rows_basis": basis}, rows) is expected


def test_row_drop_needs_a_previous_count() -> None:
    assert is_row_drop({}, 0) is False
    assert is_row_drop({"rows_estimate": 0, "rows_basis": "full"}, 0) is False


@pytest.mark.parametrize("rows", [0, 49])
def test_confirmed_drop_is_flagged_and_stays_out_of_the_registry(tmp_path: Path, rows: int) -> None:
    registry = _registry(tmp_path, rows_estimate=100)
    report = _count(registry, rows, rows)

    assert report["results"][0]["row_count"]["drop"] is True
    assert report["results"][0]["status"] == "ok"
    _, left_out = apply_counts(latest_counts([report]), tmp_path / "sources")
    assert left_out == [f"local.rows/first: suspicious drop 100 -> {rows}, needs review"]
    assert _first_table(registry)["rows_estimate"] == 100
    # The healthy table of the same source is still updated.
    assert load_sources(registry)[0].tables[1]["rows_estimate"] == 7


def test_recount_recovery_uses_the_second_count(tmp_path: Path) -> None:
    count = _count(_registry(tmp_path, rows_estimate=100), 0, 101)["results"][0]["row_count"]

    assert count["rows_estimate"] == 101
    assert "drop" not in count


def test_failed_recount_confirms_nothing(tmp_path: Path) -> None:
    count = _count(_registry(tmp_path, rows_estimate=100), 0, TimeoutError("slow"))["results"][0]["row_count"]

    assert count["status"] == "timeout"
    assert "drop" not in count and "rows_estimate" not in count


def test_sample_table_that_shrinks_is_not_recounted_or_flagged(tmp_path: Path) -> None:
    registry = _registry(tmp_path, rows_estimate=100, rows_basis="sample")
    count = _count(registry, 1)["results"][0]["row_count"]

    assert (count["rows_estimate"], count["rows_basis"]) == (1, "sample")
    assert "drop" not in count


class FakeGitHub:
    """Holds at most one row-count-drop issue, enough to follow its life across runs."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.body: str | None = None
        self.calls: list[str] = []
        self.labels: list[str] = []
        monkeypatch.setattr("odd.row_count_refresh._list_issues", self.list_issues)
        monkeypatch.setattr("odd.row_count_refresh._gh", self.gh)

    def list_issues(self, *, repo: str | None = None, label: str) -> list[dict[str, Any]]:
        assert label == "row-count-drop"
        return [] if self.body is None else [{"number": 5, "title": "Row count dropped: local.rows"}]

    def gh(self, args: list[str], *, repo: str | None = None, input_text: str | None = None) -> str:
        if args[1] == "view":
            return f"{self.body}\n"
        self.calls.append(args[1])
        if args[1] == "create":
            self.labels = [args[index + 1] for index, arg in enumerate(args) if arg == "--label"]
        self.body = None if args[1] == "close" else input_text
        return ""


def test_drop_issue_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    github = FakeGitHub(monkeypatch)
    registry = _registry(tmp_path, rows_estimate=100)

    sync_row_drop_issues(_count(registry, 0, 0), registry, dry_run=True)
    assert github.calls == []

    sync_row_drop_issues(_count(registry, 0, 0), registry)
    assert github.calls == ["create"]
    assert github.labels == ["row-count-drop", "blocked"]
    assert f"- `{FIRST}`: 100 -> 0 rows, counted " in str(github.body)

    # A day without counts, and a count that times out, say nothing new.
    sync_row_drop_issues(_report(), registry)
    sync_row_drop_issues(_count(registry, TimeoutError("slow")), registry)
    assert github.calls == ["create"]

    sync_row_drop_issues(_count(registry, 10, 10), registry)
    assert github.calls == ["create", "edit"]
    assert "100 -> 10 rows" in str(github.body)

    sync_row_drop_issues(_count(registry, 99), registry)
    assert github.calls == ["create", "edit", "close"]


def test_drop_issue_closes_when_the_registry_accepts_the_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    github = FakeGitHub(monkeypatch)
    registry = _registry(tmp_path, rows_estimate=100)
    sync_row_drop_issues(_count(registry, 10, 10), registry)

    sync_row_drop_issues(_report(), _registry(tmp_path, rows_estimate=10))

    assert github.calls == ["create", "close"]


def test_collector_picks_the_newest_count_and_changes_only_rows_lines(tmp_path: Path) -> None:
    registry = _registry(tmp_path, rows_estimate=100)
    path = tmp_path / "sources" / "local.rows.yml"
    before = path.read_text(encoding="utf-8").splitlines()
    reports = [
        _counted(110, "2026-12-08T03:20:00Z"),
        _counted(120, "2026-12-15T03:20:00Z"),
        _counted(115, "2026-12-15T01:20:00Z"),
        _report(row_count={"status": "timeout", "rows_basis": "full"}),
        _report(),
    ]

    changed, left_out = apply_counts(latest_counts(reports), tmp_path / "sources")

    assert (changed, left_out) == ([path], [])
    table = _first_table(registry)
    assert (table["rows_estimate"], table["rows_as_of"], table["rows_basis"]) == (120, "2026-12-15", "full")
    after = path.read_text(encoding="utf-8").splitlines()
    assert [line for line in after if "rows_" not in line] == [line for line in before if "rows_" not in line]


def test_collector_never_replaces_a_newer_registry_value(tmp_path: Path) -> None:
    _registry(tmp_path, rows_estimate=100, rows_as_of="2026-12-20")

    changed, left_out = apply_counts(latest_counts([_counted(120, "2026-12-15T03:20:00Z")]), tmp_path / "sources")

    assert changed == []
    assert left_out == ["local.rows/first: the registry already has a count from 2026-12-20"]


def test_collector_skips_a_source_that_left_the_registry(tmp_path: Path) -> None:
    assert apply_counts(latest_counts([_counted(120, "2026-12-15T03:20:00Z")]), tmp_path) == (
        [],
        ["local.rows/first: no longer in the registry"],
    )


def test_collector_script_reads_a_directory_and_fails_without_reports(tmp_path: Path) -> None:
    from scripts.row_count_refresh import main

    registry = _registry(tmp_path)
    reports = tmp_path / "reports"
    (reports / "1").mkdir(parents=True)
    arguments = [str(reports), "--sources-dir", str(tmp_path / "sources")]
    assert main(arguments) == 1

    report = _counted(120, "2026-12-15T03:20:00Z")
    (reports / "1" / "source-contract-report.json").write_text(json.dumps(report), encoding="utf-8")
    assert main(arguments) == 0
    assert _first_table(registry)["rows_estimate"] == 120
