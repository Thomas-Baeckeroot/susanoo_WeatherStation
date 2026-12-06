-- Ends of the value scale of the graphs of a sensor (chart.py, html/graph.js), curated on the master like the
-- settings of migrations 004 and 005 (the remote sync does not copy them):
-- - sensors.graph_floor: the value at the bottom of the scale (NULL: fitted to the values), e.g. 0 for what is
--   never negative (rain, wind speed, sunlight): a day without rain is drawn at the bottom, not in the middle.
-- - sensors.graph_ceiling: the value at the top of the scale (NULL: fitted to the values), e.g. 100 for a
--   percentage.
-- A measure beyond them is still drawn: the scale then reaches it. graph_min_range (migration 004) widens the
-- scale upwards from a floor, downwards from a ceiling; with both, the scale is fixed (e.g. 0 to 100 %). The
-- large graphs end their scale on round values: a round floor or ceiling (0, 100) stays at their edge.
-- Changed with SQL, as the collector user (or root), e.g.:
--   UPDATE sensors SET graph_floor = 0, graph_ceiling = 100 WHERE name = 'dv_hum';
-- Read at each request: no restart. Without this migration, scales are fitted to the values.
ALTER TABLE sensors
    ADD COLUMN IF NOT EXISTS graph_floor   DOUBLE NULL,
    ADD COLUMN IF NOT EXISTS graph_ceiling DOUBLE NULL;

-- Never negative: the outdoor light of the Raspberry Pi stations, and the rain, sunlight, UV and wind speeds of
-- the stations read from the WeatherLink cloud (bin/db_weatherlink_sensors_example.sql); a console's battery
-- from 0 to 100 %. Only when not set: a re-run never undoes a change
UPDATE sensors SET graph_floor = 0
    WHERE graph_floor IS NULL
      AND (name = 'lum_ext'
           OR sensor_type LIKE 'weatherlink:%:rain%'
           OR sensor_type LIKE 'weatherlink:%:solar\_rad%'
           OR sensor_type LIKE 'weatherlink:%:uv\_index%'
           OR sensor_type LIKE 'weatherlink:%:wind\_speed%'
           OR sensor_type LIKE 'weatherlink:%:wind\_gust%'
           OR sensor_type LIKE 'weatherlink:%:battery\_percent%');
UPDATE sensors SET graph_ceiling = 100
    WHERE graph_ceiling IS NULL AND sensor_type LIKE 'weatherlink:%:battery\_percent%';
