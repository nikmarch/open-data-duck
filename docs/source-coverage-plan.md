# Source coverage plan

This plan tells the source scout what to look for next. ODD has a lot of US federal data and very little from elsewhere. Several domains have no sources at all.

The plan data is in [`source-coverage.yml`](source-coverage.yml). To see current coverage, run:

```
uv run python scripts/source_coverage.py
```

The report counts sources by domain and geography. It prints the wanted topics that are still open, then the domains the scout should work on next.

## How the scout uses this

1. Run `scripts/source_coverage.py` at the start of every run.
2. If the report has a `Wanted first` section, take its first topic. Do not pick from `Scout next` while a wanted topic is open and not blocked.
3. Otherwise pick from the first domain in `Scout next`. Start with the named candidates in `source-coverage.yml`.
4. Skip closed families unless the candidate adds a new grain, geography, or time range. Wanted topics are exempt.
5. In every new issue, name the closest existing ODD source and say what the new source adds. If it adds nothing, don't file the issue.
6. Every source carries `categories` (1-3, primary first) from the domain list in `source-coverage.yml`; the report counts the primary one. Every source also carries `geography`, the places its data covers as ISO 3166 codes; it feeds the map on the sources page, and its rules are in `schema/source.schema.json`. If the source id does not match a geography prefix in `classify`, add the prefix in the same PR as the source.

## Wanted topics

A wanted topic is a question a data user cannot answer from ODD today. The list is `wanted` in `source-coverage.yml`, in priority order. Each item says who wants it, why, which candidates to try, and which source ids would settle it (`satisfied_by`).

- A topic is done when one of its `satisfied_by` sources is in the registry and can be queried. `metadata-only` and `connector-blocked` sources do not count. Done topics leave the report without anyone editing the list.
- If the source gets a different id, update `satisfied_by` in the same PR.
- If every candidate is blocked (key required, no stable URL, license), say so in the issue and move to the next topic.
- To ask for a topic, add an item with `topic`, `wanted_by`, `why`, `satisfied_by` and `candidates`. Put it where it belongs in the order.

## Geography mix for new sources

These targets are for new sources, not a quota on the whole registry.

- US national: 30% or less
- Other developed countries (G7, EU, OECD): about 35%
- Global: about 20%
- Emerging countries' national data (Brazil, India, Mexico, Africa): about 15%
- City: only famous benchmark datasets

## Domain priorities

P1 domains have no sources, or almost none:

- Crime and justice
- Trade
- Elections
- Property and housing
- Conflict and humanitarian data

P2 domains are thin:

- National statistics outside the US
- Education
- Agriculture and food
- Global energy
- Oceans and marine

P3 domains already have good coverage. The scout files here only for a clear gap.

## Closed families

- `census.cartographic.`: boundaries already cover state through block group
- `bls.`: six series families already, and FRED republishes most of the rest
- `openfda.`: the main endpoints are already integrated
- `aws.noaa-`: three station families already
- `treasury.fiscaldata.`: the main datasets are already integrated

## Known overlaps

These are not bugs, but users need to know which source to pick. The table `warnings` should say which one to prefer.

- Boundaries: Census cartographic, TIGERweb, Natural Earth admin1, Overture `division_area`
- Place names: GeoNames, USGS GNIS, Census Gazetteer, Natural Earth populated places, Overture `place`
- Buildings: Overture `building`, VIDA Google+Microsoft buildings
- Storms: NOAA SPC reports and NCEI Storm Events
- Economic series: FRED, BLS, BEA
