# Source coverage plan

This plan tells the source scout what to look for next. ODD has a lot of US federal data and very little from elsewhere. Several domains have no sources at all.

The plan data is in [`source-coverage.yml`](source-coverage.yml). To see current coverage, run:

```
uv run python scripts/source_coverage.py
```

The report counts sources by domain and geography. It also prints the domains the scout should work on next.

## How the scout uses this

1. Run `scripts/source_coverage.py` at the start of every run.
2. Pick from the first domain in `Scout next`. Start with the named candidates in `source-coverage.yml`.
3. Skip closed families unless the candidate adds a new grain, geography, or time range.
4. In every new issue, name the closest existing ODD source and say what the new source adds. If it adds nothing, don't file the issue.
5. If the source id does not match a prefix in `classify`, add the prefix in the same PR as the source.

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
