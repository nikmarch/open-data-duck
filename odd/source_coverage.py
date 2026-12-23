"""Count registry sources by domain and geography against the coverage plan.

The plan lives in ``docs/source-coverage.yml``. The domain is the source's
primary category (``categories[0]`` in its registry file). Geography is
classified by source-id prefix (longest prefix wins).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from odd.registry_model import load_yaml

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
    classify: dict[str, str]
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


def classify_geography(source_id: str, rules: dict[str, str]) -> str:
    matches = [prefix for prefix in rules if source_id.startswith(prefix)]
    if not matches:
        return UNCLASSIFIED
    return rules[max(matches, key=len)]


def classify_source(source_id: str, categories: list[str], rules: dict[str, str]) -> tuple[str, str]:
    """(domain, geography): the primary category and the prefix-classified geography."""
    return (categories[0] if categories else UNCLASSIFIED), classify_geography(source_id, rules)


def is_fixture(source_id: str) -> bool:
    return source_id.startswith(("aaa.", "open-data-duck.")) or source_id.endswith("-fixture")


def registry_sources(sources_dir: Path = DEFAULT_SOURCES_DIR) -> dict[str, list[str]]:
    """Non-fixture source id -> categories, in file order."""
    sources = {}
    for path in sorted(sources_dir.glob("*.yml")):
        source = load_yaml(path)
        if not is_fixture(source["id"]):
            sources[source["id"]] = list(source.get("categories", []))
    return sources


def registry_source_ids(sources_dir: Path = DEFAULT_SOURCES_DIR) -> list[str]:
    return list(registry_sources(sources_dir))


def source_categories(source_id: str, sources_dir: Path = DEFAULT_SOURCES_DIR) -> list[str]:
    return list(load_yaml(sources_dir / f"{source_id}.yml").get("categories", []))


def registry_source_statuses(sources_dir: Path = DEFAULT_SOURCES_DIR) -> dict[str, str]:
    statuses = {}
    for path in sorted(sources_dir.glob("*.yml")):
        source = load_yaml(path)
        statuses[source["id"]] = source.get("status", "")
    return statuses


def open_wanted(plan: CoveragePlan, statuses: dict[str, str]) -> list[dict[str, Any]]:
    """Wanted topics that no queryable registry source answers yet, in plan order."""
    queryable = {source_id for source_id, status in statuses.items() if status not in NOT_QUERYABLE}
    return [item for item in plan.wanted if not queryable & set(item["satisfied_by"])]


def build_report(sources: dict[str, list[str]], plan: CoveragePlan) -> CoverageReport:
    report = CoverageReport(total=len(sources))
    for source_id, categories in sources.items():
        domain, geography = classify_source(source_id, categories, plan.classify)
        report.by_domain[domain] += 1
        report.by_geography[geography] += 1
        if geography == UNCLASSIFIED:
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
        lines.append("No geography (add a prefix to classify in docs/source-coverage.yml): " + ", ".join(report.unclassified))
    return "\n".join(lines)
