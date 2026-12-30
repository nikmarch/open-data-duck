from __future__ import annotations

import html
import importlib.util
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

from odd.registry import load_sources, render_site_index_html, render_site_sources_html
from odd.registry_renderers import published_sources
from odd.registry_renderers import render_site_source_page_html, site_source_page_path


class LinkAndAssetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: set[str] = set()
        self.assets: set[str] = set()
        self.scripts: set[str] = set()
        self.examples: set[str] = set()
        self.meta: dict[tuple[str, str], str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a" and values.get("href"):
            self.links.add(values["href"] or "")
        if tag in {"img", "link"}:
            ref = values.get("src") or values.get("href")
            if ref:
                self.assets.add(ref)
        if tag == "script" and values.get("src"):
            self.scripts.add(values["src"] or "")
        if values.get("data-example"):
            self.examples.add(values["data-example"] or "")
        if tag == "meta" and values.get("content"):
            if values.get("property"):
                self.meta[("property", values["property"] or "")] = values["content"] or ""
            if values.get("name"):
                self.meta[("name", values["name"] or "")] = values["content"] or ""


def load_pages_builder():
    spec = importlib.util.spec_from_file_location(
        "build_pages_site", Path("scripts/build_pages_site.py")
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def visible_text(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup))


def test_pages_builder_publishes_static_site_with_brand_assets(tmp_path: Path) -> None:
    builder = load_pages_builder()
    output_dir = builder.build_site(tmp_path / "site")

    index = output_dir / "index.html"
    assert index.exists()
    assert (output_dir / "styles.css").exists()
    assert not (output_dir / "terminal.js").exists()
    assert not (output_dir / "demo-recipes.json").exists()
    assert not (output_dir / "demo-player.js").exists()
    assert (output_dir / "copy-code.js").exists()
    assert (output_dir / "source-search.js").exists()
    assert (output_dir / ".nojekyll").exists()
    assert (output_dir / "sources.html").exists()
    assert (output_dir / "assets" / "demo" / "odd-noaa-join.webm").exists()
    assert (output_dir / "assets" / "demo" / "main-page.sql").exists()
    assert (output_dir / "assets" / "demo" / "property-risk-example.sql").exists()
    assert not (output_dir / "assets" / "demo" / "odd-noaa-join.sql").exists()

    parser = LinkAndAssetParser()
    parser.feed(index.read_text(encoding="utf-8"))

    assert "assets/brand/odd-wordmark.svg" in parser.assets
    assert "assets/brand/odd-icon.svg" in parser.assets
    assert (output_dir / "assets" / "brand" / "odd-wordmark.svg").exists()
    assert (output_dir / "assets" / "brand" / "odd-icon.svg").exists()
    assert parser.scripts == {"copy-code.js?v=sql-tabs-2"}

    sources_parser = LinkAndAssetParser()
    sources_parser.feed((output_dir / "sources.html").read_text(encoding="utf-8"))
    assert sources_parser.scripts == {"source-search.js?v=map-1"}

    assert "#real-work-demo" in parser.links
    assert "#plugin-api" in parser.links
    assert "sources.html" in parser.links
    assert "#try-it" not in parser.links
    assert "#workflow" not in parser.links
    assert "https://github.com/nikmarch/open-data-duck" in parser.links
    assert "https://factdiver.com/" in parser.links
    assert "https://factdiver.com/c/buildings-anchorage-ak" in parser.links


def test_pages_plugin_api_direction_is_static() -> None:
    index = render_site_index_html(load_sources(Path("registry/sources.yml")))
    text = visible_text(index)
    styles = Path("site/styles.css").read_text(encoding="utf-8")
    parser = LinkAndAssetParser()
    parser.feed(index)

    assert "id=\"plugin-api\"" in index
    assert "Query public data by name, in DuckDB." in index
    assert "FROM odd.census_popest.v2025.county_totals" in text
    assert "INSTALL open_data_duck FROM community;" in text
    assert "LOAD open_data_duck;" in text
    assert "SET s3_region" not in index
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in text
    assert "FROM odd.index" in text
    assert "name ILIKE '%storm%'" in text
    assert "alaska building" not in index
    assert "FROM odd.tables" in text
    assert "Search odd.index" in text
    assert "then query them by name" in index
    assert "FROM odd.noaa.latest.storm_events_details" in text
    assert "JOIN odd.census.latest.county_500k" in text
    assert "sql-keyword" in index
    assert "sql-ref" in index
    assert "sql-string" in index
    assert "Install, search and join" in index
    assert "Storm history for a property" in index
    assert "assets/demo/property-risk-example.sql" in parser.links
    assert "role=\"tablist\"" in index
    assert index.count('class="sql-tab-input"') == 2
    assert "id=\"api-tab-facade\" checked" in index
    assert "id=\"api-tab-property-risk\"" in index
    assert "copy-code.js?v=sql-tabs-2" in index
    assert "for=\"api-tab-facade\"" in index
    assert "for=\"api-tab-property-risk\"" in index
    assert "class=\"sql-panel\" id=\"sql-tab-facade\" role=\"tabpanel\"" in index
    assert "class=\"sql-panel\" id=\"sql-tab-property-risk\" role=\"tabpanel\"" in index
    assert "aria-labelledby=\"api-tab-property-risk-label\"" in index
    assert "tab-intro" in index
    assert "reviewed property point" in index
    assert "Houston sample property" in text
    assert "odd.overturemaps.latest.place" in text
    assert "ST_Intersects" in text
    assert "direct_harm_count" in text
    assert "categories.primary" not in index
    assert "Houston sample property" in text
    assert "sql-card" in index
    assert "sql-line" in index
    assert index.count("data-copy-code") == 3
    assert "Copy SQL" in index
    assert "copy-code.js?v=sql-tabs-2" in parser.scripts
    assert "Replay with recorded waits" not in index
    assert parser.scripts == {"copy-code.js?v=sql-tabs-2"}
    assert parser.examples == set()
    assert "terminal.js" not in index
    assert "demo-recipes.json" not in index
    assert "copy-code.js" in index
    assert "Demo playback" not in index
    assert "Try the terminal" not in index
    assert "<iframe" not in index
    assert "<canvas" not in index
    assert "@keyframes terminal-type" not in styles


def test_pages_real_work_demo_is_static_and_uses_odd_facades() -> None:
    index = render_site_index_html(load_sources(Path("registry/sources.yml")))
    text = visible_text(index)
    parser = LinkAndAssetParser()
    parser.feed(index)

    assert "id=\"real-work-demo\"" in index
    assert "Find two publishers, then join their data." in index
    assert "assets/demo/odd-noaa-join.webm?v=main-page-sql-7" in index
    assert "autoplay muted loop playsinline controls preload=\"auto\"" in index
    assert "assets/demo/odd-noaa-join-poster.svg" in index
    assert "assets/demo/main-page.sql" in index
    assert "assets/demo/odd-noaa-join-transcript.txt" in index
    assert "assets/demo/odd-noaa-join-events.json" not in index
    assert "Replay with recorded waits" not in index
    assert "Show full transcript" not in index
    assert "measured smoke-query waits" not in index
    assert "not a browser SQL runner" in index
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in text
    assert "FROM odd.tables" in text
    assert "joins storm events to county metadata by GEOID" in text
    assert "odd.noaa.latest.*" in index
    assert "odd.census.latest.*" in index
    assert "with no file paths" in index
    assert "sql-keyword" in index
    assert "sql-ref" in index
    assert "sql-line" in index
    assert "sql-code" in index
    assert "data-copy-code" in index
    assert "terminal.js" not in index
    assert "demo-recipes.json" not in index
    assert "assets/demo/main-page.sql" in parser.links
    assert "assets/demo/odd-noaa-join-transcript.txt" in parser.links
    assert "Browse the source index" not in index
    assert "sources.html" in parser.links
    assert 'href="#source-catalog"' not in index

    sql = Path("site/assets/demo/main-page.sql").read_text(encoding="utf-8")
    property_sql = Path("site/assets/demo/property-risk-example.sql").read_text(encoding="utf-8")
    transcript = Path("site/assets/demo/odd-noaa-join-transcript.txt").read_text(encoding="utf-8")
    assert "INSTALL open_data_duck FROM community;" in sql
    assert "FORCE INSTALL open_data_duck" not in sql
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in sql
    assert "FROM odd.index" in sql
    assert "FROM odd.tables" in sql
    assert "WHERE id IN" not in sql
    assert "WHERE name ILIKE '%storm%'" in sql
    assert "WHERE table_reference ILIKE '%storm_events_details%'" in sql
    assert "JOIN odd.census.latest.county_500k" in sql
    assert "odd.census.latest.county_500k" in sql
    assert "-- Join NOAA events to Census counties by GEOID." in sql
    assert "c.name       AS county" in sql
    assert "c.aland      AS land_area_m2" in sql
    assert "FROM read_csv" not in sql
    assert "read_csv(" not in sql
    assert "categories.primary" not in property_sql
    assert "p.names.primary" not in property_sql
    assert "Houston sample property" in property_sql
    assert "-95.3698::DOUBLE" in property_sql
    assert "29.7604::DOUBLE" in property_sql
    assert "FROM odd.overturemaps.latest.place AS p" not in property_sql
    assert "California  San Diego" in transcript

    assert not Path("site/assets/demo/odd-noaa-join-events.json").exists()


def test_pages_demo_has_no_recorded_replay_widget() -> None:
    index = render_site_index_html(load_sources(Path("registry/sources.yml")))

    assert not Path("site/demo-player.js").exists()
    assert "data-demo-events" not in index
    assert "terminal-replay" not in index
    assert "Replay with recorded waits" not in index
    assert "Show full transcript" not in index


def test_pages_sql_cards_have_copy_buttons_without_line_numbers() -> None:
    index = render_site_index_html(load_sources(Path("registry/sources.yml")))
    copier = Path("site/copy-code.js").read_text(encoding="utf-8")

    assert index.count('class="copy-code"') == 3
    assert index.count("data-copy-code") == 3
    assert "aria-label=\"Copy SQL\"" in index
    assert "querySelectorAll(\".sql-code\")" in copier
    assert "navigator.clipboard.writeText" in copier
    assert "querySelectorAll(\"[data-sql-tab]\")" not in copier
    assert "panel.hidden = panel.id !== targetId" not in copier
    styles = Path("site/styles.css").read_text(encoding="utf-8")
    assert ".sql-line::before" in styles
    assert "linear-gradient(135deg, #8fe3d8, #f6d365)" in styles
    assert ".tab-intro" in styles
    assert "#api-tab-property-risk:checked ~ .sql-panels #sql-tab-property-risk" in styles
    assert ".sql-tabs-shell .sql-panel" in styles
    assert "querySelectorAll(\".sql-line\")" not in copier
    assert "data-demo-events" not in copier


def test_pages_demo_video_source_is_terminal_transcript_not_static_card() -> None:
    source = Path("site/assets/demo/odd-noaa-join-video.txt").read_text(encoding="utf-8")
    generator = Path("scripts/generate_pages_demo_assets.py").read_text(encoding="utf-8")

    assert "$ duckdb :memory:" in source
    assert "-unsigned" not in source
    assert "INSTALL open_data_duck FROM community;" in source
    assert "FORCE INSTALL open_data_duck" not in source
    assert "D ATTACH ':memory:' AS odd (TYPE open_data_duck);" in source
    assert "D -- We do not know the exact source IDs yet" in source
    assert "WHERE name ILIKE '%storm%'" in source
    assert "D -- Search table names until we find" in source
    assert "WHERE table_reference ILIKE '%storm_events_details%'" in source
    assert "SELECT table_reference," in source
    assert "JOIN odd.census.latest.county_500k AS c" in source
    assert "D -- Join NOAA events to Census counties by GEOID." in source
    assert "California  San Diego" in source
    assert "Attach the ODD catalog from DuckDB." not in source
    assert "drawtext=fontfile" not in generator
    assert "subtitles=" in generator
    assert 'SQL = DEMO_DIR / "main-page.sql"' in generator
    assert "TRANSCRIPT.write_text" in generator
    assert "TEXT.write_text" in generator
    assert "TYPE_STEP_SECONDS" in generator
    assert "CHARS_PER_STEP" in generator
    assert "WAIT_SECONDS_PER_RUNTIME_SECOND" in generator


def test_pages_site_is_rendered_from_split_registry() -> None:
    sources = load_sources(Path("registry/sources.yml"))
    index = render_site_index_html(sources)
    sources_page = render_site_sources_html(sources)

    assert "Public datasets you can query from DuckDB." in sources_page
    assert "odd.local.anchorage.building_permits" not in index
    assert "odd.local.anchorage.building_permits" not in sources_page


def test_pages_catalog_includes_registry_table_metadata() -> None:
    index = render_site_sources_html(load_sources(Path("registry/sources.yml")))

    assert "id=\"source-catalog\"" in index
    assert "U.S. Census cartographic county boundary files" in index
    assert "odd.census.latest.county_20m" in index
    assert "Ask for: year, scale, state filter, GEOID join key" in index
    assert "Warnings: Large global table; always use tight bbox filters." in index


def test_pages_sources_catalog_has_client_side_search() -> None:
    index = render_site_sources_html(load_sources(Path("registry/sources.yml")))
    parser = LinkAndAssetParser()
    parser.feed(index)
    script = Path("site/source-search.js").read_text(encoding="utf-8")
    styles = Path("site/styles.css").read_text(encoding="utf-8")

    assert parser.scripts == {"source-search.js?v=map-1"}
    assert "data-source-search-input" in index
    assert "data-source-search-count" in index
    assert "Showing " in index
    assert " of " in index
    assert "data-source-search-empty hidden" in index
    assert "No sources match that search." in index
    assert "data-source-card" in index
    assert "data-source-search-text=" in index
    assert "odd.census.latest.county_20m" in index
    assert "GEOID join key" in index
    assert "U.S. Census cartographic county boundary files" in index
    assert "querySelectorAll(\"[data-source-card]\")" in script
    assert "data-source-search-text" in script
    assert "card.hidden = !matches" in script
    assert "Showing ${visible} of ${cards.length} sources" in script
    assert "data-copy-code" not in script
    assert "querySelectorAll(\".sql-code\")" not in script
    assert ".source-search" in styles
    assert ".source-search-empty" in styles


def test_pages_sources_catalog_sorts_newest_first_with_sort_options() -> None:
    from odd.registry_renderers import sort_sources_newest_first

    sources = load_sources(Path("registry/sources.yml"))
    ids = [source.id for source in sources]
    newest, middle, oldest = ids[5], ids[0], ids[-1]
    added_dates = {source.id: "2026-01-15" for source in sources}
    added_dates.update({newest: "2026-12-21", middle: "2026-06-01", oldest: "2025-11-24"})
    undated = ids[7]
    del added_dates[undated]

    ordered = sort_sources_newest_first(sources, added_dates)
    ordered_ids = [source.id for source in ordered]
    assert ordered_ids[0] == newest
    assert ordered_ids[1] == middle
    assert ordered_ids[-1] == undated
    assert ordered_ids[-2] == oldest
    assert sorted(ordered_ids) == sorted(ids)

    index = render_site_sources_html(sources, added_dates)
    first_card = index.index("data-source-card")
    assert index.index(f'data-source-id="{newest}"') == index.index('data-source-id="', first_card)
    assert f'data-source-added="2026-12-21"' in index
    assert '<dt>Added</dt><dd><time datetime="2026-12-21">2026-12-21</time></dd>' in index
    assert 'data-source-tables="' in index
    assert "data-source-sort-select" in index
    assert 'data-source-grid' in index
    for option in ("newest", "oldest", "name", "tables"):
        assert f'<option value="{option}"' in index
    assert '<option value="newest" selected>Newest first</option>' in index

    # Without history (shallow clone, tarball) the page still renders and keeps registry order.
    plain = render_site_sources_html(sources)
    assert "data-source-added=" not in plain
    assert "<dt>Added</dt>" not in plain
    assert [m for m in re.findall(r'data-source-id="([^"]+)"', plain)] == ids

    script = Path("site/source-search.js").read_text(encoding="utf-8")
    styles = Path("site/styles.css").read_text(encoding="utf-8")
    assert "data-source-sort-select" in script
    assert "data-source-grid" in script
    assert "data-source-added" in script
    assert "data-source-tables" in script
    for option in ("newest:", "oldest:", "name:", "tables:"):
        assert option in script
    assert "grid.appendChild(card)" in script
    assert ".source-sort select" in styles
    assert 'class="source-search-row"' in index
    assert ".source-search-row {\n  display: flex;" in styles


def test_pages_builder_reads_source_added_dates_from_git(tmp_path: Path) -> None:
    from odd.registry_history import parse_added_dates_log, source_added_dates

    log = (
        "\x002026-12-21\n\nregistry/sources/new.source.yml\n"
        "\x002026-11-24\n\nregistry/sources/old.source.yml\nregistry/sources.yml\n"
        "registry/sources/other.source.yml\n"
    )
    assert parse_added_dates_log(log) == {
        "new.source": "2026-12-21",
        "old.source": "2026-11-24",
        "other.source": "2026-11-24",
    }

    live = source_added_dates(Path("."))
    sources = load_sources(Path("registry/sources.yml"))
    assert live, "repo checkout should expose git history for registry/sources"
    assert set(live) == {source.id for source in sources}
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in live.values())

    # A directory without git history degrades to no dates instead of failing the build.
    assert source_added_dates(tmp_path) == {}

    builder = load_pages_builder()
    output_dir = builder.build_site(tmp_path / "site")
    sources_page = (output_dir / "sources.html").read_text(encoding="utf-8")
    dates = re.findall(r'data-source-added="(\d{4}-\d{2}-\d{2})"', sources_page)
    assert len(dates) >= 300
    assert dates == sorted(dates, reverse=True)


def test_pages_source_cards_list_every_table() -> None:
    sources = load_sources(Path("registry/sources.yml"))
    index = render_site_sources_html(sources)
    overture = next(source for source in sources if source.id == "overture.maps.release")

    assert len(overture.tables) > 4
    for source in sources:
        for table in source.tables:
            if table.get("ref"):
                assert f"<code>{html.escape(str(table['ref']))}</code>" in index, table["ref"]
    renderer = Path("odd/registry_renderers.py").read_text(encoding="utf-8")
    assert "source.tables[:" not in renderer


def test_pages_builder_writes_one_detail_page_per_source(tmp_path: Path) -> None:
    builder = load_pages_builder()
    output_dir = builder.build_site(tmp_path / "site")
    sources = published_sources(load_sources(Path("registry/sources.yml")))

    listing = LinkAndAssetParser()
    listing.feed((output_dir / "sources.html").read_text(encoding="utf-8"))
    for source in sources:
        page_path = site_source_page_path(source)
        assert page_path in listing.links, source.id
        page = output_dir / page_path
        assert page.exists(), source.id
        detail = LinkAndAssetParser()
        detail.feed(page.read_text(encoding="utf-8"))
        assert "../sources.html" in detail.links
        assert "../styles.css?v=built-with" in detail.assets
        for asset in {ref for ref in detail.assets | detail.scripts if not ref.startswith("https://")}:
            assert (page.parent / asset.split("?")[0]).resolve().exists(), asset


def test_pages_source_detail_page_shows_tables_and_validation_sql() -> None:
    sources = load_sources(Path("registry/sources.yml"))
    overture = next(source for source in sources if source.id == "overture.maps.release")
    page = render_site_source_page_html(overture)
    text = visible_text(page)

    assert overture.license_url in page
    for table in overture.tables:
        assert f'id="table-{table["id"]}"' in page
        assert str(table["ref"]) in text
        for validation in table.get("validations", []):
            assert f'data-validation-id="{html.escape(validation["id"])}"' in page
    assert "ODD facade SQL" in text
    assert "Direct DuckDB control SQL" in text
    assert "FROM odd.overturemaps.latest.bathymetry" in text
    assert "data-copy-code" in page
    assert "../copy-code.js?v=sql-tabs-2" in page
    # SQL is escaped, not injected as markup.
    assert "<'" not in page


def test_pages_source_detail_page_shows_auth_setup() -> None:
    sources = load_sources(Path("registry/sources.yml"))
    keyed = next(source for source in sources if source.auth.get("required"))
    page = render_site_source_page_html(keyed)

    assert "Auth" in page
    assert str(keyed.auth["duckdb_setting"]) in page
    assert str(keyed.auth["url"]) in page


def test_pages_catalog_pages_have_seo_metadata() -> None:
    import json

    sources = load_sources(Path("registry/sources.yml"))
    overture = next(source for source in sources if source.id == "overture.maps.release")
    page_url = "https://nikmarch.github.io/open-data-duck/sources/overture.maps.release.html"

    detail = LinkAndAssetParser()
    page = render_site_source_page_html(overture)
    detail.feed(page)
    title = re.search(r"<title>(.*?)</title>", page).group(1)
    assert overture.name in html.unescape(title)
    assert f'<link rel="canonical" href="{page_url}">' in page
    assert detail.meta[("property", "og:url")] == page_url
    assert detail.meta[("property", "og:title")] == html.unescape(title)
    description = detail.meta[("name", "description")]
    assert overture.authority in description
    assert len(html.unescape(description)) <= 300
    assert f"<h1 id=\"source-detail-title\">{html.escape(overture.name)}</h1>" in page
    assert 'aria-label="Breadcrumb"' in page

    blocks = [json.loads(block) for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)]
    types = {block["@type"] for block in blocks}
    assert types == {"Dataset", "BreadcrumbList"}
    dataset = next(block for block in blocks if block["@type"] == "Dataset")
    assert dataset["url"] == page_url
    assert dataset["license"] == overture.license_url
    assert dataset["creator"]["name"] == overture.authority
    assert len(dataset["hasPart"]) == len(overture.tables)

    listing = render_site_sources_html(sources)
    assert '<link rel="canonical" href="https://nikmarch.github.io/open-data-duck/sources.html">' in listing
    catalog = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', listing, re.S).group(1))
    assert catalog["@type"] == "DataCatalog"
    assert len(catalog["dataset"]) == len(sources)

    # Every page gets a unique title and description.
    pages = [render_site_source_page_html(source) for source in sources]
    titles = [re.search(r"<title>(.*?)</title>", p).group(1) for p in pages]
    assert len(set(titles)) == len(titles)


def test_pages_sql_highlighter_classifies_every_token() -> None:
    from odd.registry_renderers import _highlight_sql

    sql = "SELECT id, count(*) AS n FROM odd.overturemaps.latest.place WHERE bbox.xmin <= 66.981 AND name = 'Bob''s' -- note\nORDER BY id"
    out = _highlight_sql(sql)

    assert visible_text(out) == sql
    assert '<span class="sql-keyword">SELECT</span>' in out
    assert '<span class="sql-function">count</span>' in out
    assert '<span class="sql-ref">odd.overturemaps.latest.place</span>' in out
    assert '<span class="sql-number">66.981</span>' in out
    assert "<span class=\"sql-string\">&#x27;Bob&#x27;&#x27;s&#x27;</span>" in out
    assert '<span class="sql-comment">-- note</span>' in out
    # Plain identifiers stay unwrapped so they take the readable base text color.
    assert '<span class="sql-function">bbox' not in out
    assert " bbox.xmin " in out


def test_pages_sql_card_colors_are_readable() -> None:
    styles = Path("site/styles.css").read_text(encoding="utf-8")
    block = styles[styles.index(".sql-card {") : styles.index(".grid {")]
    colors = dict(re.findall(r"--sql-([a-z]+):\s*(#[0-9a-fA-F]{6})", block))

    def luminance(hex_color: str) -> float:
        channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    background = luminance(colors["bg"])
    for name in ("text", "keyword", "string", "ref", "function", "number", "comment"):
        ratio = (luminance(colors[name]) + 0.05) / (background + 0.05)
        assert ratio >= 4.5, (name, ratio)
    assert ".sql-block code" in block and "color: inherit" in block


def test_pages_json_ld_cannot_break_out_of_script() -> None:
    from odd.registry_renderers import _json_ld

    assert "</script>" not in _json_ld({"name": "</script><b>x</b>"})


def test_pages_builder_writes_sitemap(tmp_path: Path) -> None:
    builder = load_pages_builder()
    output_dir = builder.build_site(tmp_path / "site")
    sources = published_sources(load_sources(Path("registry/sources.yml")))

    sitemap = (output_dir / "sitemap.xml").read_text(encoding="utf-8")
    locs = re.findall(r"<loc>(.*?)</loc>", sitemap)
    assert "https://nikmarch.github.io/open-data-duck/" in locs
    assert "https://nikmarch.github.io/open-data-duck/sources.html" in locs
    for source in sources:
        assert f"https://nikmarch.github.io/open-data-duck/{site_source_page_path(source)}" in locs
    assert len(locs) == len(set(locs)) == len(sources) + 2
    # robots.txt is only honored at the host root, which a project Pages site does not own.
    assert not (output_dir / "robots.txt").exists()


def test_pages_site_has_social_preview_metadata() -> None:
    parser = LinkAndAssetParser()
    parser.feed(render_site_index_html(load_sources(Path("registry/sources.yml"))))

    preview_image = "https://nikmarch.github.io/open-data-duck/assets/brand/odd-wordmark.svg"
    assert parser.meta[("property", "og:type")] == "website"
    assert parser.meta[("property", "og:title")] == "Open Data Duck"
    assert parser.meta[("property", "og:url")] == "https://nikmarch.github.io/open-data-duck/"
    assert parser.meta[("property", "og:image")] == preview_image
    assert parser.meta[("property", "og:image:type")] == "image/svg+xml"
    assert parser.meta[("property", "og:image:alt")] == "Open Data Duck logo"
    assert parser.meta[("name", "twitter:card")] == "summary_large_image"
    assert parser.meta[("name", "twitter:image")] == preview_image
    assert parser.meta[("name", "twitter:image:alt")] == "Open Data Duck logo"
    assert Path("docs/assets/brand/odd-wordmark.svg").exists()


def test_pages_workflow_fetches_full_history_for_source_dates() -> None:
    workflow = Path(".github/workflows/pages.yml").read_text(encoding="utf-8")
    assert "fetch-depth: 0" in workflow


def test_pages_workflow_uses_github_actions_pages_deploy() -> None:
    workflow = Path(".github/workflows/pages.yml").read_text(encoding="utf-8")

    assert "actions/configure-pages@v5" in workflow
    assert "actions/upload-pages-artifact@v3" in workflow
    assert "actions/deploy-pages@v4" in workflow
    assert "pages: write" in workflow
    assert "id-token: write" in workflow
    assert "python -m pip install ." in workflow
    assert "python scripts/build_pages_site.py" in workflow
    assert "branches: [main]" in workflow
    assert "pull_request_target:" not in workflow
    assert not Path(".github/workflows/pages-staging.yml").exists()


def test_pages_site_source_is_valid_html() -> None:
    result = subprocess.run(
        ["python3", "scripts/build_pages_site.py"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stderr == ""
    try:
        parser = LinkAndAssetParser()
        parser.feed(Path("_site/index.html").read_text(encoding="utf-8"))
    finally:
        shutil.rmtree("_site")


def test_pages_main_page_shows_catalog_totals_in_page_and_seo(tmp_path: Path) -> None:
    import json

    output_dir = load_pages_builder().build_site(tmp_path / "site")
    index = (output_dir / "index.html").read_text(encoding="utf-8")
    sources_page = (output_dir / "sources.html").read_text(encoding="utf-8")

    def stats(page: str) -> list[str]:
        return re.findall(r'<ul class="catalog-(?:stats|types)".*?</ul>', page, re.S)

    assert len(stats(index)) == 2
    assert stats(index) == stats(sources_page)

    source_total, table_total, countries = re.findall(r"<strong>([\d,]+)</strong>", stats(index)[0])
    totals = f"{source_total} public data sources and {table_total} tables from {countries} countries"
    parser = LinkAndAssetParser()
    parser.feed(index)
    for key in (("name", "description"), ("property", "og:description"), ("name", "twitter:description")):
        assert totals in parser.meta[key]
    site = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', index, re.S).group(1))
    assert site["@type"] == "WebSite"
    assert totals in site["description"]
    assert site["mainEntity"]["@type"] == "DataCatalog"
    assert totals in site["mainEntity"]["description"]

    sources_parser = LinkAndAssetParser()
    sources_parser.feed(sources_page)
    assert totals in sources_parser.meta[("name", "description")]


def test_pages_site_leaves_out_registry_fixtures(tmp_path: Path) -> None:
    from odd.source_coverage import is_fixture

    sources = load_sources(Path("registry/sources.yml"))
    fixtures = [source for source in sources if is_fixture(source.id)]
    assert fixtures
    assert len(published_sources(sources)) == len(sources) - len(fixtures)

    output_dir = load_pages_builder().build_site(tmp_path / "site")
    listing = (output_dir / "sources.html").read_text(encoding="utf-8")
    sitemap = (output_dir / "sitemap.xml").read_text(encoding="utf-8")
    for source in fixtures:
        page = site_source_page_path(source)
        assert not (output_dir / page).exists()
        assert page not in listing
        assert page not in sitemap
