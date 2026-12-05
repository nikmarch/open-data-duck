# DuckDB community-extensions submission notes

Copy the descriptor at `docs/community-extensions/open_data_duck/description.yml` to
`duckdb/community-extensions/extensions/open_data_duck/description.yml` when opening
the upstream community-extensions PR.

## Pinned source

The descriptor currently pins `nikmarch/open-data-duck` at:

```text
644d878982c3719e49bb5ea3be036e9aa61321e0
```

Refresh `repo.ref` to the exact full commit SHA being submitted before opening or
updating the upstream PR. The descriptor itself is submission paperwork; DuckDB's
community repository builds the source commit named by `repo.ref`.

## Community descriptor coverage

The descriptor fills the community-extensions fields used by existing descriptors:

- `extension.name`: `open_data_duck`
- `extension.description`: DuckDB-native validated query facade for authoritative public datasets
- `extension.version`: `0.1.0`
- `extension.language`: `C++`
- `extension.build`: `cmake`
- `extension.license`: `MIT`
- `extension.maintainers`: `nikmarch`
- `extension.use_merged_vcpkg_manifest`: `true`
- `repo.github`: `nikmarch/open-data-duck`
- `repo.ref`: the pinned source commit above
- `docs.hello_world`: real `open_data_duck` functions and attached-catalog surfaces only
- `docs.extended_description`: scope, API, and pre-community bridge context

## Community build target and platform scope

The DuckDB community-extensions repository currently defaults to DuckDB `v2.0.1`
for `build.yml`. Open Data Duck's pre-community custom repository is still proved
against DuckDB `v2.0.0`, so the upstream community PR is the required `v2.0.1`
build proof before the install docs can move out of future tense.

The first community descriptor keeps the same proven platform scope as the current
pre-community release workflow: Linux x64 and macOS arm64. Other platforms stay
excluded until their extension-distribution builds and smoke tests are proven.

Excluded platforms in the descriptor:

```text
linux_arm64;linux_amd64_musl;linux_arm64_musl;osx_amd64;windows_amd64;windows_arm64;windows_amd64_mingw;wasm_mvp;wasm_eh;wasm_threads
```

## API and network readiness

Community hello-world SQL intentionally uses only the current implemented API:

```sql
INSTALL open_data_duck FROM community;
LOAD open_data_duck;

SELECT open_data_duck_ping();
SELECT count(*) > 0 FROM open_data_sources();

ATTACH ':memory:' AS odd (TYPE open_data_duck);
SELECT id, name, namespace
FROM odd.index
WHERE name ILIKE '%building%'
LIMIT 5;
```

It does not mention unimplemented helpers such as `open_data_table(...)` or
`open_data_read(...)`.

Normal descriptor checks stay offline. Public network access happens only when
users query source-backed facades or execute emitted recipes that touch upstream
public data services.

## Local checks before upstream PR

Run these in this repository before copying the descriptor upstream:

```bash
uv run --extra dev pytest tests/test_community_extension_submission.py tests/test_extension_distribution_workflow.py tests/test_documentation_contract.py
uv run --extra dev odd validate
uv run --extra dev pytest
```

For native/community confidence, use the existing extension checks when the local
host has the DuckDB build toolchain and submodules ready:

```bash
git submodule update --init --recursive
make test-extension-sql
```

A full `duckdb/community-extensions` CI run still happens in the upstream PR. This
repo keeps the descriptor, pinned source, platform caveats, and offline acceptance
checks ready for that PR without pretending the extension is already signed by the
community repository.
