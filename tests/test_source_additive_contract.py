from __future__ import annotations

from pathlib import Path


CENTRAL_AGGREGATE_TESTS = [
    Path("test/sql/open_data_duck.test"),
    Path("test/sql/open_data_duck_network.test"),
    Path("tests/test_duckdb_execution.py"),
    Path("tests/test_registry_validation.py"),
]


def strip_comments(text: str) -> str:
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        lines.append(line)
    return "\n".join(lines)


def test_census_cartographic_sources_stay_out_of_central_aggregate_tests() -> None:
    forbidden_fragments = [
        "census.cartographic.",
        "census_cartographic_",
        "census_cartographic.",
    ]

    offenders = []
    for path in CENTRAL_AGGREGATE_TESTS:
        content = strip_comments(path.read_text(encoding="utf-8"))
        for fragment in forbidden_fragments:
            if fragment in content:
                offenders.append(f"{path}: {fragment}")

    assert offenders == []
