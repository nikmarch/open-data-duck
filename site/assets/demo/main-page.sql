-- Real Open Data Duck demo: join NOAA storm events to Census county boundaries.
INSTALL open_data_duck FROM community;
LOAD open_data_duck;

LOAD spatial;
ATTACH ':memory:' AS odd (TYPE open_data_duck);

-- We do not know the exact source IDs yet, so search the catalog by words.
SELECT id,
       name,
       namespace
FROM odd.index
WHERE name ILIKE '%storm%'
   OR name ILIKE '%county%'
ORDER BY id;

-- Pin the public NOAA Storm Events release used in this demo.
SET VARIABLE noaa_storm_events_year = '2024';

-- Search table names until we find the NOAA detail table and Census county table.
SELECT table_reference,
       reader
FROM odd.tables
WHERE table_reference ILIKE '%storm_events_details%'
   OR table_reference ILIKE '%county_500k%'
ORDER BY table_reference;

-- Join NOAA events to Census counties by GEOID.
-- ODD hides the raw CSV and shapefile reader plumbing.
WITH storm_counties AS (
  SELECT lpad(CAST(state_fips AS VARCHAR), 2, '0') ||
         lpad(CAST(cz_fips AS VARCHAR), 3, '0') AS geoid,
         event_type,
         count(*) AS event_count
  FROM odd.noaa.latest.storm_events_details
  WHERE state IN ('ALASKA', 'TEXAS', 'CALIFORNIA')
    AND cz_type = 'C'
  GROUP BY geoid,
           event_type
)
SELECT c.state_name AS state,
       c.name       AS county,
       s.event_type  AS event_type,
       s.event_count,
       c.aland      AS land_area_m2
FROM storm_counties AS s
JOIN odd.census.latest.county_500k AS c
  ON c.geoid = s.geoid
ORDER BY s.event_count DESC,
         c.state_name,
         c.name
LIMIT 8;
