from __future__ import annotations

import html
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from odd.registry_model import Source, load_sources, _mapping_list
from odd.source_coverage import is_fixture
from odd.source_map import country_total, geography_label, place_keys, render_place_options, render_source_map

SITE_URL = "https://nikmarch.github.io/open-data-duck/"
SITE_IMAGE = f"{SITE_URL}assets/brand/odd-wordmark.svg"


def render_source_sql(source: Source, *, validation: bool = False, include_install: bool = True) -> str:
    validation_pair = _first_validation_pair(source)
    if validation_pair is None:
        raise ValueError(f"{source.id} has no table validation pair")
    if validation:
        return _render_validation_pair_sql(source, validation_pair)
    odd_sql = validation_pair.get("odd_sql")
    if not isinstance(odd_sql, str) or not odd_sql.strip():
        raise ValueError(f"{source.id} has no validation odd_sql")
    return odd_sql.strip() + "\n"


def _first_validation_pair(source: Source) -> dict[str, Any] | None:
    for table in source.tables:
        for validation in _mapping_list(table.get("validations")):
            if isinstance(validation.get("direct_sql"), str) and isinstance(validation.get("odd_sql"), str):
                return validation
    return None


def _render_auth_text(auth: dict[str, Any]) -> list[str]:
    if not auth:
        return []
    lines = [f"Auth: {auth.get('type', 'custom')}"]
    if auth.get("required"):
        lines.append("Auth required: yes")
    setting = auth.get("duckdb_setting")
    env_var = auth.get("env_var")
    if setting:
        lines.append(f"DuckDB setting: SET {setting} = '<secret>';")
    if env_var:
        lines.append(f"Environment variable: {env_var}")
    if auth.get("url"):
        lines.append(f"Key URL: {auth['url']}")
    if auth.get("custom_user_agent"):
        lines.append(f"Suggested user agent: {auth['custom_user_agent']}")
    return lines


def _render_auth_markdown(auth: dict[str, Any]) -> list[str]:
    if not auth:
        return []
    lines = [f"- Auth: `{auth.get('type', 'custom')}`"]
    if auth.get("required"):
        lines.append("- Auth required: `true`")
    setting = auth.get("duckdb_setting")
    env_var = auth.get("env_var")
    if setting:
        lines.append(f"- Secret setup: `SET {setting} = '<secret>';`")
    if env_var:
        lines.append(f"- Environment variable fallback: `{env_var}`")
    if auth.get("url"):
        lines.append(f"- Key URL: {auth['url']}")
    if auth.get("custom_user_agent"):
        lines.append(f"- Suggested user agent: `{auth['custom_user_agent']}`")
    return lines


def _render_validation_pair_sql(source: Source, validation_pair: dict[str, Any]) -> str:
    validation_id = str(validation_pair.get("id", source.id))
    metadata_lines = "".join(f"-- {line}\n" for line in _validation_metadata_lines(validation_pair))
    return (
        f"-- direct DuckDB control for {validation_id}\n"
        f"{metadata_lines}"
        f"{str(validation_pair['direct_sql']).strip()}\n\n"
        f"-- ODD facade example for {validation_id}\n"
        f"{metadata_lines}"
        f"{str(validation_pair['odd_sql']).strip()}\n"
    )


def _validation_metadata_lines(validation: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    release = validation.get("release")
    if isinstance(release, str) and release.strip():
        lines.append(f"release: {release}")
    source_release = validation.get("source_release")
    if isinstance(source_release, str) and source_release.strip():
        lines.append(f"source_release: {source_release}")
    elif validation.get("source_release_floats") is True:
        lines.append("source_release: intentionally floating")
    return lines


def render_index_text(sources: list[Source]) -> str:
    lines = ["Open Data Duck source index", "===========================", ""]
    for source_type in sorted({source.source_type for source in sources}):
        group = [source for source in sources if source.source_type == source_type]
        lines.append(f"{source_type} ({len(group)})")
        lines.append("-" * (len(source_type) + len(str(len(group))) + 3))
        for source in group:
            queryable = "queryable" if source.queryable else "metadata-only"
            lines.append(f"- {source.id} — {source.name} ({source.status}, {queryable})")
            for table in source.tables:
                ref = f" ({table['ref']})" if table.get("ref") else ""
                lines.append(f"  - {table.get('id')}{ref}: {table.get('description')}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_source_detail(source: Source) -> str:
    lines = [source.name, "=" * len(source.name), ""]
    fields = [
        ("ID", source.id),
        ("Status", source.status),
        ("Queryable", "yes" if source.queryable else "no"),
        ("Type", source.source_type),
        ("Categories", ", ".join(source.categories)),
        ("Geography", geography_label(source)),
        ("Authority", source.authority),
        ("License", source.license_url),
        ("Attribution", source.attribution),
    ]
    for label, value in fields:
        if value:
            lines.append(f"{label}: {value}")
    extensions = source.requirements.get("duckdb_extensions", [])
    if extensions:
        lines.append(f"DuckDB extensions: {_inline_value(extensions)}")
    lines.extend(_render_auth_text(source.auth))
    if source.discovery:
        lines.append(f"Discovery namespace: {source.discovery.get('namespace', '')}")
    if source.tables:
        lines.extend(("", "Tables:"))
        for table in source.tables:
            ref = f" ({table['ref']})" if table.get("ref") else ""
            lines.append(f"- {table.get('id')}{ref}: {table.get('description')}")
            if rows := format_row_estimate(table):
                lines.append(f"  Rows: {rows}")
            if table.get("ask_for"):
                lines.append(f"  Ask for: {_inline_value(table['ask_for'])}")
            if table.get("warnings"):
                lines.append(f"  Warnings: {_inline_value(table['warnings'])}")
            if table.get("columns_hint"):
                lines.append(f"  Columns: {_inline_mapping(table['columns_hint'])}")
            if table.get("schema_org"):
                lines.append(f"  Schema.org: {_schema_org_summary(table['schema_org'])}")
            if table.get("ai_capabilities"):
                lines.extend(_render_ai_capabilities_text(table["ai_capabilities"], indent="  "))
            for validation in _mapping_list(table.get("validations")):
                lines.append(f"  Validation: {validation.get('id')}")
                for metadata_line in _validation_metadata_lines(validation):
                    lines.append(f"  {metadata_line}")
                odd_sql = validation.get("odd_sql")
                if isinstance(odd_sql, str) and odd_sql.strip():
                    lines.append("  ODD SQL:")
                    lines.extend(f"    {line}" for line in odd_sql.strip().splitlines())
    return "\n".join(lines).rstrip() + "\n"


def render_index_markdown(sources: list[Source]) -> str:
    lines = [
        '<p align="center">',
        '  <img src="assets/brand/odd-wordmark.svg" alt="Open Data Duck" width="360">',
        "</p>",
        "",
        "# Open Data Duck source index",
        "",
        "Table-first catalog of public data sources with legal metadata and executable ODD-vs-direct validation pairs.",
        "",
    ]
    for source_type in sorted({source.source_type for source in sources}):
        lines.extend((f"## {source_type}", ""))
        for source in [source for source in sources if source.source_type == source_type]:
            lines.extend((f"### `{source.id}` — {source.name}", ""))
            lines.append(f"- Status: `{source.status}`")
            lines.append(f"- Queryable facade: `{'yes' if source.queryable else 'no'}`")
            lines.append(f"- Authority: {source.authority}")
            lines.append(f"- License: {source.license_url}")
            extensions = source.requirements.get("duckdb_extensions", [])
            if extensions:
                lines.append(f"- DuckDB extensions: {_inline_value(extensions)}")
            lines.extend(_render_auth_markdown(source.auth))
            if source.discovery:
                lines.append(f"- Discovery namespace: `{source.discovery.get('namespace')}`")
            if source.tables:
                lines.append("- Tables:")
                for table in source.tables:
                    ref = f" (`{table['ref']}`)" if table.get("ref") else ""
                    lines.append(f"  - `{table.get('id')}`{ref}: {table.get('description')}")
                    if rows := format_row_estimate(table):
                        lines.append(f"    - Rows: {rows}")
                    if table.get("ask_for"):
                        lines.append(f"    - Ask for: {_inline_value(table['ask_for'])}")
                    if table.get("warnings"):
                        lines.append(f"    - Warnings: {_inline_value(table['warnings'])}")
                    if table.get("columns_hint"):
                        lines.append(f"    - Columns: {_inline_mapping(table['columns_hint'])}")
                    if table.get("schema_org"):
                        lines.append(f"    - Schema.org: {_schema_org_summary(table['schema_org'])}")
                    if table.get("ai_capabilities"):
                        lines.extend(_render_ai_capabilities_markdown(table["ai_capabilities"], indent="    "))
                    for validation in _mapping_list(table.get("validations")):
                        lines.append(f"    - Validation: `{validation.get('id')}`")
                        for metadata_line in _validation_metadata_lines(validation):
                            key, _, value = metadata_line.partition(": ")
                            lines.append(f"      - {key}: `{value}`")
                        odd_sql = validation.get("odd_sql")
                        if isinstance(odd_sql, str) and odd_sql.strip():
                            lines.append("      ```")
                            lines.extend(f"      {line}" for line in odd_sql.strip().splitlines())
                            lines.append("      ```")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_index_json(sources: list[Source], *, include_sql: bool = False) -> str:
    payload = {"name": "Open Data Duck source index", "source_count": len(sources), "sources": [source.to_ai_dict(include_sql=include_sql) for source in sources]}
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def render_ai_catalog_json(sources: list[Source]) -> str:
    payload = {
        "@context": {
            "schema": "https://schema.org/",
            "odd": "https://nikmarch.github.io/open-data-duck/vocab#",
        },
        "@type": "DataCatalog",
        "name": "Open Data Duck AI capability catalog",
        "description": "Schema.org Dataset metadata plus ODD analytics capabilities for source-led exploration.",
        "dataset": [_source_dataset(source) for source in sources],
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _source_dataset(source: Source) -> dict[str, Any]:
    return _compact(
        {
            "@type": "Dataset",
            "@id": f"odd:source:{source.id}",
            "identifier": source.id,
            "name": source.name,
            "additionalType": source.source_type,
            "creativeWorkStatus": source.status,
            "creator": {"@type": "Organization", "name": source.authority},
            "publisher": {"@type": "Organization", "name": source.authority},
            "license": source.license_url,
            "citation": source.attribution,
            "odd:auth": source.auth,
            "hasPart": [_table_dataset(source, table) for table in source.tables],
        }
    )


def _table_dataset(source: Source, table: dict[str, Any]) -> dict[str, Any]:
    schema_org = dict(table.get("schema_org", {})) if isinstance(table.get("schema_org"), dict) else {}
    capabilities = dict(table.get("ai_capabilities", {})) if isinstance(table.get("ai_capabilities"), dict) else {}
    table_identifier = str(table.get("ref") or f"{source.id}#{table.get('id')}")
    dataset = _compact(
        {
            "@type": schema_org.pop("@type", "Dataset"),
            "@id": table_identifier,
            "identifier": table_identifier,
            "name": str(table.get("id", "")),
            "description": table.get("description"),
            "isPartOf": f"odd:source:{source.id}",
            "license": source.license_url,
            "citation": source.attribution,
            "distribution": schema_org.pop(
                "distribution",
                {"@type": "DataDownload", "encodingFormat": "application/sql", "contentUrl": table.get("ref")}
                if table.get("ref")
                else None,
            ),
        }
    )
    dataset.update(schema_org)
    if capabilities:
        dataset["odd:aiCapabilities"] = capabilities
    return dataset


def _compact(value: dict[str, Any]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if item not in (None, [], {})}


def _main_page_demo_sql() -> str:
    path = Path(__file__).resolve().parents[1] / "site" / "assets" / "demo" / "main-page.sql"
    return path.read_text(encoding="utf-8").strip()


def _property_risk_example_sql() -> str:
    path = Path(__file__).resolve().parents[1] / "site" / "assets" / "demo" / "property-risk-example.sql"
    return path.read_text(encoding="utf-8").strip()


_BY_NAME_EXAMPLE_SQL = """-- Without Open Data Duck:
--   SELECT count(*)
--   FROM 'https://www2.census.gov/.../co-est2025-alldata.csv';
--   CSV Error on Line: 1838 ... This file is not utf-8 encoded.

-- With Open Data Duck:
INSTALL open_data_duck FROM community;
LOAD open_data_duck;
ATTACH ':memory:' AS odd (TYPE open_data_duck);

SELECT CTYNAME AS county, STNAME AS state,
       POPESTIMATE2025 - ESTIMATESBASE2020 AS change
FROM odd.census_popest.v2025.county_totals
WHERE SUMLEV = '050'
ORDER BY change DESC
LIMIT 3;

-- Harris County    Texas    314618
-- Maricopa County  Arizona  264256
-- Collin County    Texas    230978"""


def published_sources(sources: list[Source]) -> list[Source]:
    """Sources shown on the public site: everything except the registry's test fixtures."""
    return [source for source in sources if not is_fixture(source.id)]


def render_site_index_html(sources: list[Source]) -> str:
    description = _html(_site_index_description(sources))
    api_sql = _highlight_sql(_main_page_demo_sql())
    property_risk_sql = _highlight_sql(_property_risk_example_sql())
    return f"""<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
  <title>Open Data Duck: query public data by name, in DuckDB</title>
  <meta name=\"description\" content=\"{description}\">
  <link rel=\"canonical\" href=\"https://nikmarch.github.io/open-data-duck/\">
  <meta property=\"og:type\" content=\"website\">
  <meta property=\"og:site_name\" content=\"Open Data Duck\">
  <meta property=\"og:title\" content=\"Open Data Duck\">
  <meta property=\"og:description\" content=\"{description}\">
  <meta property=\"og:url\" content=\"https://nikmarch.github.io/open-data-duck/\">
  <meta property=\"og:image\" content=\"https://nikmarch.github.io/open-data-duck/assets/brand/odd-wordmark.svg\">
  <meta property=\"og:image:type\" content=\"image/svg+xml\">
  <meta property=\"og:image:alt\" content=\"Open Data Duck logo\">
  <meta name=\"twitter:card\" content=\"summary_large_image\">
  <meta name=\"twitter:title\" content=\"Open Data Duck\">
  <meta name=\"twitter:description\" content=\"{description}\">
  <meta name=\"twitter:image\" content=\"https://nikmarch.github.io/open-data-duck/assets/brand/odd-wordmark.svg\">
  <meta name=\"twitter:image:alt\" content=\"Open Data Duck logo\">
  <link rel=\"icon\" href=\"assets/brand/odd-icon.svg\" type=\"image/svg+xml\">
  <link rel=\"stylesheet\" href=\"styles.css?v=built-with\">
  <script type="application/ld+json">{_json_ld(_site_index_json_ld(sources))}</script>
  <script src="copy-code.js?v=sql-tabs-2" defer></script>
</head>
<body>
  <main>
    <section class=\"hero\" aria-labelledby=\"site-title\">
      <img class=\"wordmark\" src=\"assets/brand/odd-wordmark.svg\" alt=\"Open Data Duck\">
      <p class=\"eyebrow\">Free DuckDB extension</p>
      <h1 id=\"site-title\">Query public data by name, in DuckDB.</h1>
      <p class=\"lede\">No hunting for files or guessing formats. The data comes straight from the publisher.</p>
      <div class=\"actions\" aria-label=\"Primary links\">
        <a class="button primary" href="#real-work-demo">Watch the demo</a>
        <a class="button" href="#plugin-api">See the SQL</a>
        <a class="button" href="sources.html">Browse sources</a>
        <a class=\"button\" href=\"https://github.com/nikmarch/open-data-duck\">View the repository</a>
      </div>
{_render_site_sources_stats(sources)}
    </section>

    <section class="demo" id="by-name" aria-labelledby="by-name-title">
      <div class="demo-copy">
        <p class="eyebrow">Before and after</p>
        <h2 id="by-name-title">You write the question. ODD finds and reads the file.</h2>
        <p>DuckDB cannot open the Census county population file with its default settings. Open Data Duck knows where the file is and how to read it.</p>
        <p>Every table is named <code>odd.&lt;publisher&gt;.&lt;release&gt;.&lt;table&gt;</code>, so you can join data from different publishers in ordinary SQL.</p>
        <p>Every table comes with notes on its traps, and an automated job checks daily for sources that moved, changed or went down.</p>
      </div>
      {_render_sql_card("US counties that gained the most people since 2020", _highlight_sql(_BY_NAME_EXAMPLE_SQL))}
    </section>

    <section class="demo" id="real-work-demo" aria-labelledby="real-work-demo-title">
      <div class="demo-copy">
        <p class="eyebrow">Demo</p>
        <h2 id="real-work-demo-title">Find two publishers, then join their data.</h2>
        <p>This demo searches the catalog, finds NOAA and Census tables, and joins storm events to county metadata by GEOID. The SQL uses <code>odd.noaa.latest.*</code> and <code>odd.census.latest.*</code> names, with no file paths.</p>
        <p>The video is generated from a checked-in terminal transcript. It is not a browser SQL runner.</p>
        <p><a href="assets/demo/main-page.sql">Open the demo SQL</a> or <a href="assets/demo/odd-noaa-join-transcript.txt">read the transcript</a>.</p>
      </div>
      <div class="demo-player">
        <video autoplay muted loop playsinline controls preload="auto" poster="assets/demo/odd-noaa-join-poster.svg" aria-label="Open Data Duck NOAA join terminal recording">
          <source src="assets/demo/odd-noaa-join.webm?v=main-page-sql-7" type="video/webm">
          <a href="assets/demo/odd-noaa-join-transcript.txt">Read the Open Data Duck NOAA join transcript.</a>
        </video>
      </div>
    </section>

    <section class="demo" id="built-with" aria-labelledby="built-with-title">
      <div class="demo-copy">
        <p class="eyebrow">Built with Open Data Duck</p>
        <h2 id="built-with-title">Ask in plain English. Get the SQL.</h2>
        <p><a href="https://factdiver.com/">FactDiver</a> takes a question or an article, looks for the answer in public data, and shows the source, the SQL and the rows. It runs its queries through Open Data Duck.</p>
        <p>FactDiver is made by the same developer. AI picks the data and writes the SQL, so check the query before you rely on the answer.</p>
      </div>
      <div class="usage-card">
        <p class="usage-label">Example question</p>
        <p class="usage-question">How many buildings in Anchorage, AK?</p>
        <p class="usage-answer"><strong>97,369</strong> mapped buildings, checked December 26, 2026</p>
        <p>Table: <code>odd.overturemaps.latest.building</code></p>
        <p><a href="https://factdiver.com/c/buildings-anchorage-ak">See the query and result on FactDiver</a></p>
      </div>
    </section>

    <section class="api-preview" id="plugin-api" aria-labelledby="plugin-api-title">
      <div class=\"api-copy\">
        <p class=\"eyebrow\">SQL examples</p>
        <h2 id=\"plugin-api-title\">Attach once. Search. Query by name.</h2>
        <p>Two complete examples you can copy.</p>
      </div>
      <div class=\"api-card\" aria-label=\"Open Data Duck plugin API example\">
        <div class="sql-tabs-shell">
          <input class="sql-tab-input" type="radio" name="api-sql-tab" id="api-tab-facade" checked>
          <input class="sql-tab-input" type="radio" name="api-sql-tab" id="api-tab-property-risk">
          <div class="sql-tabs" role="tablist" aria-label="SQL examples">
            <label class="sql-tab" id="api-tab-facade-label" for="api-tab-facade" role="tab" aria-controls="sql-tab-facade">Storms by county</label>
            <label class="sql-tab" id="api-tab-property-risk-label" for="api-tab-property-risk" role="tab" aria-controls="sql-tab-property-risk">Property risk</label>
          </div>
          <div class="sql-panels">
            {_render_sql_panel(
                "Install, search and join",
                "Search odd.index for a source, find its tables in odd.tables, then query them by name.",
                "assets/demo/main-page.sql",
                "Open the SQL file",
                api_sql,
                panel_id="sql-tab-facade",
                labelledby="api-tab-facade-label",
            )}
            {_render_sql_panel(
                "Storm history for a property",
                "Start from a reviewed property point, match it to a Census county, then summarize NOAA storm history for that county. Overture remains the intended place/address lookup source once pruning is fast enough.",
                "assets/demo/property-risk-example.sql",
                "Open the property-risk SQL",
                property_risk_sql,
                panel_id="sql-tab-property-risk",
                labelledby="api-tab-property-risk-label",
            )}
          </div>
        </div>
      </div>
    </section>
    <section class=\"grid\" aria-label=\"Project documentation\">
      <article><h2>Source index</h2><p>Every source with its tables, license, attribution and notes on what to watch for.</p><a href=\"sources.html\">Browse sources</a></article>
      <article><h2>Engine track</h2><p>Connector status for ArcGIS, CKAN/DCAT, Socrata, Overture, STAC, and public object-storage paths.</p><a href=\"https://github.com/nikmarch/open-data-duck/blob/main/docs/engine-maintenance.md\">See engine maintenance</a></article>
      <article><h2>Brand assets</h2><p>The project wordmark and icon are checked into the repo and reused here by the Pages build.</p><a href=\"https://github.com/nikmarch/open-data-duck/blob/main/docs/brand-assets.md\">View brand assets</a></article>
    </section>
  </main>
</body>
</html>
"""


def sort_sources_newest_first(sources: list[Source], added_dates: dict[str, str]) -> list[Source]:
    """Order sources by registry add date (ISO `YYYY-MM-DD`), newest first, then by id.

    Sources without a known date sort last so a partial history never hides new entries.
    """
    by_id = sorted(sources, key=lambda source: source.id)
    dated = [source for source in by_id if added_dates.get(source.id)]
    undated = [source for source in by_id if not added_dates.get(source.id)]
    dated.sort(key=lambda source: added_dates[source.id], reverse=True)
    return dated + undated


def _site_totals(sources: list[Source]) -> tuple[tuple[int, str], ...]:
    """Catalog totals shared by the page tiles and the search descriptions."""
    return (
        (len(sources), "sources"),
        (sum(len(source.tables) for source in sources), "tables"),
        (country_total(sources), "countries"),
    )


def _render_site_sources_stats(sources: list[Source]) -> str:
    totals = _site_totals(sources)
    tiles = "".join(f"<li><strong>{total:,}</strong> {label}</li>" for total, label in totals)
    # Largest type first; the catch-all "other" goes last.
    types = sorted(Counter(source.source_type for source in sources).items(), key=lambda item: (item[0] == "other", -item[1], item[0]))
    badges = "".join(f"<li>{_html(name)} <strong>{total:,}</strong></li>" for name, total in types)
    return f"""      <ul class=\"catalog-stats\" aria-label=\"Catalog totals\">{tiles}</ul>
      <ul class=\"catalog-types\" aria-label=\"Sources per type\">{badges}</ul>"""


def render_site_sources_html(sources: list[Source], added_dates: dict[str, str] | None = None) -> str:
    added_dates = added_dates or {}
    ordered_sources = sort_sources_newest_first(sources, added_dates) if added_dates else list(sources)
    source_cards = "\n".join(_render_site_source_card(source, added_dates.get(source.id)) for source in ordered_sources)
    return f"""<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
{_render_seo_head(
    title=f"{len(sources)} public datasets you can query from DuckDB · Open Data Duck",
    description=_site_sources_description(sources),
    url=f"{SITE_URL}sources.html",
    asset_prefix="",
    json_ld=_sources_catalog_json_ld(sources),
)}
</head>
<body>
  <main>
    <section class=\"catalog sources-page\" id=\"source-catalog\" aria-labelledby=\"source-catalog-title\">
      <p class=\"eyebrow\">Generated catalog</p>
      <h1 id=\"source-catalog-title\">Public datasets you can query from DuckDB.</h1>
{_render_site_sources_stats(sources)}
      <p class=\"catalog-summary\">Each source page lists its tables, licenses, attribution, column hints, and validation SQL.</p>
      <p><a class=\"button\" href=\"index.html\">Back to overview</a></p>
{render_source_map(sources)}
      <div class=\"source-search\" role=\"search\" aria-label=\"Search and sort sources\">
        <label for=\"source-search-input\">Search sources</label>
        <div class=\"source-search-row\">
          <div class=\"source-search-field source-search-query\">
            <input id=\"source-search-input\" type=\"search\" placeholder=\"Search by source, table, authority, status, or warning\" autocomplete=\"off\" data-source-search-input>
            <p class=\"source-search-status\" data-source-search-count aria-live=\"polite\">Showing {len(sources)} of {len(sources)} sources</p>
          </div>
          <div class=\"source-sort\">
            <label for=\"source-place-select\">Coverage</label>
            <div class=\"source-search-field\">
              <select id=\"source-place-select\" data-source-place-select>{render_place_options(sources)}</select>
              <p class=\"source-search-status\">{country_total(sources)} countries in total</p>
            </div>
          </div>
          <div class=\"source-sort\">
            <label for=\"source-sort-select\">Sort by</label>
            <select id=\"source-sort-select\" data-source-sort-select>
              <option value=\"newest\" selected>Newest first</option>
              <option value=\"oldest\">Oldest first</option>
              <option value=\"name\">Name A–Z</option>
              <option value=\"tables\">Most tables</option>
            </select>
          </div>
        </div>
      </div>
      <p class=\"source-search-empty\" data-source-search-empty hidden>No sources match that search.</p>
      <div class=\"catalog-grid\" data-source-grid>
{source_cards}
      </div>
    </section>
  </main>
  <script src=\"source-search.js?v=map-1\"></script>
</body>
</html>
"""


def _render_site_table_row(source: Source, table: dict[str, Any]) -> str:
    ref = _html(str(table.get("ref", "")))
    return f"            <tr>\n              <td>{_html(source.name)}</td>\n              <td>{_html(str(table.get('id', '')))}</td>\n              <td><code>{ref}</code></td>\n            </tr>"


def _render_site_source_card(source: Source, added: str | None = None) -> str:
    table_items = "".join(_render_site_source_table(table) for table in source.tables)
    search_text = _site_source_search_text(source)
    queryable_label = "Queryable facade" if source.queryable else "Metadata only"
    added_attr = f" data-source-added=\"{_html(added)}\"" if added else ""
    added_item = f"<dt>Added</dt><dd><time datetime=\"{_html(added)}\">{_html(added)}</time></dd>" if added else ""
    return f"""        <article class=\"source-card\" data-source-card data-source-id=\"{_html(source.id)}\" data-source-tables=\"{len(source.tables)}\" data-source-places=\"{' '.join(place_keys(source))}\"{added_attr} data-source-search-text=\"{_html(search_text)}\">
          <div class=\"source-card-header\"><span class=\"status\">{_html(source.status)}</span><span>{queryable_label}</span><span>{_html(source.source_type)}</span></div>
          <h3><a href=\"{_html(site_source_page_path(source))}\"><code>{_html(source.id)}</code></a></h3>
          <p>{_html(source.name)}</p>
          <dl><dt>Coverage</dt><dd>{_html(geography_label(source))}</dd><dt>Authority</dt><dd>{_html(source.authority)}</dd><dt>License</dt><dd><a href=\"{_html(source.license_url)}\">Terms</a></dd>{added_item}</dl>
          <ul class=\"table-list\">{table_items}</ul>
        </article>"""


def _site_source_search_text(source: Source) -> str:
    table_text = " ".join(
        " ".join(
            str(value)
            for value in (
                table.get("id", ""),
                table.get("ref", ""),
                table.get("description", ""),
                _inline_value(table.get("ask_for", "")),
                _inline_value(table.get("warnings", "")),
            )
        )
        for table in source.tables
    )
    return " ".join(
        str(value)
        for value in (
            source.id,
            source.name,
            source.authority,
            source.source_type,
            source.status,
            "queryable" if source.queryable else "metadata-only",
            table_text,
        )
    )


def site_source_page_path(source: Source) -> str:
    """Relative path (from the site root) of the per-source detail page."""
    return f"sources/{source.id}.html"


def render_site_source_page_html(source: Source) -> str:
    queryable_label = "Queryable facade" if source.queryable else "Metadata only"
    facts = [
        ("Name", _html(source.name)),
        ("Status", _html(source.status)),
        ("Access", queryable_label),
        ("Source type", _html(source.source_type)),
        ("Coverage", _html(geography_label(source))),
        ("Authority", _html(source.authority)),
        ("License", f'<a href="{_html(source.license_url)}">{_html(source.license_url)}</a>'),
        ("Attribution", _html(source.attribution)),
    ]
    extensions = source.requirements.get("duckdb_extensions") or []
    if extensions:
        facts.append(("DuckDB extensions", " ".join(f"<code>{_html(str(ext))}</code>" for ext in extensions)))
    if source.auth:
        auth_parts = []
        if source.auth.get("required"):
            auth_parts.append("Required.")
        if source.auth.get("duckdb_setting"):
            auth_parts.append(f"Setting <code>{_html(str(source.auth['duckdb_setting']))}</code>")
        if source.auth.get("env_var"):
            auth_parts.append(f"or env var <code>{_html(str(source.auth['env_var']))}</code>")
        if source.auth.get("url"):
            auth_parts.append(f'<a href="{_html(str(source.auth["url"]))}">Get a key</a>')
        facts.append(("Auth", " ".join(auth_parts) or _html(_inline_value(source.auth))))
    facts_html = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in facts)
    table_nav = "".join(
        f'<li><a href="#table-{_html(str(table.get("id", "")))}">{_html(str(table.get("id", "")))}</a></li>' for table in source.tables
    )
    table_sections = "\n".join(_render_site_source_page_table(table) for table in source.tables)
    return f"""<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
{_render_seo_head(
    title=f"Query {source.name} in DuckDB SQL · Open Data Duck",
    description=_site_source_description(source),
    url=f"{SITE_URL}{site_source_page_path(source)}",
    asset_prefix="../",
    json_ld=[_source_page_dataset_json_ld(source), _source_page_breadcrumb_json_ld(source)],
)}
</head>
<body>
  <main>
    <section class=\"catalog source-detail\" data-source-detail=\"{_html(source.id)}\" aria-labelledby=\"source-detail-title\">
      <nav class=\"breadcrumbs\" aria-label=\"Breadcrumb\"><a href=\"../index.html\">Open Data Duck</a> › <a href=\"../sources.html\">Sources</a> › <span aria-current=\"page\">{_html(source.name)}</span></nav>
      <p class=\"eyebrow\">{_html(source.authority)}</p>
      <h1 id=\"source-detail-title\">{_html(source.name)}</h1>
      <p class=\"catalog-summary\"><code>{_html(source.id)}</code> · {len(source.tables)} table{'' if len(source.tables) == 1 else 's'} · {_html(_site_source_description(source))}</p>
      <p><a class=\"button\" href=\"../sources.html\">Back to sources</a></p>
      <article class=\"source-card\"><dl>{facts_html}</dl></article>
      <nav class=\"source-detail-tables\" aria-label=\"Tables\"><h2>Tables</h2><ul class=\"tag-list\">{table_nav}</ul></nav>
{table_sections}
    </section>
  </main>
  <script src=\"../copy-code.js?v=sql-tabs-2\"></script>
</body>
</html>
"""


def _render_seo_head(*, title: str, description: str, url: str, asset_prefix: str, json_ld: Any) -> str:
    """Shared <head> metadata for catalog pages: canonical URL, Open Graph, Twitter, JSON-LD."""
    title_html = _html(title)
    description_html = _html(description)
    url_html = _html(url)
    blocks = json_ld if isinstance(json_ld, list) else [json_ld]
    json_ld_html = "\n".join(f'  <script type="application/ld+json">{_json_ld(block)}</script>' for block in blocks)
    return f"""  <title>{title_html}</title>
  <meta name=\"description\" content=\"{description_html}\">
  <meta name=\"robots\" content=\"index, follow\">
  <link rel=\"canonical\" href=\"{url_html}\">
  <meta property=\"og:type\" content=\"website\">
  <meta property=\"og:site_name\" content=\"Open Data Duck\">
  <meta property=\"og:title\" content=\"{title_html}\">
  <meta property=\"og:description\" content=\"{description_html}\">
  <meta property=\"og:url\" content=\"{url_html}\">
  <meta property=\"og:image\" content=\"{_html(SITE_IMAGE)}\">
  <meta property=\"og:image:alt\" content=\"Open Data Duck logo\">
  <meta name=\"twitter:card\" content=\"summary\">
  <meta name=\"twitter:title\" content=\"{title_html}\">
  <meta name=\"twitter:description\" content=\"{description_html}\">
  <meta name=\"twitter:image\" content=\"{_html(SITE_IMAGE)}\">
  <link rel=\"icon\" href=\"{asset_prefix}assets/brand/odd-icon.svg\" type=\"image/svg+xml\">
  <link rel=\"stylesheet\" href=\"{asset_prefix}styles.css?v=built-with\">
{json_ld_html}"""


def _json_ld(value: Any) -> str:
    # Escape "<" so registry text can never close the <script> element.
    return json.dumps(value, ensure_ascii=False, sort_keys=True).replace("<", "\\u003c")


def _truncate(value: str, limit: int) -> str:
    value = " ".join(value.split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _site_source_description(source: Source) -> str:
    table_ids = [str(table.get("id", "")) for table in source.tables]
    tables = ", ".join(table_ids[:6]) + (f" and {len(table_ids) - 6} more" if len(table_ids) > 6 else "")
    noun = "table" if len(table_ids) == 1 else "tables"
    action = "Query" if source.queryable else "Browse metadata for"
    return _truncate(
        f"{action} {source.name} from {source.authority} with DuckDB SQL via Open Data Duck. {len(table_ids)} {noun}: {tables}.",
        300,
    )


def _site_index_description(sources: list[Source]) -> str:
    source_total, table_total, countries = (total for total, _ in _site_totals(sources))
    return (
        f"Query {source_total:,} public data sources and {table_total:,} tables from {countries:,} countries by name, in DuckDB. "
        "The data comes straight from the publisher."
    )


def _site_index_json_ld(sources: list[Source]) -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "@id": SITE_URL,
        "url": SITE_URL,
        "name": "Open Data Duck",
        "description": _site_index_description(sources),
        "mainEntity": {
            "@type": "DataCatalog",
            "@id": f"{SITE_URL}sources.html",
            "url": f"{SITE_URL}sources.html",
            "name": "Open Data Duck source catalog",
            "description": _site_sources_description(sources),
        },
    }


def _site_sources_description(sources: list[Source]) -> str:
    source_total, table_total, countries = (total for total, _ in _site_totals(sources))
    authorities = sorted({source.authority for source in sources})
    return _truncate(
        f"Catalog of {source_total:,} public data sources and {table_total:,} tables from {countries:,} countries you can query "
        f"from DuckDB with Open Data Duck, including {', '.join(authorities[:5])} and more. Licenses, table hints, and validation SQL for each.",
        300,
    )


def _source_page_dataset_json_ld(source: Source) -> dict[str, Any]:
    url = f"{SITE_URL}{site_source_page_path(source)}"
    return _compact(
        {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "@id": url,
            "url": url,
            "identifier": source.id,
            "name": source.name,
            "description": _site_source_description(source),
            "creator": {"@type": "Organization", "name": source.authority},
            "publisher": {"@type": "Organization", "name": source.authority},
            "license": source.license_url,
            "creditText": source.attribution,
            "isAccessibleForFree": True,
            "keywords": sorted({source.source_type, source.authority, "DuckDB", "open data", *(str(t.get("id", "")) for t in source.tables)}),
            "includedInDataCatalog": {"@type": "DataCatalog", "name": "Open Data Duck", "url": f"{SITE_URL}sources.html"},
            "hasPart": [
                _compact(
                    {
                        "@type": "Dataset",
                        "@id": f"{url}#table-{table.get('id', '')}",
                        "url": f"{url}#table-{table.get('id', '')}",
                        "name": f"{source.name}: {table.get('id', '')}",
                        "identifier": table.get("ref"),
                        "description": table.get("description"),
                        "license": source.license_url,
                        "creator": {"@type": "Organization", "name": source.authority},
                    }
                )
                for table in source.tables
            ],
        }
    )


def _source_page_breadcrumb_json_ld(source: Source) -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Open Data Duck", "item": SITE_URL},
            {"@type": "ListItem", "position": 2, "name": "Sources", "item": f"{SITE_URL}sources.html"},
            {"@type": "ListItem", "position": 3, "name": source.name, "item": f"{SITE_URL}{site_source_page_path(source)}"},
        ],
    }


def _sources_catalog_json_ld(sources: list[Source]) -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "DataCatalog",
        "@id": f"{SITE_URL}sources.html",
        "url": f"{SITE_URL}sources.html",
        "name": "Open Data Duck source catalog",
        "description": _site_sources_description(sources),
        "dataset": [
            {"@type": "Dataset", "name": source.name, "url": f"{SITE_URL}{site_source_page_path(source)}"}
            for source in sources
        ],
    }


def render_site_sitemap_xml(sources: list[Source]) -> str:
    urls = [SITE_URL, f"{SITE_URL}sources.html", *(f"{SITE_URL}{site_source_page_path(source)}" for source in sources)]
    entries = "\n".join(f"  <url><loc>{html.escape(url, quote=False)}</loc></url>" for url in urls)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{entries}
</urlset>
"""


def _render_site_source_page_table(table: dict[str, Any]) -> str:
    table_id = str(table.get("id", ""))
    rows: list[tuple[str, str]] = []
    if table.get("ref"):
        rows.append(("Reference", f"<code>{_html(str(table['ref']))}</code>"))
    if table.get("description"):
        rows.append(("Description", _html(str(table["description"]))))
    if row_estimate := format_row_estimate(table):
        rows.append(("Rows", _html(row_estimate)))
    if table.get("ask_for"):
        rows.append(("Ask for", _html(_inline_value(table["ask_for"]))))
    warnings = table.get("warnings")
    if warnings:
        items = warnings if isinstance(warnings, list) else [warnings]
        rows.append(("Warnings", "<ul>" + "".join(f"<li>{_html(str(item))}</li>" for item in items) + "</ul>"))
    columns = table.get("columns_hint")
    if isinstance(columns, dict) and columns:
        rows.append((
            "Columns",
            "<dl class=\"columns-hint\">"
            + "".join(f"<dt><code>{_html(str(name))}</code></dt><dd>{_html(_inline_value(hint))}</dd>" for name, hint in columns.items())
            + "</dl>",
        ))
    rows_html = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in rows)
    validations = "\n".join(_render_site_validation(validation) for validation in _mapping_list(table.get("validations")))
    validations_html = f'<h3>Validation SQL</h3>\n{validations}' if validations else '<p class="source-detail-note">No validation pair: this table is metadata only.</p>'
    return f"""      <article class=\"source-card source-detail-table\" id=\"table-{_html(table_id)}\" data-source-table=\"{_html(table_id)}\">
        <h2><code>{_html(table_id)}</code></h2>
        <dl>{rows_html}</dl>
        {validations_html}
      </article>"""


def _render_site_validation(validation: dict[str, Any]) -> str:
    validation_id = str(validation.get("id", ""))
    description = f"<p>{_html(str(validation['description']))}</p>" if validation.get("description") else ""
    cards = []
    if validation.get("odd_sql"):
        cards.append(_render_sql_card("ODD facade SQL", _highlight_sql(str(validation["odd_sql"]).strip())))
    if validation.get("direct_sql"):
        cards.append(_render_sql_card("Direct DuckDB control SQL", _highlight_sql(str(validation["direct_sql"]).strip())))
    cards_html = "\n".join(cards)
    return f'<div class="source-validation" data-validation-id="{_html(validation_id)}"><h4><code>{_html(validation_id)}</code></h4>{description}\n{cards_html}</div>'


def _render_site_source_table(table: dict[str, Any]) -> str:
    ref = f" <code>{_html(str(table['ref']))}</code>" if table.get("ref") else ""
    ask_for = f" <span>Ask for: {_html(_inline_value(table['ask_for']))}</span>" if table.get("ask_for") else ""
    warnings = f" <span>Warnings: {_html(_inline_value(table['warnings']))}</span>" if table.get("warnings") else ""
    row_estimate = format_row_estimate(table)
    rows = f' <span class="rows-estimate">{_html(row_estimate)}</span>' if row_estimate else ""
    return f"<li><strong>{_html(str(table.get('id', '')))}</strong>{ref}{rows}: {_html(str(table.get('description', '')))}{ask_for}{warnings}</li>"


def _html(value: str) -> str:
    return html.escape(value, quote=True)


def _render_sql_panel(title: str, description: str, href: str, link_text: str, highlighted_sql: str, *, panel_id: str, labelledby: str) -> str:
    return (
        f'<div class="sql-panel" id="{_html(panel_id)}" role="tabpanel" aria-labelledby="{_html(labelledby)}">\n'
        f'  <div class="tab-intro"><h3>{_html(title)}</h3><p>{_html(description)}</p><a href="{_html(href)}">{_html(link_text)}</a></div>\n'
        f'  {_render_sql_card(title, highlighted_sql)}\n'
        '</div>'
    )


def _render_sql_card(title: str, highlighted_sql: str) -> str:
    lines = highlighted_sql.split("\n")
    # No newline between lines: they are block-level grid rows inside <pre>, so a "\n" would render as an extra blank line.
    rendered_lines = "".join(f'<span class="sql-line"><span class="sql-code">{line}</span></span>' for line in lines)
    return (
        '<figure class="sql-card">\n'
        f'  <figcaption><span>{_html(title)}</span><button class="copy-code" type="button" data-copy-code aria-label="Copy SQL">Copy</button></figcaption>\n'
        f'  <pre class="sql-block"><code>{rendered_lines}</code></pre>\n'
        '</figure>'
    )


_SQL_KEYWORDS = frozenset(
    """
    ATTACH AS TYPE SELECT FROM WHERE IN JOIN ON GROUP BY ORDER DESC ASC LIMIT OFFSET LOAD INSTALL FORCE SET VARIABLE OR AND CAST CASE WHEN THEN ELSE END IS NOT NULL ILIKE LIKE WITH DISTINCT LEFT RIGHT INNER OUTER FULL CROSS USING UNION ALL EXCEPT INTERSECT HAVING BETWEEN EXISTS OVER PARTITION QUALIFY CREATE REPLACE TABLE VIEW TEMP SECRET TRUE FALSE
    VARCHAR TEXT INTEGER INT BIGINT SMALLINT DOUBLE FLOAT REAL DECIMAL BOOLEAN DATE TIMESTAMP INTERVAL GEOMETRY
    """.split()
)

_SQL_TOKEN_RE = re.compile(
    r"(--[^\n]*|'(?:''|[^'])*'|\bodd(?:\.[A-Za-z0-9_]+)+\b|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][\w.]*\b(?=\()|\b[A-Za-z_]\w*\b)",
    re.IGNORECASE,
)


def _highlight_sql(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        escaped = _html(token)
        upper = token.upper()
        if token.startswith("--"):
            return f'<span class="sql-comment">{escaped}</span>'
        if token.startswith("'"):
            return f'<span class="sql-string">{escaped}</span>'
        if token.startswith("odd."):
            return f'<span class="sql-ref">{escaped}</span>'
        if token[0].isdigit():
            return f'<span class="sql-number">{escaped}</span>'
        is_call = value[match.end() : match.end() + 1] == "("
        if upper in _SQL_KEYWORDS and not is_call:
            return f'<span class="sql-keyword">{escaped}</span>'
        if is_call:
            return f'<span class="sql-function">{escaped}</span>'
        return escaped

    parts: list[str] = []
    last = 0
    for match in _SQL_TOKEN_RE.finditer(value):
        parts.append(_html(value[last : match.start()]))
        parts.append(replace(match))
        last = match.end()
    parts.append(_html(value[last:]))
    return "".join(parts)


def write_index_artifacts(registry_path: Path, output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    markdown_path = output_dir / "index.md"
    markdown_path.write_text(render_index_markdown(load_sources(registry_path)), encoding="utf-8")
    return [markdown_path]


def write_site_index(registry_path: Path, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_site_index_html(published_sources(load_sources(registry_path))), encoding="utf-8")
    return output_path


def _inline_mapping(value: dict[str, Any]) -> str:
    return "; ".join(f"{key}: {_inline_value(item)}" for key, item in value.items())


def _schema_org_summary(value: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("spatialCoverage", "temporalCoverage", "measurementTechnique"):
        if value.get(key):
            parts.append(f"{key}: {_inline_value(value[key])}")
    variables = value.get("variableMeasured")
    if variables:
        parts.append(f"variableMeasured: {_schema_org_variables_summary(variables)}")
    return "; ".join(parts)


def _schema_org_variables_summary(value: Any) -> str:
    if not isinstance(value, list):
        return str(value)
    labels: list[str] = []
    for item in value:
        if isinstance(item, dict):
            labels.append(str(item.get("name", "")))
        else:
            labels.append(str(item))
    return ", ".join(label for label in labels if label)


def _render_ai_capabilities_markdown(value: dict[str, Any], *, indent: str) -> list[str]:
    prefix = f"{indent}- "
    child = f"{indent}  - "
    lines = _render_ai_capabilities_text(value, indent=indent, prefix=prefix)
    questions = value.get("example_questions")
    if isinstance(questions, list) and questions:
        lines.append(f"{prefix}Example questions:")
        lines.extend(f"{child}{question}" for question in questions)
    missing = value.get("missing_for_questions")
    if isinstance(missing, list) and missing:
        lines.append(f"{prefix}Known gaps:")
        lines.extend(f"{child}{item.get('question')} — missing {_missing_summary(item)}" for item in missing if isinstance(item, dict))
    return lines


def _render_ai_capabilities_text(value: dict[str, Any], *, indent: str, prefix: str | None = None) -> list[str]:
    bullet = prefix or indent
    lines: list[str] = []
    if value.get("grain"):
        lines.append(f"{bullet}AI grain: {value['grain']}")
    if value.get("geography_level"):
        lines.append(f"{bullet}Geography level: {value['geography_level']}")
    if value.get("safe_operations"):
        lines.append(f"{bullet}Safe operations: {_inline_value(value['safe_operations'])}")
    if value.get("join_keys"):
        join_keys = [item.get("field", "") for item in value["join_keys"] if isinstance(item, dict)]
        lines.append(f"{bullet}Join keys: {_inline_value(join_keys)}")
    return lines


def _missing_summary(value: dict[str, Any]) -> str:
    parts: list[str] = []
    if value.get("missing_source_families"):
        parts.append(_inline_value(value["missing_source_families"]))
    if value.get("missing_metrics"):
        parts.append(_inline_value(value["missing_metrics"]))
    return "; ".join(parts) if parts else "unspecified sources or metrics"


def format_row_estimate(table: dict[str, Any]) -> str | None:
    """Render a table's dated row-count estimate, e.g. "~8.1k rows (2026-12-13, full)".

    Returns None when the registry has no estimate; never invent a number.
    """
    estimate = table.get("rows_estimate")
    if not isinstance(estimate, int) or isinstance(estimate, bool):
        return None
    details = ", ".join(str(table[key]) for key in ("rows_as_of", "rows_basis") if table.get(key))
    suffix = f" ({details})" if details else ""
    return f"~{_compact_count(estimate)} rows{suffix}"


def _compact_count(value: int) -> str:
    if value < 1000:
        return str(value)
    units = ((1_000_000_000_000, "T"), (1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k"))
    for index, (divisor, unit) in enumerate(units):
        if value < divisor:
            continue
        scaled = value / divisor
        text = f"{scaled:.0f}" if scaled >= 100 else f"{scaled:.1f}".rstrip("0").rstrip(".")
        if text == "1000" and index > 0:
            # 999,950 rounds to "1000k"; promote to the next unit instead.
            bigger_divisor, bigger_unit = units[index - 1]
            return f"{value / bigger_divisor:.1f}".rstrip("0").rstrip(".") + bigger_unit
        return f"{text}{unit}"
    return str(value)  # pragma: no cover - value >= 1000 always matches "k"


def _inline_value(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    if isinstance(value, dict):
        return _inline_mapping(value)
    return str(value)
