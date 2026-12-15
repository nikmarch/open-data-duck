from __future__ import annotations

import shutil
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from odd.registry_model import load_sources
from odd.registry_renderers import (
    render_site_index_html,
    render_site_robots_txt,
    render_site_sitemap_xml,
    render_site_source_page_html,
    render_site_sources_html,
    site_source_page_path,
)
SITE_SOURCE = ROOT / "site"
BRAND_SOURCE = ROOT / "docs" / "assets" / "brand"
REGISTRY = ROOT / "registry" / "sources.yml"


def build_site(output_dir: Path = ROOT / "_site") -> Path:
    if output_dir.exists():
        shutil.rmtree(output_dir)

    shutil.copytree(SITE_SOURCE, output_dir)
    sources = load_sources(REGISTRY)
    index_html = render_site_index_html(sources)
    (output_dir / "index.html").write_text(index_html, encoding="utf-8")
    sources_html = render_site_sources_html(sources)
    (output_dir / "sources.html").write_text(sources_html, encoding="utf-8")
    for source in sources:
        page = output_dir / site_source_page_path(source)
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(render_site_source_page_html(source), encoding="utf-8")
    (output_dir / "sitemap.xml").write_text(render_site_sitemap_xml(sources), encoding="utf-8")
    (output_dir / "robots.txt").write_text(render_site_robots_txt(), encoding="utf-8")
    shutil.copytree(BRAND_SOURCE, output_dir / "assets" / "brand")
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")
    return output_dir


if __name__ == "__main__":
    build_site()
