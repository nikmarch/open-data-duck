import json
from pathlib import Path

from odd.source_coverage import (
    UNCLASSIFIED,
    CoveragePlan,
    CoverageReport,
    build_report,
    classify_geography,
    classify_source,
    format_report,
    load_plan,
    next_domains,
    open_wanted,
    registry_source_ids,
    registry_sources,
)

PLAN = load_plan(Path("docs/source-coverage.yml"))
SCHEMA = json.loads(Path("schema/source.schema.json").read_text(encoding="utf-8"))
CATEGORY_VOCABULARY = set(SCHEMA["$defs"]["source"]["properties"]["categories"]["items"]["enum"])


def test_longest_prefix_wins_for_geography() -> None:
    assert classify_geography("census.cartographic.tract-boundaries", PLAN.classify) == "us-national"
    assert classify_geography("ucdp.ged", PLAN.classify) == "global"


def test_domain_is_the_primary_category() -> None:
    assert classify_source("census.cbp", ["economy-labor", "demographics"], PLAN.classify) == ("economy-labor", "us-national")
    assert classify_source("zz.new-source", [], PLAN.classify) == (UNCLASSIFIED, UNCLASSIFIED)


def test_plan_is_consistent() -> None:
    geographies = set(PLAN.geography_targets)
    for prefix, geography in PLAN.classify.items():
        assert geography in geographies, prefix
    assert abs(sum(PLAN.geography_targets.values()) - 1.0) < 1e-9
    assert all(d["priority"] in (1, 2, 3) for d in PLAN.domains.values())


def test_category_vocabulary_is_the_domain_list_plus_other() -> None:
    assert CATEGORY_VOCABULARY == set(PLAN.domains) | {"other"}
    assert "national-statistics-intl" not in CATEGORY_VOCABULARY
    assert {"demographics", "energy"} <= CATEGORY_VOCABULARY


def test_next_domains_prefers_empty_priority_one() -> None:
    report = build_report({"fec.campaign-finance-bulk": ["elections"], "census.cbp": ["economy-labor"]}, PLAN)
    top = next_domains(report, PLAN, limit=3)
    assert all(PLAN.domains[d]["priority"] == 1 for d in top)
    assert "elections" not in top  # has one source; empty P1 domains rank first


def test_report_counts_the_primary_category_and_flags_missing_geography() -> None:
    report = build_report({"fema.openfema.nfip-claims": ["weather-climate-hazards", "property-housing"], "zz.new": ["trade"]}, PLAN)
    assert report.by_domain == {"weather-climate-hazards": 1, "trade": 1}
    assert report.unclassified == ["zz.new"]
    assert "zz.new" in format_report(report, PLAN)


def test_registry_ids_skip_fixtures() -> None:
    ids = registry_source_ids(Path("registry/sources"))
    assert ids
    assert not any(i.startswith("aaa.") or i.endswith("-fixture") for i in ids)


def test_every_registry_source_has_a_geography_prefix_and_valid_categories() -> None:
    sources = registry_sources(Path("registry/sources"))
    report = build_report(sources, PLAN)
    assert report.unclassified == []
    for source_id, categories in sources.items():
        assert 1 <= len(categories) <= 3, source_id
        assert set(categories) <= CATEGORY_VOCABULARY, source_id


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
