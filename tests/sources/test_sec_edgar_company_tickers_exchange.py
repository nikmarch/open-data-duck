from __future__ import annotations

from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def test_sec_edgar_company_tickers_exchange_stays_blocked_until_user_agent_reader_setup_exists() -> None:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "sec.edgar.company-tickers-exchange")
    table = source["tables"][0]
    metadata = "\n".join(
        [
            source["name"],
            source["authority"],
            source["attribution"],
            table["description"],
            "\n".join(table.get("ask_for", [])),
            "\n".join(table.get("warnings", [])),
            "\n".join(table.get("columns_hint", {}).values()),
        ]
    ).casefold()

    assert source["status"] == "connector-blocked"
    assert source["source_type"] == "other"
    assert source["authority"] == "U.S. Securities and Exchange Commission EDGAR"
    assert source["license_url"] == "https://www.sec.gov/privacy.htm"
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "duckdb" not in source
    assert "description" not in source
    assert "homepage" not in source
    assert "ai" not in source
    assert "discovery" not in source
    assert "release" not in source
    assert table["id"] == "company_tickers_exchange"
    assert "ref" not in table
    assert "validations" not in table
    assert set(table["columns_hint"]) == {"cik", "name", "ticker", "exchange"}
    for fragment in [
        "company tickers exchange json",
        "user-agent",
        "array-of-arrays",
        "cik",
        "ticker",
        "exchange",
        "no `odd.*` facade",
    ]:
        assert fragment in metadata
