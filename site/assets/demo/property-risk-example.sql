-- Direction sample: start from an Overture place, locate its county, then summarize NOAA risk history.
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

-- Pick one known property/place from Overture inside a tight review bbox.
WITH property AS (
  SELECT id,
         names.primary                    AS place_name,
         categories.primary               AS place_category,
         ST_X(ST_Centroid(geometry))      AS lon,
         ST_Y(ST_Centroid(geometry))      AS lat,
         geometry
  FROM odd.overturemaps.latest.place
  WHERE bbox.xmin <= -117.163
    AND bbox.xmax >= -117.163
    AND bbox.ymin <= 32.715
    AND bbox.ymax >= 32.715
  LIMIT 1
),
county AS (
  SELECT p.place_name,
         p.place_category,
         p.lon,
         p.lat,
         c.GEOID                          AS geoid,
         c.NAME                           AS county,
         c.STATE_NAME                     AS state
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
       c.place_category,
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
