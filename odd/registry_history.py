"""Registry source history derived from git.

The Pages site shows when each source joined the registry. That date is taken from
the first commit that added `registry/sources/<id>.yml`, so source PRs never have
to fill in a date field by hand.
"""

from __future__ import annotations

import subprocess
from pathlib import Path


def source_added_dates(repo_root: Path, sources_dir: str = "registry/sources") -> dict[str, str]:
    """Map source id -> ISO date (`YYYY-MM-DD`) of the commit that first added its file.

    Returns an empty mapping when git or history is unavailable (shallow clone, tarball,
    non-repo checkout) so the site still builds in whatever order the registry provides.
    """
    try:
        completed = subprocess.run(
            [
                "git",
                "log",
                "--diff-filter=A",
                "--name-only",
                "--format=%x00%cs",
                "--",
                sources_dir,
            ],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return {}
    return parse_added_dates_log(completed.stdout, sources_dir)


def parse_added_dates_log(log_output: str, sources_dir: str = "registry/sources") -> dict[str, str]:
    """Parse `git log --diff-filter=A --name-only --format=%x00%cs` output.

    `git log` lists newest commits first; a file can only be added once per history
    line, but renames/re-adds keep the oldest (first) add to be safe.
    """
    prefix = sources_dir.rstrip("/") + "/"
    added: dict[str, str] = {}
    current_date = ""
    for line in log_output.splitlines():
        if line.startswith("\x00"):
            current_date = line[1:].strip()
            continue
        path = line.strip()
        if not path.startswith(prefix) or not path.endswith(".yml"):
            continue
        source_id = path[len(prefix) : -len(".yml")]
        if current_date:
            added[source_id] = current_date
    return added
