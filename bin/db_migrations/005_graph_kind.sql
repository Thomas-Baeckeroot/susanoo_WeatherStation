-- How the measures of a sensor are averaged and drawn (chart.py, html/graph.js, index.html.py), curated on the
-- master like the settings of migration 004 (the remote sync does not copy it):
-- - NULL: values on a line, averaged per bucket, with their min-max band (every sensor until now).
-- - 'direction': directions in degrees, clockwise from the north (e.g. where the wind comes from). Averaged as
--   unit vectors (350° and 10° give 0°, not 180°), drawn as dots on a fixed compass scale (0 to 360°), each
--   dot paler as the directions it averages spread out; written as a compass point (NNO, 337°).
-- Changed with SQL, as the collector user (or root), e.g.:
--   UPDATE sensors SET graph_kind = 'direction' WHERE name = 'dv_wdir';
-- Read at each request: no restart. Without this migration, graphs are drawn as lines.
ALTER TABLE sensors
    ADD COLUMN IF NOT EXISTS graph_kind VARCHAR(16) NULL;

-- Wind directions of the stations read from the WeatherLink cloud (bin/db_weatherlink_sensors_example.sql).
-- Only when not set: a re-run never undoes a change
UPDATE sensors SET graph_kind = 'direction'
    WHERE sensor_type LIKE 'weatherlink:%:wind\_dir\_%' AND graph_kind IS NULL;
