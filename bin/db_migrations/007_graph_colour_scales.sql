-- More colour scales for the graphs (graph_colour_bands, migration 004), pale colours behind the curve, from
-- value (included) to value (excluded):
-- - pressure (sea level, hPa), after the dial of an aneroid barometer: below 985 storm (blue), 985-1005 rain
--   (light blue), 1005-1020 changeable (white), 1020-1035 fair (yellow), from 1035 very dry (orange).
-- - humidity (outdoor relative humidity, %): below 30 dry (yellow), 30-70 white, 70-90 humid (light blue), from
--   90 near saturation, fog or dew (blue).
-- - uv_index: the WHO categories and colours: below 3 low (green), 3-6 moderate (yellow), 6-8 high (orange),
--   8-11 very high (red), from 11 extreme (violet).
-- - battery (%): below 20 low (red), from 80 high (yellow; a lithium battery lasts longer between them).
-- Each scale only when absent, and given to a sensor only when it has none: a re-run never undoes a change.
-- Changed with SQL, as the collector user (or root), e.g.:
--   UPDATE graph_colour_bands SET from_value = 1000 WHERE scale = 'pressure' AND from_value = 1005;
--   UPDATE sensors SET graph_colour_scale = 'humidity' WHERE name = 'dv_hin';
INSERT INTO graph_colour_bands (scale, from_value, to_value, colour)
    SELECT scale, from_value, to_value, colour FROM (
                  SELECT 'pressure' AS scale, NULL AS from_value, 985 AS to_value, '#b9cbf0' AS colour  -- blue
        UNION ALL SELECT 'pressure', 985,  1005, '#dcedfb'  -- light blue
        -- 1005 to 1020: white
        UNION ALL SELECT 'pressure', 1020, 1035, '#fcf4c2'  -- yellow
        UNION ALL SELECT 'pressure', 1035, NULL, '#fde0bd'  -- orange
    ) AS defaults
    WHERE NOT EXISTS (SELECT 1 FROM graph_colour_bands WHERE scale = 'pressure');
INSERT INTO graph_colour_bands (scale, from_value, to_value, colour)
    SELECT scale, from_value, to_value, colour FROM (
                  SELECT 'humidity' AS scale, NULL AS from_value, 30 AS to_value, '#fcf4c2' AS colour  -- yellow
        -- 30 to 70: white
        UNION ALL SELECT 'humidity', 70, 90,   '#dcedfb'  -- light blue
        UNION ALL SELECT 'humidity', 90, NULL, '#b9cbf0'  -- blue
    ) AS defaults
    WHERE NOT EXISTS (SELECT 1 FROM graph_colour_bands WHERE scale = 'humidity');
INSERT INTO graph_colour_bands (scale, from_value, to_value, colour)
    SELECT scale, from_value, to_value, colour FROM (
                  SELECT 'uv_index' AS scale, NULL AS from_value, 3 AS to_value, '#ddf2d6' AS colour  -- green
        UNION ALL SELECT 'uv_index', 3,  6,    '#fcf4c2'  -- yellow
        UNION ALL SELECT 'uv_index', 6,  8,    '#fde0bd'  -- orange
        UNION ALL SELECT 'uv_index', 8,  11,   '#f9cbc7'  -- red
        UNION ALL SELECT 'uv_index', 11, NULL, '#e8d9f3'  -- violet
    ) AS defaults
    WHERE NOT EXISTS (SELECT 1 FROM graph_colour_bands WHERE scale = 'uv_index');
INSERT INTO graph_colour_bands (scale, from_value, to_value, colour)
    SELECT scale, from_value, to_value, colour FROM (
                  SELECT 'battery' AS scale, NULL AS from_value, 20 AS to_value, '#f9cbc7' AS colour  -- red
        -- 20 to 80: white
        UNION ALL SELECT 'battery', 80, NULL, '#fcf4c2'  -- yellow
    ) AS defaults
    WHERE NOT EXISTS (SELECT 1 FROM graph_colour_bands WHERE scale = 'battery');

-- The sensors: the pressure of the Raspberry Pi stations, and the fields of the stations read from the
-- WeatherLink cloud (bin/db_weatherlink_sensors_example.sql): sea-level pressure ('bar' on older consoles; not
-- bar_absolute, at the station's altitude), outdoor humidity (not hum_in), UV index, console battery
UPDATE sensors SET graph_colour_scale = 'pressure'
    WHERE graph_colour_scale IS NULL
      AND (name = 'pressure'
           OR sensor_type LIKE 'weatherlink:%:bar\_sea\_level%'
           OR sensor_type LIKE 'weatherlink:%:bar' OR sensor_type LIKE 'weatherlink:%:bar@%');
UPDATE sensors SET graph_colour_scale = 'humidity'
    WHERE graph_colour_scale IS NULL
      AND (sensor_type LIKE 'weatherlink:%:hum' OR sensor_type LIKE 'weatherlink:%:hum@%'
           OR sensor_type LIKE 'weatherlink:%:hum\_out%');
UPDATE sensors SET graph_colour_scale = 'uv_index'
    WHERE graph_colour_scale IS NULL AND sensor_type LIKE 'weatherlink:%:uv\_index%';
UPDATE sensors SET graph_colour_scale = 'battery'
    WHERE graph_colour_scale IS NULL AND sensor_type LIKE 'weatherlink:%:battery\_percent%';
