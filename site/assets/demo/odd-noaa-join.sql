-- Real Open Data Duck demo: research NOAA storm-event tables, then join them.
-- Start DuckDB with unsigned extensions enabled while ODD is pre-community.
FORCE INSTALL open_data_duck FROM 'https://nikmarch.github.io/open-data-duck/extensions';
LOAD open_data_duck;

ATTACH ':memory:' AS odd (TYPE open_data_duck);

-- Research the registry from SQL.
SELECT id, name, namespace
FROM odd.index
WHERE id = 'noaa.ncei.storm-events';

-- Pin the public NOAA Storm Events release used in this demo.
SET VARIABLE noaa_storm_events_year = '2024';

-- Discover the queryable facade tables exposed by that source.
SELECT table_reference, reader
FROM odd.tables
WHERE table_reference IN (
  'odd.noaa.latest.storm_events_details',
  'odd.noaa.latest.storm_events_fatalities'
)
ORDER BY table_reference;

-- Join two ODD facade tables. No read_csv path plumbing in user SQL.
SELECT d.state,
       d.event_type,
       count(*) AS fatality_rows,
       CAST(sum(CASE WHEN f.fatality_age IS NOT NULL THEN 1 ELSE 0 END) AS BIGINT) AS with_age
FROM odd.noaa.latest.storm_events_details AS d
JOIN odd.noaa.latest.storm_events_fatalities AS f
  ON d.event_id = f.event_id
WHERE d.state IN ('ALASKA', 'TEXAS', 'CALIFORNIA')
GROUP BY d.state, d.event_type
ORDER BY fatality_rows DESC, d.state, d.event_type
LIMIT 8;
