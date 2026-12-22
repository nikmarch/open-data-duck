from pathlib import Path

from odd.source_coverage import (
    UNCLASSIFIED,
    CoveragePlan,
    CoverageReport,
    build_report,
    classify_source,
    format_report,
    load_plan,
    next_domains,
    open_wanted,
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


def wanted_plan(*wanted: dict) -> CoveragePlan:
    return CoveragePlan(geography_targets={}, domains={}, closed_families=[], classify={}, wanted=list(wanted))


CRIME = {"topic": "US national crime", "wanted_by": "quackcheck", "satisfied_by": ["fbi.ucr"], "candidates": ["FBI UCR (#1063)"]}
CPI = {"topic": "US inflation", "wanted_by": "quackcheck", "satisfied_by": ["bls.cpi.timeseries", "bls.cpi-flat-files"]}


def test_wanted_topic_stays_open_until_a_source_can_be_queried() -> None:
    plan = wanted_plan(CRIME, CPI)
    assert open_wanted(plan, {}) == [CRIME, CPI]
    # A source with metadata only, or one the engine cannot read yet, answers nothing.
    assert open_wanted(plan, {"bls.cpi.timeseries": "metadata-only", "fbi.ucr": "connector-blocked"}) == [CRIME, CPI]
    assert open_wanted(plan, {"bls.cpi-flat-files": "candidate"}) == [CRIME]
    assert open_wanted(plan, {"fbi.ucr": "candidate", "bls.cpi.timeseries": "candidate"}) == []


def test_report_lists_open_wanted_topics_before_scout_next() -> None:
    plan = wanted_plan(CRIME, CPI)
    text = format_report(CoverageReport(total=1), plan, open_wanted(plan, {"bls.cpi-flat-files": "candidate"}))
    assert "US national crime (quackcheck): FBI UCR (#1063)" in text
    assert "US inflation" not in text
    assert text.index("Wanted first") < text.index("Scout next")


def test_report_has_no_wanted_section_when_nothing_is_open() -> None:
    assert "Wanted first" not in format_report(CoverageReport(total=1), wanted_plan(), [])


def test_wanted_list_in_plan_is_well_formed() -> None:
    assert PLAN.wanted
    for item in PLAN.wanted:
        assert item["topic"] and item["wanted_by"] and item["why"], item
        assert item["satisfied_by"] and item["candidates"], item
