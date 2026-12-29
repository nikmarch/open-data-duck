from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

from odd.registry import load_registry


API_URL = "https://data.weather.gov.hk/weatherAPI/opendata/opendata.php?dataType={}&rformat=csv&station=HKO"
DATA_TYPES = {
    "daily_max_temperature_hko": "CLMMAXT",
    "daily_mean_temperature_hko": "CLMTEMP",
    "daily_min_temperature_hko": "CLMMINT",
}
# Upstream layout: BOM, two title lines, bilingual header, days, legend.
SAMPLE = (
    '\ufeff"\ufeff日最高氣溫(攝氏度) - 天文台"\n'
    '"Daily Maximum Temperature (°C) at the Hong Kong Observatory"\n'
    '年/Year,月/Month,日/Day,數值/Value,"數據完整性/data Completeness"\n'
    "1884,3,1,***,\n"
    "1900,2,28,18.4,C\n"
    "1900,2,29,***,\n"
    "2026,11,30,25.2,#\n"
    '"*** 沒有數據/unavailable"\n'
    '"# 數據不完整/data incomplete"\n'
    '"C 數據完整/data Complete"\n'
)


def _source() -> dict:
    registry = load_registry(Path("registry/sources.yml"))
    return next(source for source in registry["sources"] if source["id"] == "hko.climate.daily-temperature")


def _reader_sql() -> dict[str, str]:
    rows = duckdb.connect().execute(_source()["discovery"]["discover_sql"]).fetchall()
    assert all(row[1] == "sql" for row in rows)
    return {row[0]: row[2] for row in rows}


def test_source_uses_the_terms_hko_confirmed() -> None:
    source = _source()
    # HKO confirmed on #1115 that the DATA.GOV.HK terms govern these files, not the HKO website notice.
    assert source["license_url"] == "https://data.gov.hk/en/terms-and-conditions"
    assert "Hong Kong Observatory" in source["attribution"]
    assert "DATA.GOV.HK" in source["attribution"]


def test_every_table_reads_its_own_data_type() -> None:
    readers = _reader_sql()
    assert list(readers) == [table["id"] for table in _source()["tables"]] == list(DATA_TYPES)
    for table in _source()["tables"]:
        url = API_URL.format(DATA_TYPES[table["id"]])
        assert url in readers[table["id"]]
        assert url in table["validations"][0]["direct_sql"]


@pytest.mark.parametrize("table_id", DATA_TYPES)
def test_reader_keeps_real_days_and_drops_legend_and_impossible_dates(table_id: str, tmp_path: Path) -> None:
    sample = tmp_path / "sample.csv"
    sample.write_text(SAMPLE, encoding="utf-8")
    sql = _reader_sql()[table_id].replace(API_URL.format(DATA_TYPES[table_id]), str(sample))
    result = duckdb.connect().execute(f"SELECT * FROM ({sql}) ORDER BY date")

    table = next(table for table in _source()["tables"] if table["id"] == table_id)
    assert [column[0] for column in result.description] == list(table["columns_hint"])
    assert result.fetchall() == [
        (date(1884, 3, 1), None, None),
        (date(1900, 2, 28), 18.4, "C"),
        (date(2026, 11, 30), 25.2, "#"),
    ]
