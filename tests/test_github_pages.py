from __future__ import annotations

import importlib.util
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

from odd.registry import load_sources, render_site_index_html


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


def test_pages_builder_publishes_static_site_with_brand_assets(tmp_path: Path) -> None:
    builder = load_pages_builder()
    output_dir = builder.build_site(tmp_path / "site")

    index = output_dir / "index.html"
    assert index.exists()
    assert (output_dir / "styles.css").exists()
    assert not (output_dir / "terminal.js").exists()
    assert not (output_dir / "demo-recipes.json").exists()
    assert (output_dir / ".nojekyll").exists()
    assert (output_dir / "assets" / "demo" / "odd-noaa-join.webm").exists()
    assert (output_dir / "assets" / "demo" / "odd-noaa-join.sql").exists()

    parser = LinkAndAssetParser()
    parser.feed(index.read_text(encoding="utf-8"))

    assert "assets/brand/odd-wordmark.svg" in parser.assets
    assert "assets/brand/odd-icon.svg" in parser.assets
    assert (output_dir / "assets" / "brand" / "odd-wordmark.svg").exists()
    assert (output_dir / "assets" / "brand" / "odd-icon.svg").exists()
    assert parser.scripts == set()
    assert "#real-work-demo" in parser.links
    assert "#plugin-api" in parser.links
    assert "#source-catalog" in parser.links
    assert "#try-it" not in parser.links
    assert "#workflow" not in parser.links
    assert "https://github.com/nikmarch/open-data-duck" in parser.links
    assert "#source-catalog" in parser.links


def test_pages_plugin_api_direction_is_static() -> None:
    index = render_site_index_html(load_sources(Path("registry/sources.yml")))
    styles = Path("site/styles.css").read_text(encoding="utf-8")
    parser = LinkAndAssetParser()
    parser.feed(index)

    assert "id=\"plugin-api\"" in index
    assert "Plugin API direction" in index
    assert "INSTALL open_data_duck;" in index
    assert "LOAD open_data_duck;" in index
    assert "SET s3_region" not in index
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in index
    assert "FROM odd.index" in index
    assert "name ILIKE '%building%'" in index
    assert "alaska building" not in index
    assert "FROM odd.tables" in index
    assert "replacement scan" in index
    assert "source-specific reader setup" in index
    assert "FROM odd.overturemaps.latest.building" in index
    assert "odd.overturemaps.latest.buildings" not in index
    assert "No fake terminal" in index
    assert parser.scripts == set()
    assert parser.examples == set()
    assert "terminal.js" not in index
    assert "demo-recipes.json" not in index
    assert "Demo playback" not in index
    assert "Try the terminal" not in index
    assert "<iframe" not in index
    assert "<canvas" not in index
    assert "@keyframes terminal-type" not in styles


def test_pages_real_work_demo_is_static_and_uses_odd_facades() -> None:
    index = render_site_index_html(load_sources(Path("registry/sources.yml")))
    parser = LinkAndAssetParser()
    parser.feed(index)

    assert "id=\"real-work-demo\"" in index
    assert "Real work demo" in index
    assert "assets/demo/odd-noaa-join.webm" in index
    assert "assets/demo/odd-noaa-join-poster.svg" in index
    assert "assets/demo/odd-noaa-join.sql" in index
    assert "assets/demo/odd-noaa-join-transcript.txt" in index
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in index
    assert "FROM odd.tables" in index
    assert "JOIN odd.noaa.latest.storm_events_fatalities" in index
    assert "odd.noaa.latest.storm_events_details" in index
    assert "odd.noaa.latest.storm_events_fatalities" in index
    assert "source CSV paths stay behind the plugin" in index
    assert "terminal.js" not in index
    assert "demo-recipes.json" not in index
    assert "assets/demo/odd-noaa-join.sql" in parser.links
    assert "assets/demo/odd-noaa-join-transcript.txt" in parser.links

    sql = Path("site/assets/demo/odd-noaa-join.sql").read_text(encoding="utf-8")
    transcript = Path("site/assets/demo/odd-noaa-join-transcript.txt").read_text(encoding="utf-8")
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in sql
    assert "FROM odd.index" in sql
    assert "FROM odd.tables" in sql
    assert "JOIN odd.noaa.latest.storm_events_fatalities" in sql
    assert "FROM read_csv" not in sql
    assert "read_csv(" not in sql
    assert "CALIFORNIA   Excessive Heat" in transcript


def test_pages_site_is_rendered_from_split_registry() -> None:
    sources = load_sources(Path("registry/sources.yml"))
    index = render_site_index_html(sources)

    assert "Generated queryable table refs from registry/sources/" in index
    assert "Source and table metadata rendered from split registry files" in index
    assert "odd.local.anchorage.building_permits" not in index


def test_pages_catalog_includes_registry_table_metadata() -> None:
    index = render_site_index_html(load_sources(Path("registry/sources.yml")))

    assert "id=\"source-catalog\"" in index
    assert "U.S. Census cartographic county boundary files" in index
    assert "odd.census.latest.county_20m" in index
    assert "Ask for: year, scale, state filter, GEOID join key" in index
    assert "Warnings: Large global table; always use tight bbox filters." in index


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


def test_pages_staging_workflow_deploys_labeled_pr_to_shared_path() -> None:
    workflow = Path(".github/workflows/pages-staging.yml").read_text(encoding="utf-8")

    assert "pull_request_target:" in workflow
    assert "types: [labeled, synchronize, reopened]" in workflow
    assert "STAGING_LABEL: staging" in workflow
    assert "github.event.pull_request.head.repo.full_name == github.repository" in workflow
    assert "contains(github.event.pull_request.labels.*.name, 'staging')" in workflow
    assert "Check out staging source" in workflow
    assert "path: staging-source" in workflow
    assert "PAGES_BASE_URL: https://nikmarch.github.io/open-data-duck" in workflow
    assert "staging-preview:" in workflow
    assert "Build PR site under /staging/" in workflow
    assert "module.build_site(Path(\"_site/staging\"))" in workflow
    assert "Preserve current extension repository" in workflow
    assert "${PAGES_BASE_URL}/${CUSTOM_EXTENSION_REPO_PATH}" in workflow
    assert "actions/upload-pages-artifact@v3" in workflow
    assert "actions/deploy-pages@v4" in workflow
    assert "Upsert staging preview comment" in workflow
    assert "<!-- odd-pages-staging-preview -->" in workflow
    assert "This is a shared staging path" in workflow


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
