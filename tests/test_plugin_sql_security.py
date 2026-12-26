from __future__ import annotations

from pathlib import Path


CPP_SOURCE = Path("src/open_data_duck_extension.cpp")
SECURITY_DOC = Path("docs/plugin-sql-security.md")


def test_source_controlled_sql_uses_separate_connection_and_not_caller_session_functions() -> None:
    source = CPP_SOURCE.read_text(encoding="utf-8")

    assert "RunSourceControlledSql" in source
    assert "Connection connection(DatabaseInstance::GetDatabase(context));" in source
    assert 'RunSourceControlledSql(context, source, "release resolution", source.latest_resolve_sql)' in source
    assert 'RunSourceControlledSql(context, source, "table discovery", sql)' in source
    assert '"getvariable"' in source
    assert '"duckdb_secrets"' in source


def test_source_controlled_sql_installs_on_caller_and_loads_inside_isolated_instance() -> None:
    source = CPP_SOURCE.read_text(encoding="utf-8")

    assert "for (auto &extension : source.extensions)" in source
    assert "ValidateExtensionIdentifier(source.id, \"name\", extension.name)" in source
    assert "ValidateExtensionIdentifier(source.id, \"repository\", extension.repository)" in source
    assert 'install_sql += " FROM " + repository_name' in source
    # INSTALL writes the extension directory, so it runs on the caller's database;
    # LOAD only reads the installed file and runs where the source SQL runs.
    assert "install_connection.Query(install_sql)" in source
    assert 'target.Query("LOAD " + extension_name)' in source
    assert "could not load DuckDB extension" in source


def test_source_controlled_sql_guard_blocks_secret_and_mutating_tokens() -> None:
    source = CPP_SOURCE.read_text(encoding="utf-8")

    for token in (
        "attach",
        "load",
        "install",
        "create",
        "copy",
        "set",
        "reset",
        "pragma",
        "getvariable",
        "current_setting",
        "duckdb_settings",
        "duckdb_secrets",
    ):
        assert f'"{token}"' in source
    assert "must be a single statement" in source
    assert "must be a SELECT query" in source


def test_source_sql_security_doc_explains_boundary() -> None:
    doc = SECURITY_DOC.read_text(encoding="utf-8")
    readme = Path("README.md").read_text(encoding="utf-8")

    assert "own in-memory DuckDB instance" in doc
    assert "separate DuckDB connection" not in doc
    assert "lock_configuration" in doc
    assert "odd_test_skip_sql_policy" in doc
    assert "only `LOAD` runs in the isolated instance" in doc
    assert "attach new databases" in doc
    assert "mutate caller state" in doc
    assert "session/secret inspection APIs" in doc
    assert "single `SELECT`/`WITH` query" in doc
    assert "docs/plugin-sql-security.md" in readme


def test_sandbox_test_hooks_only_in_the_sqllogictest_build() -> None:
    """`odd_test_skip_sql_policy` exists only behind -DODD_TEST_HOOKS; the distributed artifact never has it."""
    cmake = Path("CMakeLists.txt").read_text(encoding="utf-8")
    makefile = Path("Makefile").read_text(encoding="utf-8")
    extension = Path("src/open_data_duck_extension.cpp").read_text(encoding="utf-8")
    sandbox_test = Path("test/sql/source_sql_sandbox.test").read_text(encoding="utf-8")
    distribution = Path(".github/workflows/MainDistributionPipeline.yml").read_text(encoding="utf-8")
    pages = Path(".github/workflows/pages.yml")

    assert 'option(ODD_TEST_HOOKS "Compile Open Data Duck test-only hooks" OFF)' in cmake
    assert "test-extension-sql: EXT_FLAGS += -DODD_TEST_HOOKS=ON" in makefile
    assert "test-extension-sql: export ODD_TEST_HOOKS = 1" in makefile
    assert "#ifdef ODD_TEST_HOOKS" in extension
    assert extension.count("odd_test_skip_sql_policy") == 1
    assert "require-env ODD_TEST_HOOKS" in sandbox_test
    assert "ODD_TEST_HOOKS" not in distribution
    if pages.exists():
        assert "ODD_TEST_HOOKS" not in pages.read_text(encoding="utf-8")


def test_sandbox_source_lists_what_it_closes_and_carries() -> None:
    sandbox = Path("src/source_sql_sandbox.cpp").read_text(encoding="utf-8")
    extension = Path("src/open_data_duck_extension.cpp").read_text(encoding="utf-8")

    for closed in (
        '"autoload_known_extensions", Value::BOOLEAN(false)',
        '"autoinstall_known_extensions", Value::BOOLEAN(false)',
        '"allow_persistent_secrets", Value::BOOLEAN(false)',
        "SET allowed_configs = ['force_download']",
        "SET lock_configuration = true",
        "use_temporary_directory = false",
        "class SandboxLocalFileSystem : public LocalFileSystem",
    ):
        assert closed in sandbox, closed
    # Carried settings are transport and extension-location only, never data.
    carried = sandbox[sandbox.index("CARRIED_SETTINGS[] = {") : sandbox.index("};", sandbox.index("CARRIED_SETTINGS[] = {"))]
    for name in ("extension_directory", "allow_unsigned_extensions", "ca_cert_file", "http_proxy"):
        assert f'"{name}"' in carried, name
    for forbidden in ("s3_", "secret", "variable", "search_path", "enable_external_access", "disabled_filesystems"):
        assert forbidden not in carried, forbidden
    # Discovery SQL runs through the sandbox; INSTALL stays on the caller.
    assert "auto &sandbox = SourceSqlSandbox::Get(context);" in extension
    assert "Connection install_connection(DatabaseInstance::GetDatabase(context));" in extension
