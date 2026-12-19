# Runtime registry manifests

Open Data Duck no longer has to treat the compiled extension git SHA as the only source-registry freshness boundary.

## Coupling problem

DuckDB community installs an extension artifact built from the commit pinned in `duckdb/community-extensions/extensions/open_data_duck/description.yml`. If ODD merges source YAML after that pinned SHA, `INSTALL open_data_duck FROM community` can install a working engine with an older embedded registry.

That means a newly merged facade such as `odd.irs_soi.latest.individual_income_tax_zip_code_agi` can exist on ODD `main` while the community artifact still reports an older `open_data_duck_registry_source_count()` and cannot resolve the table.

## Runtime shape

The extension still ships with an embedded registry for offline and reproducible use. By default:

```sql
SELECT open_data_registry_source(); -- embedded
```

For freshness experiments, a compatible manifest can be supplied at runtime:

```sql
SET odd_registry_manifest_url = 'https://nikmarch.github.io/open-data-duck/registry/v1/sources.json';
SET odd_registry_manifest_json = '<published manifest JSON>';
SET odd_registry_mode = 'latest';

SELECT open_data_registry_source();
SELECT open_data_registry_version();
SELECT open_data_duck_registry_source_count();
```

`odd_registry_mode = 'embedded'` returns to the compiled fallback. `latest`, `pinned`, and `manifest` currently require `odd_registry_manifest_json`; the URL setting is recorded for introspection and cache identity.

## Compatibility rules

A runtime manifest must match the compiled registry schema version. Unsupported schema versions fail before exposing sources.

A manifest can also declare `required_capabilities`. This extension accepts only capabilities it already knows how to execute, such as `registry_v2`, SQL readers, reader options, table options, and API-key auth metadata. Unknown capabilities fail clearly instead of making an old binary pretend it can run new source mechanics.

Community descriptor bumps are still required for native engine changes, new replacement-scan behavior, new DuckDB settings, or source schemas that need capabilities unsupported by the installed extension. Runtime manifests are for compatible source/table metadata freshness, not for smuggling new C++ behavior into an old binary.
