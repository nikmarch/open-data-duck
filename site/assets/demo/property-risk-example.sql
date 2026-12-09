-- Direction sample: start from a reviewed property point, locate its county, then summarize NOAA risk history.
INSTALL open_data_duck FROM community;
LOAD open_data_duck;
LOAD spatial;

ATTACH ':memory:' AS odd (TYPE open_data_duck);

-- Discover the source families behind the workflow.
SELECT id,
       name,
       namespace
FROM odd.index
WHERE name ILIKE '%overture%'
   OR name ILIKE '%storm%'
   OR name ILIKE '%county%'
ORDER BY id;

-- Discover the facade tables we need.
SELECT table_reference,
       reader
FROM odd.tables
WHERE table_reference IN (
  'odd.overturemaps.latest.place',
  'odd.census.latest.county_500k',
  'odd.noaa.latest.storm_events_details'
)
ORDER BY table_reference;

-- Overture should provide this point from a place/address lookup.
-- For this runnable sample, use a known Houston property point directly.
SET VARIABLE noaa_storm_events_year = '2024';

WITH property AS (
  SELECT 'Houston sample property' AS place_name,
         -95.3698::DOUBLE         AS lon,
          29.7604::DOUBLE         AS lat
),
county AS (
  SELECT p.place_name,
         p.lon,
         p.lat,
         c.GEOID                  AS geoid,
         c.NAME                   AS county,
         c.STATE_NAME             AS state
  FROM property AS p
  JOIN odd.census.latest.county_500k AS c
    ON ST_Intersects(c.geom, ST_Point(p.lon, p.lat))
),
storm_history AS (
  SELECT lpad(CAST(state_fips AS VARCHAR), 2, '0') ||
         lpad(CAST(cz_fips AS VARCHAR), 3, '0') AS geoid,
         event_type,
         count(*)                              AS event_count,
         sum(injuries_direct + deaths_direct)  AS direct_harm_count
  FROM odd.noaa.latest.storm_events_details
  WHERE cz_type = 'C'
  GROUP BY geoid,
           event_type
)
SELECT c.place_name,
       c.county,
       c.state,
       h.event_type,
       h.event_count,
       h.direct_harm_count
FROM county AS c
JOIN storm_history AS h
  ON h.geoid = c.geoid
ORDER BY h.event_count DESC
LIMIT 10;
