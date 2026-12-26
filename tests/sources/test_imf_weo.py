from __future__ import annotations

import datetime
import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "imf.weo"
TABLE_REF = "odd.imf_weo.latest.headline_indicators"
COUNTRIES = "USA+CHN+DEU+IND+JPN+G001"
INDICATORS = "NGDP_RPCH+NGDPD+NGDPDPC+PPPGDP+PCPIPCH+LUR+GGXWDG_NGDP+GGXCNL_NGDP+BCA_NGDPD+LP"
URL = (
    "https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.RES/WEO/%2B/"
    f"{COUNTRIES}.{INDICATORS}.A"
    "?c%5BTIME_PERIOD%5D=ge:2020-01-01&attributes=all&measures=all"
)


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_sql() -> str:
    ((name, reader, path),) = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("headline_indicators", "sql")
    return path


def _dimension(dimension_id: str, codes: list[str]) -> dict:
    return {"id": dimension_id, "values": [{"id": code} for code in codes]}


def test_imf_weo_reads_one_key_bounded_slice() -> None:
    """The licence was accepted for small, key-bounded reads only."""
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.imf.org/external/terms.htm"
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]
    assert source["release"]["latest"]["url"] == URL
    assert _facade_sql().count("https://") == 1
    assert f"read_json('{URL}'" in _facade_sql()


def test_imf_weo_hints_name_every_requested_code() -> None:
    hints = _source()["tables"][0]["columns_hint"]
    for code in COUNTRIES.split("+"):
        assert code in hints["country"]
    for code in INDICATORS.split("+"):
        assert f"{code} " in hints["indicator"]


def test_imf_weo_facade_decodes_sdmx_json(tmp_path: Path) -> None:
    payload = {
        "meta": {},
        "data": {
            "dataSets": [
                {
                    # Values are in the order of structures[0].attributes.dataSet.
                    "attributes": [None, ["IMF"], ["2026-10-13T02:00:00Z"]],
                    "series": {
                        "0:1:0": {"attributes": [0], "observations": {"0": ["2.5"], "2": ["-1"]}},
                        "1:0:0": {"attributes": [0], "observations": {"1": ["30861300000000"]}},
                        "1:1:0": {},
                    },
                }
            ],
            "structures": [
                {
                    "dimensions": {
                        "series": [
                            _dimension("COUNTRY", ["CHN", "USA"]),
                            _dimension("INDICATOR", ["NGDPD", "NGDP_RPCH"]),
                            _dimension("FREQUENCY", ["A"]),
                        ],
                        "observation": [
                            {"id": "TIME_PERIOD", "values": [{"value": "2025"}, {"value": "2026"}, {"value": "2027"}]}
                        ],
                    },
                    "attributes": {"dataSet": [{"id": "DOI"}, {"id": "PUBLISHER"}, {"id": "PUBLICATION_DATE"}]},
                }
            ],
        },
    }
    sample = tmp_path / "weo.json"
    sample.write_text(json.dumps(payload))

    relation = duckdb.connect().sql(_facade_sql().replace(URL, str(sample)))
    assert relation.columns == list(_source()["tables"][0]["columns_hint"])
    published = datetime.date(2026, 10, 13)
    assert sorted(relation.fetchall()) == [
        ("CHN", "NGDP_RPCH", 2025, 2.5, published),
        ("CHN", "NGDP_RPCH", 2027, -1.0, published),
        ("USA", "NGDPD", 2026, 30861300000000.0, published),
    ]


def test_imf_weo_validation_pair_uses_the_facade_query() -> None:
    (validation,) = _source()["tables"][0]["validations"]
    assert validation["id"] == TABLE_REF
    assert validation["compare"] == "exact"
    assert " ".join(_facade_sql().split()) in " ".join(validation["direct_sql"].split())
    assert f"FROM {TABLE_REF}\n" in validation["odd_sql"]
    # api.imf.org answers HEAD with 404: the direct control sets force_download, the facade
    # gets it from discovery.force_download and the caller never SETs anything (#1434).
    assert _source()["discovery"]["force_download"] is True
    assert "SET force_download = true;" in validation["direct_sql"]
    assert "force_download" not in validation["odd_sql"]


def test_every_imf_weo_table_carries_the_licence_conditions() -> None:
    """The licence was accepted on condition that each table has these warnings and the attribution."""
    source = _source()
    assert "Source: International Monetary Fund, World Economic Outlook" in source["attribution"]
    for table in source["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "copyright@imf.org" in warnings
        assert "commercial reuse" in warnings
        assert "forbids automated bulk download without permission" in warnings
        assert "Credit the IMF" in warnings


def test_imf_weo_warns_that_projections_are_not_flagged() -> None:
    warnings = "\n".join(_source()["tables"][0]["warnings"])
    assert "Actual values and projections are in the same column" in warnings
