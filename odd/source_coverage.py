"""Count registry sources by domain and geography against the coverage plan.

The plan lives in ``docs/source-coverage.yml``. Sources are classified by
source-id prefix (longest prefix wins) so the registry schema stays small.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PLAN = Path("docs/source-coverage.yml")
DEFAULT_SOURCES_DIR = Path("registry/sources")
UNCLASSIFIED = "unclassified"
# Statuses of sources that cannot be queried yet.
NOT_QUERYABLE = {"metadata-only", "connector-blocked"}


@dataclass
class CoveragePlan:
    geography_targets: dict[str, float]
    domains: dict[str, dict[str, Any]]
    closed_families: list[dict[str, str]]
    classify: dict[str, list[str]]
    wanted: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CoverageReport:
    total: int = 0
    by_domain: Counter = field(default_factory=Counter)
    by_geography: Counter = field(default_factory=Counter)
    unclassified: list[str] = field(default_factory=list)


def load_plan(path: Path = DEFAULT_PLAN) -> CoveragePlan:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return CoveragePlan(
        geography_targets=data["geography_targets"],
        domains=data["domains"],
        closed_families=data.get("closed_families", []),
        classify=data["classify"],
        wanted=data.get("wanted", []),
    )


def classify_source(source_id: str, rules: dict[str, list[str]]) -> tuple[str, str]:
    matches = [prefix for prefix in rules if source_id.startswith(prefix)]
    if not matches:
        return UNCLASSIFIED, UNCLASSIFIED
    domain, geography = rules[max(matches, key=len)]
    return domain, geography


def is_fixture(source_id: str) -> bool:
    return source_id.startswith(("aaa.", "open-data-duck.")) or source_id.endswith("-fixture")


def registry_source_ids(sources_dir: Path = DEFAULT_SOURCES_DIR) -> list[str]:
    ids = []
    for path in sorted(sources_dir.glob("*.yml")):
        source_id = yaml.safe_load(path.read_text(encoding="utf-8"))["id"]
        if not is_fixture(source_id):
            ids.append(source_id)
    return ids


def registry_source_statuses(sources_dir: Path = DEFAULT_SOURCES_DIR) -> dict[str, str]:
    statuses = {}
    for path in sorted(sources_dir.glob("*.yml")):
        source = yaml.safe_load(path.read_text(encoding="utf-8"))
        statuses[source["id"]] = source.get("status", "")
    return statuses


def open_wanted(plan: CoveragePlan, statuses: dict[str, str]) -> list[dict[str, Any]]:
    """Wanted topics that no queryable registry source answers yet, in plan order."""
    queryable = {source_id for source_id, status in statuses.items() if status not in NOT_QUERYABLE}
    return [item for item in plan.wanted if not queryable & set(item["satisfied_by"])]


def build_report(source_ids: list[str], plan: CoveragePlan) -> CoverageReport:
    report = CoverageReport(total=len(source_ids))
    for source_id in source_ids:
        domain, geography = classify_source(source_id, plan.classify)
        report.by_domain[domain] += 1
        report.by_geography[geography] += 1
        if domain == UNCLASSIFIED:
            report.unclassified.append(source_id)
    return report


def next_domains(report: CoverageReport, plan: CoveragePlan, limit: int = 5) -> list[str]:
    """Highest-priority domains first; within a tier, fewest sources first."""
    ranked = sorted(plan.domains, key=lambda d: (plan.domains[d]["priority"], report.by_domain[d], d))
    return ranked[:limit]


def format_report(report: CoverageReport, plan: CoveragePlan, wanted: list[dict[str, Any]] | None = None) -> str:
    lines = [f"Sources: {report.total}", "", "Geography (current share -> target share of new sources):"]
    geographies = list(plan.geography_targets) + [g for g in report.by_geography if g not in plan.geography_targets]
    for geography in geographies:
        count = report.by_geography[geography]
        target = plan.geography_targets.get(geography)
        target_text = f"{target:.0%}" if target is not None else "-"
        lines.append(f"  {geography:<20} {count:>4}  {count / report.total:>4.0%} -> {target_text}")
    lines += ["", "Domains (priority, count):"]
    for domain in sorted(plan.domains, key=lambda d: (plan.domains[d]["priority"], report.by_domain[d])):
        lines.append(f"  P{plan.domains[domain]['priority']} {domain:<26} {report.by_domain[domain]:>4}")
    other = {d: c for d, c in report.by_domain.items() if d not in plan.domains}
    for domain, count in sorted(other.items()):
        lines.append(f"  -- {domain:<26} {count:>4}")
    if wanted:
        lines += ["", "Wanted first (a data user is waiting; do these before Scout next):"]
        for item in wanted:
            lines.append(f"  {item['topic']} ({item['wanted_by']}): " + "; ".join(item.get("candidates", [])))
    lines += ["", "Scout next: " + ", ".join(next_domains(report, plan))]
    if plan.closed_families:
        lines.append("Closed families: " + ", ".join(f["prefix"] for f in plan.closed_families))
    if report.unclassified:
        lines.append("Unclassified (add a prefix to docs/source-coverage.yml): " + ", ".join(report.unclassified))
    return "\n".join(lines)
