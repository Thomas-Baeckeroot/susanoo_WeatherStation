-- Display settings of the graphs of a sensor (chart.py, html/graph.js). Curated on the master, like sensor_label
-- and unit: the remote sync does not copy them from the Pis.
-- - sensors.graph_min_range: smallest height of the value scale, in the sensor's unit (NULL: fitted to the
--   values). A calm day of pressure (~4 hPa) would otherwise fill the whole height and look like a storm.
-- - sensors.graph_colour_scale: the colour bands drawn behind the curve (graph_colour_bands.scale), which
--   sensors of the same kind share. Per sensor, not per unit: CPU temperatures are in °C too.
-- - graph_colour_bands: one row per band of values, from_value (included) to to_value (excluded), NULL for no
--   bound. The colour is drawn as is: pick pale ones, the curve is drawn over them. Values without a band keep
--   the white background.
-- Changed with SQL, as the collector user (or root), e.g.:
--   UPDATE sensors SET graph_min_range = 5 WHERE name = 'WaterRes';
--   UPDATE graph_colour_bands SET colour = '#eeeeee' WHERE scale = 'outdoor_temp' AND from_value = 10;
-- The web server's CGI scripts read them at each request: no restart. Without this migration, graphs are drawn
-- without them.
CREATE TABLE IF NOT EXISTS graph_colour_bands (
    id          INT         NOT NULL AUTO_INCREMENT PRIMARY KEY,
    scale       VARCHAR(16) NOT NULL,
    from_value  DOUBLE      NULL,
    to_value    DOUBLE      NULL,
    colour      VARCHAR(32) NOT NULL,  -- CSS colour: #rgb, #rrggbb, a name, rgb() / hsl()
    INDEX graph_colour_bands_scale (scale)
);

ALTER TABLE sensors
    ADD COLUMN IF NOT EXISTS graph_min_range    DOUBLE      NULL,
    ADD COLUMN IF NOT EXISTS graph_colour_scale VARCHAR(16) NULL;

-- Outdoor temperature: the scale and its sensor. Only when absent: a re-run never undoes a change
INSERT INTO graph_colour_bands (scale, from_value, to_value, colour)
    SELECT scale, from_value, to_value, colour FROM (
                  SELECT 'outdoor_temp' AS scale, NULL AS from_value, -10 AS to_value, '#b9cbf0' AS colour
        UNION ALL SELECT 'outdoor_temp', -10, 0,    '#dcedfb'  -- light blue
        UNION ALL SELECT 'outdoor_temp', 0,   10,   '#ddf2d6'  -- green
        -- 10 to 20: white
        UNION ALL SELECT 'outdoor_temp', 20,  30,   '#fcf4c2'  -- yellow
        UNION ALL SELECT 'outdoor_temp', 30,  40,   '#fde0bd'  -- orange
        UNION ALL SELECT 'outdoor_temp', 40,  NULL, '#f9cbc7'  -- red
    ) AS defaults
    WHERE NOT EXISTS (SELECT 1 FROM graph_colour_bands WHERE scale = 'outdoor_temp');
UPDATE sensors SET graph_colour_scale = 'outdoor_temp' WHERE name = 'temp_ext' AND graph_colour_scale IS NULL;

-- Typical daily ranges on the NAS over a year: pressure 4 hPa (9.9 on 1 day in 10), outdoor temperature 12 °C
UPDATE sensors SET graph_min_range = 20 WHERE name = 'pressure' AND graph_min_range IS NULL;
UPDATE sensors SET graph_min_range = 10 WHERE name = 'temp_ext' AND graph_min_range IS NULL;
