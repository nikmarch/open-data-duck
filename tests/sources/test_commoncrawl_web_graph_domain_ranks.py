from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

import duckdb

from odd.registry import load_registry


SOURCE_ID = "commoncrawl.web-graph.domain-ranks"
REF = "odd.commoncrawl_web_graph.latest.domain_ranks"
RELEASE = "cc-main-2026-oct-nov-dec"
GRAPHINFO_URL = "https://index.commoncrawl.org/graphinfo.json"
FILE_URL = (
    f"https://data.commoncrawl.org/projects/hyperlinkgraph/{RELEASE}/domain/{RELEASE}-domain-ranks.txt.gz"
)
UPSTREAM_ROWS = [
    "#harmonicc_pos\t#harmonicc_val\t#pr_pos\t#pr_val\t#host_rev\t#n_hosts",
    "1\t3.1320018E7\t1\t0.01612479863775056\tcom.googleapis\t5669",
    "119\t2.1106034E7\t376\t6.63197935167559E-5\tuk.co.bbc\t258",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _single_statement(sql: str) -> str:
    """The native validator allows one statement and none of the blocked words."""
    statement = sql.rstrip().removesuffix(";")
    assert ";" not in statement
    assert not set(re.findall(r"[a-z0-9_]+", statement.lower())) & BLOCKED_TOKENS
    return statement


def test_web_graph_carries_the_requested_attribution() -> None:
    """Common Crawl allowed the use on condition of credit with these links."""
    source = _source()
    (table,) = source["tables"]
    (terms,) = [warning for warning in table["warnings"] if warning.startswith("Terms:")]
    for text in (source["attribution"], terms):
        assert "Common Crawl Foundation" in text
        assert "https://commoncrawl.org/web-graphs" in text
        assert "https://commoncrawl.org/terms-of-use" in text
        assert "https://webgraph.di.unimi.it/" in text


def test_latest_release_is_the_one_with_the_newest_crawl(tmp_path: Path) -> None:
    """Month names do not sort: as text, sep-oct-nov comes after oct-nov-dec."""
    graphinfo = tmp_path / "graphinfo.json"
    graphinfo.write_text(
        json.dumps(
            [
                {"id": "cc-main-2026-sep-oct-nov", "crawls": ["CC-MAIN-2026-39", "CC-MAIN-2026-43", "CC-MAIN-2026-47"]},
                {"id": RELEASE, "crawls": ["CC-MAIN-2026-43", "CC-MAIN-2026-47", "CC-MAIN-2026-51"], "stats": {}},
                {"id": "cc-main-2017-aug-sep-oct", "crawls": ["CC-MAIN-2017-43", "CC-MAIN-2017-39"]},
            ]
        )
    )
    resolve_sql = _single_statement(_source()["release"]["latest"]["resolve_sql"])
    assert GRAPHINFO_URL in resolve_sql
    assert duckdb.connect().execute(resolve_sql.replace(GRAPHINFO_URL, str(graphinfo))).fetchall() == [(RELEASE,)]


def test_facade_renames_columns_and_restores_the_domain(tmp_path: Path) -> None:
    source = _source()
    discover_sql = _single_statement(source["discovery"]["discover_sql"]).replace("{release}", RELEASE)
    ((name, reader, path),) = duckdb.connect().execute(discover_sql).fetchall()
    assert (name, reader) == ("domain_ranks", "sql")
    assert path.count(FILE_URL) == 1

    sample = tmp_path / "ranks.txt.gz"
    with gzip.open(sample, "wt", encoding="utf-8") as handle:
        handle.write("\n".join(UPSTREAM_ROWS) + "\n")
    cursor = duckdb.connect().execute(path.replace(FILE_URL, str(sample)))
    assert [column[0] for column in cursor.description] == list(source["tables"][0]["columns_hint"])
    assert cursor.fetchall() == [
        (1, "googleapis.com", "com.googleapis", 31320018.0, 1, 0.01612479863775056, 5669),
        (119, "bbc.co.uk", "uk.co.bbc", 21106034.0, 376, 6.63197935167559e-05, 258),
    ]


def test_validation_pair_reads_one_release_and_stops_early() -> None:
    (table,) = _source()["tables"]
    (validation,) = table["validations"]
    assert validation["id"] == table["ref"] == REF
    assert validation["source_release"] == RELEASE
    direct_sql, odd_sql = validation["direct_sql"], validation["odd_sql"]
    assert f"FROM read_csv('{FILE_URL}'" in direct_sql
    assert f"SET VARIABLE commoncrawl_web_graph_release = '{RELEASE}'" in odd_sql
    # The gzip file is 2.4 GB: the scan must stop early on both sides.
    tail = "  LIMIT 20000\n)\nWHERE"
    assert direct_sql.count(tail) == odd_sql.count(tail) == 1
    assert direct_sql[direct_sql.index(tail) :] == odd_sql[odd_sql.index(tail) :]
