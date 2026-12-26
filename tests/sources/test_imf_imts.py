from __future__ import annotations

import json
from pathlib import Path

import duckdb

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "imf.imts"
TABLE_REF = "odd.imf.latest.imts"
URL = (
    "https://api.imf.org/external/sdmx/3.0/data/dataflow/IMF.STA/IMTS/1.0.0/"
    "USA.XG_FOB_USD+MG_CIF_USD.CHN.M"
    "?c%5BTIME_PERIOD%5D=ge:2025-M01%2Ble:2025-M03&attributes=none&measures=all"
)
COLUMNS = ["country", "indicator", "counterpart_country", "frequency", "time_period", "obs_value"]


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _facade_sql() -> str:
    ((name, reader, path),) = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert (name, reader) == ("imts", "sql")
    return path


def _dimension(dimension_id: str, codes: list[str]) -> dict:
    return {"id": dimension_id, "values": [{"id": code} for code in codes]}


def test_imf_imts_reads_one_key_bounded_slice() -> None:
    """The licence was accepted for small, key-bounded reads only."""
    source = _source()
    assert source["status"] == "candidate"
    assert source["license_url"] == "https://www.imf.org/external/terms.htm"
    assert [table["ref"] for table in source["tables"]] == [TABLE_REF]
    assert source["release"]["latest"]["url"] == URL
    assert _facade_sql().count("https://") == 1
    assert f"read_json('{URL}'" in _facade_sql()


def test_imf_imts_facade_decodes_sdmx_json(tmp_path: Path) -> None:
    payload = {
        "meta": {},
        "data": {
            "dataSets": [
                {
                    "series": {
                        "0:1:0:0": {"observations": {"0": ["10"], "2": ["12.5"]}},
                        "1:0:1:0": {"observations": {"1": ["-7"]}},
                        # The API lists series that have no value in the period.
                        "1:1:1:0": {},
                    }
                }
            ],
            "structures": [
                {
                    "dimensions": {
                        "series": [
                            _dimension("COUNTRY", ["USA", "DEU"]),
                            _dimension("INDICATOR", ["MG_CIF_USD", "XG_FOB_USD"]),
                            _dimension("COUNTERPART_COUNTRY", ["CHN", "FRA"]),
                            _dimension("FREQUENCY", ["M"]),
                        ],
                        "observation": [
                            {
                                "id": "TIME_PERIOD",
                                "values": [{"value": "2025-M01"}, {"value": "2025-M02"}, {"value": "2025-M03"}],
                            }
                        ],
                    }
                }
            ],
        },
    }
    sample = tmp_path / "imts.json"
    sample.write_text(json.dumps(payload))

    relation = duckdb.connect().sql(_facade_sql().replace(URL, str(sample)))
    assert relation.columns == COLUMNS == list(_source()["tables"][0]["columns_hint"])
    assert sorted(relation.fetchall()) == [
        ("DEU", "MG_CIF_USD", "FRA", "M", "2025-M02", -7.0),
        ("USA", "XG_FOB_USD", "CHN", "M", "2025-M01", 10.0),
        ("USA", "XG_FOB_USD", "CHN", "M", "2025-M03", 12.5),
    ]


def test_imf_imts_validation_pair_uses_the_facade_query() -> None:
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


def test_every_imf_imts_table_carries_the_licence_conditions() -> None:
    """The licence was accepted on condition that each table has these warnings and the attribution."""
    source = _source()
    assert "Source: International Monetary Fund, International Trade in Goods" in source["attribution"]
    for table in source["tables"]:
        warnings = "\n".join(table["warnings"])
        assert "copyright@imf.org" in warnings
        assert "commercial reuse" in warnings
        assert "forbids automated bulk download without permission" in warnings
        assert "Credit the IMF" in warnings
