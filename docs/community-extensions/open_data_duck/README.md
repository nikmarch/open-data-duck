# DuckDB community extension submission

This directory contains ready-to-copy submission material for DuckDB's community extension repository.

Target upstream path:

```text
duckdb/community-extensions/extensions/open_data_duck/description.yml
```

Before opening or refreshing the upstream PR:

1. Make sure the Open Data Duck commit to submit is pushed and green.
2. Refresh `repo.ref` in `description.yml` to the full commit SHA being submitted.
3. Recheck DuckDB community-extensions' current `build.yml` target. It is `v2.0.1` at the time this draft was prepared, while the pre-community custom repository is still `v2.0.0`.
4. Re-run the descriptor tests:

```text
uv run --extra dev pytest tests/test_community_extension_submission.py
```

Until DuckDB accepts and signs the community extension, keep the GitHub Pages custom extension repository as the normal pre-community install bridge:

```sql
FORCE INSTALL open_data_duck FROM 'https://nikmarch.github.io/open-data-duck/extensions';
LOAD open_data_duck;
```
