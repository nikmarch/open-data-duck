from __future__ import annotations

import re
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


EXACT_ROW_PINS = [
    # The weekly row-count refresh (`.github/workflows/row-count-refresh.yml`) rewrites
    # `rows_estimate` / `rows_as_of`; a test pinned to this week's number is red next week.
    # Assert the contract instead: `rows_estimate > 0`, `rows_as_of` is a YYYY-MM-DD string.
    re.compile(r'\["rows_as_of"\]\s*==\s*"\d{4}-\d{2}-\d{2}"'),
    re.compile(r'\["rows_estimate"\]\s*==\s*\d'),
    re.compile(r'\["rows_estimate"\],\s*\w+\["rows_as_of"\]'),
    re.compile(r'==\s*_tables\(\)\[\w+\]\["rows_estimate"\]'),
]


def test_source_tests_do_not_pin_refreshed_row_counts() -> None:
    offenders = []
    for path in sorted(Path("tests/sources").glob("test_*.py")):
        for number, line in enumerate(strip_comments(path.read_text(encoding="utf-8")).splitlines(), start=1):
            if any(pattern.search(line) for pattern in EXACT_ROW_PINS):
                offenders.append(f"{path}:{number}: {line.strip()}")

    assert offenders == []
