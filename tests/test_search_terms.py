from __future__ import annotations

import json
from pathlib import Path

from odd.registry_model import load_sources, search_sources
from odd.search_terms import matches, query_terms, tokenize

REGISTRY_PATH = Path("registry/sources.yml")
CASES = json.loads(Path("tests/search_cases.json").read_text(encoding="utf-8"))


def test_tokenize_lowercases_and_splits_on_non_alphanumerics() -> None:
    assert tokenize("Current RENTS, house-price index (2020=100)") == {"current", "rents", "house", "price", "index", "2020", "100"}


def test_query_terms_split_like_the_haystack() -> None:
    assert query_terms("Property-Housing  flood") == ["property", "housing", "flood"]
    assert query_terms("   ") == []


def test_matches_whole_words_with_optional_plural() -> None:
    tokens = tokenize("current rents and a point of interest")
    assert matches(["rent"], tokens)  # rent -> rents
    assert matches(["rents"], tokens)
    assert not matches(["poi"], tokens)  # not a prefix of "point"
    assert not matches(["curr"], tokens)
    assert matches(["rent", "interest"], tokens)
    assert not matches(["rent", "mortgage"], tokens)
    assert matches([], tokens)


def test_shared_cases_hold_on_the_real_registry() -> None:
    for case in CASES:
        ids = {source.id for source in search_sources(REGISTRY_PATH, case["query"])}
        for expected in case["expect"]:
            assert expected in ids, (case["query"], expected)
        for rejected in case["reject"]:
            assert rejected not in ids, (case["query"], rejected)


def test_shared_cases_are_mirrored_in_the_sqllogictest() -> None:
    sql = Path("test/sql/open_data_duck.test").read_text(encoding="utf-8")
    for case in CASES:
        assert f"open_data_search('{case['query']}')" in sql, case["query"]


def test_categories_and_table_descriptions_are_searchable() -> None:
    source = next(s for s in load_sources(REGISTRY_PATH) if s.id == "fhfa.hpi")
    tokens = source.search_tokens()
    assert "property" in tokens and "housing" in tokens
    for table in source.tables:
        assert tokenize(str(table.get("description", ""))) <= tokens
