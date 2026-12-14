from pathlib import Path

from odd.source_coverage import (
    UNCLASSIFIED,
    build_report,
    classify_source,
    load_plan,
    next_domains,
    registry_source_ids,
)

PLAN = load_plan(Path("docs/source-coverage.yml"))


def test_longest_prefix_wins() -> None:
    assert classify_source("census.cartographic.tract-boundaries", PLAN.classify) == ("boundaries-places", "us-national")
    assert classify_source("census.cbp", PLAN.classify) == ("economy-labor", "us-national")


def test_unknown_source_is_unclassified() -> None:
    assert classify_source("zz.new-source", PLAN.classify) == (UNCLASSIFIED, UNCLASSIFIED)


def test_plan_is_consistent() -> None:
    geographies = set(PLAN.geography_targets)
    for prefix, (domain, geography) in PLAN.classify.items():
        assert geography in geographies, prefix
        assert domain in PLAN.domains or domain == "other", prefix
    assert abs(sum(PLAN.geography_targets.values()) - 1.0) < 1e-9
    assert all(d["priority"] in (1, 2, 3) for d in PLAN.domains.values())


def test_next_domains_prefers_empty_priority_one() -> None:
    report = build_report(["fec.campaign-finance-bulk", "census.cbp"], PLAN)
    top = next_domains(report, PLAN, limit=3)
    assert all(PLAN.domains[d]["priority"] == 1 for d in top)
    assert "elections" not in top  # has one source; empty P1 domains rank first


def test_registry_ids_skip_fixtures() -> None:
    ids = registry_source_ids(Path("registry/sources"))
    assert ids
    assert not any(i.startswith("aaa.") or i.endswith("-fixture") for i in ids)
