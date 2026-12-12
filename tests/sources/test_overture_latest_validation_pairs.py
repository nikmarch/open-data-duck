from __future__ import annotations

import re
from pathlib import Path

from odd.registry import load_registry


REGISTRY_PATH = Path("registry/sources.yml")


def _overture_validations() -> dict[str, dict]:
    registry = load_registry(REGISTRY_PATH)
    source = next(source for source in registry["sources"] if source["id"] == "overture.maps.release")
    return {
        validation["id"]: validation
        for table in source["tables"]
        for validation in table.get("validations", [])
    }


def test_overture_latest_place_stac_rewrite_uses_single_escaped_regex() -> None:
    # YAML double-quoted blocks previously doubled the backslashes, so the
    # https://<bucket>.s3.<region>.amazonaws.com/ -> s3://<bucket>/ rewrite never
    # matched and read_parquet() saw an https glob the source PR gate rejects.
    direct_sql = _overture_validations()["odd.overturemaps.latest.place"]["direct_sql"]
    assert "'^https://([^.]+)\\.s3\\.[^/]+/'" in direct_sql
    assert "\\\\." not in direct_sql
    assert "'s3://\\1/'" in direct_sql
    assert "getvariable('s3_uri')" in direct_sql


def test_overture_latest_address_bbox_has_rows_in_pinned_and_latest_releases() -> None:
    # Samarkand (66.98E, 39.65N) has no Overture address rows, so the shared place/
    # building/segment bbox proved nothing for addresses. Downtown Fairbanks returns
    # the same first ten ids in 2026-10-21.0 and 2026-11-18.0.
    validation = _overture_validations()["odd.overturemaps.latest.address"]
    for sql in (validation["direct_sql"], validation["odd_sql"]):
        assert "bbox.xmin <= -147.716" in sql
        assert "bbox.xmax >= -147.722" in sql
        assert "bbox.ymin <= 64.845" in sql
        assert "bbox.ymax >= 64.841" in sql
        assert "66.981" not in sql
    assert re.search(r"Fairbanks", validation["description"])
