from pathlib import Path

import yaml


WORKFLOW = Path(".github/workflows/MainDistributionPipeline.yml")
WINDOWS_WORKFLOW = Path(".github/workflows/windows-distribution.yml")
PAGES_WORKFLOW = Path(".github/workflows/pages.yml")
README = Path("README.md")


def test_extension_distribution_workflow_builds_linux_artifact() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "duckdb/extension-ci-tools/.github/workflows/_extension_distribution.yml@v2.0-cyanoptera" in workflow
    assert "duckdb_version: v2.0.0" in workflow
    assert "ci_tools_version: v2.0-cyanoptera" in workflow
    assert "extension_name: open_data_duck" in workflow
    assert "linux_arm64;linux_amd64_musl;linux_arm64_musl" in workflow
    assert "osx_amd64;osx_arm64;windows_amd64" in workflow
    assert "open_data_duck-v2.0.0-extension-linux_amd64" in workflow


def test_extension_distribution_workflow_smokes_downloaded_artifact() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "actions/download-artifact@v4" in workflow
    assert "duckdb-cli-linux-amd64.tar.gz" in workflow
    assert "custom-extension-repository/v2.0.0/linux_amd64" in workflow
    assert "open_data_duck.duckdb_extension.gz" in workflow
    assert "./duckdb -unsigned -noheader -csv :memory:" in workflow
    assert "FORCE INSTALL open_data_duck FROM './custom-extension-repository';" in workflow
    assert "LOAD open_data_duck;" in workflow
    assert "SELECT open_data_duck_ping();" in workflow
    assert "SELECT open_data_duck_registry_source_count() > 0;" in workflow
    assert "SELECT count(*) > 0 FROM open_data_sources();" in workflow
    assert "SELECT open_data_sql('overture.maps.release') LIKE '%FROM odd.overturemaps.latest.place%';" in workflow
    # Issue #1407: spatial facades must work with no certificate variables set.
    assert "env -u CURL_CA_BUNDLE -u SSL_CERT_FILE -u GDAL_CURL_CA_BUNDLE" in workflow
    assert "FROM odd.naturalearth_lakes.latest.lakes;" in workflow


def test_pages_workflow_publishes_custom_extension_repository() -> None:
    workflow = PAGES_WORKFLOW.read_text(encoding="utf-8")

    assert "duckdb-stable-build:" in workflow
    assert "duckdb/extension-ci-tools/.github/workflows/_extension_distribution.yml@v2.0-cyanoptera" in workflow
    assert "actions/download-artifact@v4" in workflow
    assert "open_data_duck-v2.0.0-extension-*" in workflow
    published = yaml.safe_load(workflow)["env"]["EXTENSION_PLATFORMS"].split()
    excluded = yaml.safe_load(workflow)["jobs"]["duckdb-stable-build"]["with"]["exclude_archs"].split(";")
    assert published == ["linux_amd64", "osx_arm64", "windows_amd64"]
    assert not set(published) & set(excluded)
    assert "_site/${CUSTOM_EXTENSION_REPO_PATH}/${DUCKDB_VERSION}/${platform}" in workflow
    assert "${EXTENSION_NAME}.duckdb_extension.gz" in workflow
    assert "extensions enabled before installing from this repository URL" in workflow
    assert "actions/upload-pages-artifact@v3" in workflow


def test_readme_describes_unsigned_extension_artifacts() -> None:
    readme = README.read_text(encoding="utf-8")

    assert "Quick start: install Open Data Duck" in readme
    assert "INSTALL open_data_duck FROM community;" in readme
    assert "install directly from nikmarch's temporary DuckDB custom extension repository" in readme
    assert "serves the newest published Open Data Duck build" in readme
    assert "not signed community" in readme
    assert "https://nikmarch.github.io/open-data-duck/extensions" in readme
    assert "v2.0.0/osx_arm64/open_data_duck.duckdb_extension.gz" in readme
    assert "v2.0.0/windows_amd64/open_data_duck.duckdb_extension.gz" in readme
    assert "open_data_duck.duckdb_extension.gz" in readme
    assert "FORCE INSTALL open_data_duck FROM 'https://nikmarch.github.io/open-data-duck/extensions';" in readme
    assert "latest repository build instead of the community build" in readme
    assert "duckdb -unsigned :memory:" in readme
    assert "INSTALL open_data_duck FROM community" in readme


CI_WORKFLOW = Path(".github/workflows/ci.yml")
SQLLOGICTEST_WORKFLOW = Path(".github/workflows/extension-sqllogictest.yml")


def test_ci_runs_pytest_in_parallel_and_cancels_stale_pr_runs() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "uv run pytest -n auto" in workflow
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in workflow


def test_sqllogictest_skips_source_only_pull_requests() -> None:
    workflow = SQLLOGICTEST_WORKFLOW.read_text(encoding="utf-8")
    pull_request = workflow.split("  push:", 1)[0]

    assert '"!registry/sources/**"' in pull_request
    assert '"!test/sql/sources/**"' in pull_request
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in workflow


def test_windows_workflow_builds_and_smokes_only_windows_x64() -> None:
    workflow = yaml.safe_load(WINDOWS_WORKFLOW.read_text(encoding="utf-8"))
    excluded = workflow["jobs"]["windows-build"]["with"]["exclude_archs"].split(";")
    smoke = "\n".join(step.get("run", "") for step in workflow["jobs"]["windows-smoke"]["steps"])

    assert "windows_amd64" not in excluded
    assert {"linux_amd64", "osx_arm64", "windows_arm64", "windows_amd64_mingw"} <= set(excluded)
    assert "SELECT open_data_duck_ping();" in smoke
    assert "ATTACH ':memory:' AS odd (TYPE open_data_duck);" in smoke
    assert "FROM odd.index;" in smoke
    # Ranged reads fail while the CDN serves two versions of the daily file.
    assert "SET force_download = true;" in smoke
    assert "FROM odd.ourairports.latest.airports;" in smoke
    # Issue #1407: spatial facades must work with CURL_SSL_BACKEND unset.
    assert "env -u CURL_SSL_BACKEND" in smoke
    assert "FROM odd.naturalearth_lakes.latest.lakes;" in smoke


def test_windows_workflow_runs_on_main_and_skips_source_only_pull_requests() -> None:
    # PyYAML reads the bare `on` key as the boolean True.
    triggers = yaml.safe_load(WINDOWS_WORKFLOW.read_text(encoding="utf-8"))[True]
    paths = triggers["pull_request"]["paths"]

    assert triggers["push"] == {"branches": ["main"]}
    assert {"src/**", "CMakeLists.txt", "Makefile", "extension_config.cmake"} <= set(paths)
    assert not [path for path in paths if path.startswith(("registry", "test"))]


def test_distribution_build_skips_disk_cleanup() -> None:
    assert "run_disk_clean_step: false" in WORKFLOW.read_text(encoding="utf-8")
