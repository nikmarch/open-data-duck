from __future__ import annotations

import re
from pathlib import Path

import duckdb

from odd.registry import load_registry

ROW_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


REGISTRY_PATH = Path("registry/sources.yml")
SOURCE_ID = "moi_tw.crime"
NAMESPACE = "odd.moi_tw_crime.latest"
TABLE_ID = "criminal_cases_by_agency"
TABLE_REF = f"{NAMESPACE}.{TABLE_ID}"
LICENSE_URL = "https://data.gov.tw/license"
QUERY_BASE = (
    "https://statis.moi.gov.tw/micst/webMain.aspx?sys=220&kind=21&type=1&funid=c0620101&cycle=41"
    "&outmode=12&utf=1&compmode=0&outkind=3&fldspc=0,2,4,3,9,3,14,4,22,1,25,4,34,4,40,31,"
    "&codspc0=0,2,3,2,6,1,9,1,12,1,15,17,"
)
# One query window per ROC year: 89 (2000) through 118 (2029); future windows echo only the latest month.
WINDOW_YEARS = range(89, 119)
DIMENSION_COLUMNS = ["period_label", "period_type", "year", "roc_year", "month", "through_month", "agency", "agency_en"]
OFFENCE_COLUMNS = [
    "total", "theft", "stolen_goods", "gambling", "injury", "fraud_breach_of_trust", "offences_against_liberty",
    "homicide", "negligent_driving", "offences_against_family_marriage", "public_indecency", "sexual_offences",
    "extortion", "kidnapping_for_ransom", "embezzlement", "forgery_documents_seals", "drug_offences",
    "property_damage", "obstruction_of_officials", "computer_offences", "robbery_snatching", "sedition", "usury",
    "unlawful_occupation", "forgery_securities", "public_order_offences", "pharmaceutical_affairs_act",
    "national_mobilization_act", "forestry_act", "copyright_act", "patent_act", "trademark_act",
    "public_endangerment", "desecration_graves_corpses", "defamation", "employment_service_act",
    "election_recall_act", "privacy_offences", "abandonment", "anti_corruption_act", "malfeasance_in_office",
    "smuggling_act", "military_service_offences", "counterfeiting_currency", "counterfeiting_weights_measures",
    "perjury", "false_accusation", "destroying_evidence", "harboring_offenders", "escape", "firearms_act", "other",
]
# The 53 source headers in file order: the combined period/agency label, then 總計 and 51 offence types.
SOURCE_HEADERS = [
    "刑事案件發生件數", "總計", "竊盜", "贓物", "賭博", "傷害", "詐欺背信", "妨害自由", "殺人", "駕駛過失", "妨害家庭及婚姻",
    "妨害風化", "妨害性自主罪", "恐嚇取財", "擄人勒贖", "侵占", "偽造文書印文", "違反毒品危害防制條例", "毀棄損壞", "妨害公務",
    "妨害電腦使用", "強盜搶奪", "內亂", "重利", "竊佔", "偽造有價證券", "妨害秩序", "違反藥事法", "違反國家總動員法", "違反森林法",
    "違反著作權法", "違反專利法", "違反商標法", "公共危險", "侵害墳墓屍體", "妨害名譽", "違反就業服務法", "違反選罷法", "妨害秘密",
    "遺棄", "違反貪污治罪條例", "瀆職", "懲治走私條例", "妨害兵役", "偽造貨幣", "偽造度量衡", "偽證", "誣告", "湮滅證據", "藏匿頂替",
    "脫逃", "違反槍砲彈藥刀械管制條例", "其他",
]
AGENCIES_ZH = [
    "機關別總計", "新北市", "臺北市", "桃園市", "臺中市", "臺南市", "高雄市", "宜蘭縣", "新竹縣", "苗栗縣", "彰化縣", "南投縣",
    "雲林縣", "嘉義縣", "屏東縣", "臺東縣", "花蓮縣", "澎湖縣", "基隆市", "新竹市", "嘉義市", "金門縣", "連江縣", "署所屬機關",
]
BLOCKED_TOKENS = {
    "attach", "detach", "load", "install", "create", "drop", "alter", "insert", "update", "delete",
    "copy", "export", "import", "call", "pragma", "set", "reset", "vacuum", "checkpoint",
    "getvariable", "current_setting", "duckdb_settings", "duckdb_secrets",
}


def _source() -> dict:
    registry = load_registry(REGISTRY_PATH)
    return next(source for source in registry["sources"] if source["id"] == SOURCE_ID)


def _table() -> dict:
    [table] = _source()["tables"]
    return table


def _window_url(roc_year: int) -> str:
    return f"{QUERY_BASE}&ym={roc_year}00&ymt={roc_year}12"


def _discovery_row() -> tuple:
    discover_sql = _source()["discovery"]["discover_sql"]
    [row] = duckdb.connect().execute(discover_sql.rstrip().rstrip(";")).fetchall()
    return row


def _local_facade_sql(csv_dir: Path) -> str:
    """Point every per-year window URL at a local file named after its ROC year."""
    path = _discovery_row()[2]
    for roc_year in WINDOW_YEARS:
        url = f"'{_window_url(roc_year)}'"
        assert url in path, roc_year
        # Keep the ym= marker in the local name: the facade reads the window year back from filename.
        path = path.replace(url, f"'{csv_dir / f'ym={roc_year}00&ymt={roc_year}12.csv'}'")
    return path


def _window_csv(rows: list[tuple[str, str, list]]) -> bytes:
    body = "\ufeff" + ",".join(f'"{header}"' for header in SOURCE_HEADERS) + "\r\n"
    for period, agency, values in rows:
        assert len(values) == 52, (period, agency, len(values))
        body += f'"{period}/ {agency}",' + ",".join(str(value) for value in values) + "\r\n"
    return (body + "\r\n").encode("utf-8")


def _values(total: int, **named: int) -> list:
    """52 source cells: 總計 then 51 offence columns, '-' for zero, named columns filled by English name."""
    values: list = ["-"] * 52
    values[0] = total
    for column, value in named.items():
        values[OFFENCE_COLUMNS.index(column)] = value
    return values


def test_moi_tw_crime_is_a_keyless_ogdl_csv_source() -> None:
    source = _source()

    assert source["status"] == "candidate"
    assert source["source_type"] == "other"
    assert source["authority"].startswith("Ministry of the Interior, Department of Statistics (內政部統計處), Taiwan")
    for publisher in ("National Police Agency", "statis.moi.gov.tw", "c0620101", "data.gov.tw (dataset 9603)"):
        assert publisher in source["authority"], publisher
    # Same Open Government Data License v1 already accepted for moi_lvr.sales and cec_tw.elections.
    assert source["license_url"] == LICENSE_URL
    assert source["attribution"].startswith("內政部統計處 (Ministry of the Interior, Department of Statistics, Taiwan)")
    assert "data.gov.tw dataset 9603" in source["attribution"]
    assert "Open Government Data License, version 1.0" in source["attribution"]
    assert LICENSE_URL in source["attribution"]
    assert "Changes:" in source["attribution"]
    assert source["requirements"] == {"duckdb_extensions": ["httpfs"]}
    assert "auth" not in source
    assert source["release"]["latest"]["url"].startswith(QUERY_BASE)
    assert "ym=11500&ymt=11512" in source["release"]["latest"]["url"]
    assert source["discovery"]["namespace"] == NAMESPACE
    assert [table["id"] for table in source["tables"]] == [TABLE_ID]
    for legacy_field in ("duckdb", "description", "homepage", "ai", "tags", "topics"):
        assert legacy_field not in source


def test_moi_tw_crime_does_not_collide_with_sibling_taiwan_sources() -> None:
    registry = load_registry(REGISTRY_PATH)
    siblings = [source for source in registry["sources"] if source["id"].endswith("_tw.crime") or source["id"].startswith(("moi_", "cec_tw.", "mof_tw."))]
    siblings = [source for source in siblings if source["id"] != SOURCE_ID]

    assert {source["id"] for source in siblings} >= {"moi_lvr.sales", "cec_tw.elections", "mof_tw.trade"}
    for sibling in siblings:
        assert sibling["discovery"]["namespace"] != NAMESPACE
        assert TABLE_REF not in {table.get("ref") for table in sibling["tables"]}


def test_moi_tw_crime_table_is_table_first() -> None:
    table = _table()

    assert table["ref"] == TABLE_REF
    assert list(table["columns_hint"]) == DIMENSION_COLUMNS + OFFENCE_COLUMNS
    assert len(OFFENCE_COLUMNS) == 52
    assert table["rows_estimate"] > 0
    assert table["rows_basis"] == "full"
    assert ROW_DATE.fullmatch(table["rows_as_of"])
    assert "349 periods x 24 agencies" in table["description"]
    assert table["ask_for"]
    assert any("period_type" in item for item in table["ask_for"])
    warnings = "\n".join(table["warnings"])
    assert "Smoke sample on 2026-12-23" in warnings
    assert "Reader:" in warnings
    assert "republishes the whole series in place" in warnings
    assert "https://data.gov.tw/dataset/9603" in warnings
    # Every offence hint quotes its Chinese source header so users can trace the rename.
    for column, header in zip(OFFENCE_COLUMNS[1:], SOURCE_HEADERS[2:]):
        assert f"source column {header}" in table["columns_hint"][column], column
    assert "總計" in table["columns_hint"]["total"]


def test_moi_tw_crime_warns_about_mixed_period_grains_and_the_fraud_break() -> None:
    table = _table()
    warnings = "\n".join(table["warnings"])

    assert "Three period grains share one table" in warnings
    assert "Filter period_type before summing" in warnings
    assert "'署所屬機關'" in warnings and "not a geography" in warnings
    assert "fraud and breach of trust" in warnings and "199,640 in 2025" in warnings
    assert "ROC calendar" in warnings
    assert "'-' coalesced to 0" in warnings
    assert "30 per-year windows" in warnings
    assert "exceeds DuckDB's default HTTP timeout" in warnings
    assert "datagovmy.crime" in warnings and "moi_lvr.sales" in warnings
    assert "'year_to_date'" in table["columns_hint"]["period_type"]
    assert "Always filter on exactly one value" in table["columns_hint"]["period_type"]
    for agency in AGENCIES_ZH:
        assert agency in table["columns_hint"]["agency"], agency
    assert "89 = 2000" in table["columns_hint"]["roc_year"]


def test_moi_tw_crime_validation_pair_matches_its_table() -> None:
    table = _table()
    [validation] = table["validations"]

    assert validation["id"] == TABLE_REF
    assert validation["release"] == "latest"
    assert validation["source_release_floats"] is True
    assert validation["compare"] == "exact"
    assert validation["order_by"] == ["period_label", "agency"]
    assert validation["limit"] == 10
    assert validation["direct_sql"].startswith("LOAD httpfs;")
    # The control query reads one narrow window (2024 annual + 2025 Jan-Oct) rather than the full history.
    assert f"read_csv('{QUERY_BASE}&ym=11300&ymt=11410', header = true, all_varchar = true)" in validation["direct_sql"]
    assert 'split_part("刑事案件發生件數", \'/ \', 1) AS period_label' in validation["direct_sql"]
    for header in ("總計", "竊盜", "詐欺背信", "殺人", "違反毒品危害防制條例"):
        assert f'TRY_CAST("{header}" AS BIGINT)' in validation["direct_sql"], header
    assert f"FROM {TABLE_REF}" in validation["odd_sql"]
    assert "read_csv" not in validation["odd_sql"]
    assert "httpfs" not in validation["odd_sql"]
    for sql_field in ("direct_sql", "odd_sql"):
        sql = validation[sql_field]
        assert "113年" in sql and "114年 10月" in sql
        assert "機關別總計" in sql and "臺北市" in sql
        assert "ORDER BY period_label, agency" in sql
        assert sql.rstrip().endswith("LIMIT 10;")


def test_moi_tw_crime_discovery_is_safe_source_controlled_sql() -> None:
    discover_sql = _source()["discovery"]["discover_sql"]

    assert not set(re.findall(r"[A-Za-z0-9_]+", discover_sql.lower())) & BLOCKED_TOKENS
    assert discover_sql.count(";") == 1

    name, reader, path = _discovery_row()
    assert name == TABLE_ID
    assert reader == "sql"
    assert ";" not in path
    assert not set(re.findall(r"[A-Za-z0-9_]+", path.lower())) & BLOCKED_TOKENS
    assert path.count("read_csv(") == 1
    assert "header = true, filename = true, columns = {" in path
    # One window per ROC year 89-118, each a whole calendar year (ym=YY00 to ymt=YY12).
    for roc_year in WINDOW_YEARS:
        assert path.count(f"'{_window_url(roc_year)}'") == 1, roc_year
    assert path.count("ym=") == len(WINDOW_YEARS) + 1  # +1 for the filename regexp
    assert "WHERE roc_year = window_roc_year" in path
    assert "'period_agency': 'VARCHAR'" in path
    for column in OFFENCE_COLUMNS:
        assert f"'{column}': 'VARCHAR'" in path, column
        assert f"coalesce(TRY_CAST({column} AS BIGINT), 0) AS {column}" in path, column
    assert "roc_year + 1911 AS year" in path
    assert "WHEN '機關別總計' THEN 'Taiwan total'" in path
    assert "WHEN '署所屬機關' THEN 'NPA-affiliated agencies'" in path
    assert path.count(" THEN ") == len(AGENCIES_ZH) + 2  # agencies + the two period_type branches


def test_moi_tw_crime_facade_splits_labels_and_types_the_wide_csv(tmp_path: Path) -> None:
    # 2024 window: annual + one month, Taiwan total and Taipei.
    (tmp_path / "ym=11300&ymt=11312.csv").write_bytes(_window_csv([
        ("113年", "機關別總計", _values(399926, theft=52262, fraud_breach_of_trust=120081, homicide=217, drug_offences=36364, other=17502)),
        ("113年", "臺北市", _values(48250, theft=5250, fraud_breach_of_trust=11210, homicide=30, drug_offences=3464)),
        ("113年 10月", "臺北市", _values(4000, theft=500)),
    ]))
    # 2026 window: a month and the year-to-date row.
    (tmp_path / "ym=11500&ymt=11512.csv").write_bytes(_window_csv([
        ("115年 10月", "署所屬機關", _values(589, theft=83, negligent_driving=115)),
        ("115年 (1~10月)", "機關別總計", _values(505839, fraud_breach_of_trust=150000)),
    ]))
    # Future windows echo the latest month again; the facade must drop the echoed rows.
    for roc_year in WINDOW_YEARS:
        target = tmp_path / f"ym={roc_year}00&ymt={roc_year}12.csv"
        if not target.exists():
            target.write_bytes(_window_csv([
                ("115年 10月", "署所屬機關", _values(589, theft=83, negligent_driving=115)),
                ("115年 (10~10月)", "署所屬機關", _values(589, theft=83, negligent_driving=115)),
            ]))

    result = duckdb.connect().execute(
        f"SELECT * FROM ({_local_facade_sql(tmp_path)}) ORDER BY year, period_type, month NULLS FIRST, agency"
    )

    assert [d[0] for d in result.description] == DIMENSION_COLUMNS + OFFENCE_COLUMNS
    assert [d[1] for d in result.description][:9] == ["VARCHAR", "VARCHAR", "INTEGER", "INTEGER", "INTEGER", "INTEGER", "VARCHAR", "VARCHAR", "BIGINT"]
    assert set(d[1] for d in result.description[8:]) == {"BIGINT"}
    rows = result.fetchall()
    dimensions = [row[:8] for row in rows]
    assert dimensions == [
        ("113年 10月", "month", 2024, 113, 10, None, "臺北市", "Taipei City"),
        ("113年", "year", 2024, 113, None, None, "機關別總計", "Taiwan total"),
        ("113年", "year", 2024, 113, None, None, "臺北市", "Taipei City"),
        ("115年 10月", "month", 2026, 115, 10, None, "署所屬機關", "NPA-affiliated agencies"),
        ("115年 (1~10月)", "year_to_date", 2026, 115, None, 10, "機關別總計", "Taiwan total"),
    ]
    by_key = {(row[0], row[6]): dict(zip(OFFENCE_COLUMNS, row[8:])) for row in rows}
    taiwan_2024 = by_key[("113年", "機關別總計")]
    assert (taiwan_2024["total"], taiwan_2024["theft"], taiwan_2024["fraud_breach_of_trust"], taiwan_2024["homicide"], taiwan_2024["drug_offences"], taiwan_2024["other"]) == (399926, 52262, 120081, 217, 36364, 17502)
    assert taiwan_2024["sedition"] == 0  # '-' reads as 0, not NULL
    npa_2026_10 = by_key[("115年 10月", "署所屬機關")]
    assert (npa_2026_10["total"], npa_2026_10["theft"], npa_2026_10["negligent_driving"]) == (589, 83, 115)
    assert by_key[("115年 (1~10月)", "機關別總計")]["fraud_breach_of_trust"] == 150000
    assert all(value is not None for row in rows for value in row[8:])
