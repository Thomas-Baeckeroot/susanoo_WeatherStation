-- Groups of the home page (index.html.py), curated on the master like the graph settings (the remote sync does
-- not copy them):
-- - sensors.home_group: the key of the sensor's group, NULL for the group of the sensors without one. The keys
--   outdoor, sun, wind, rain and technical are written in the page's language (catalogues of
--   src/main/py/public_html/i18n/, e.g. Outdoor, Sun, Wind, Rain, Technical in English), any other key as is (e.g.
--   'Greenhouse'; keys starting with '_' or 'u:' are the page's own, avoid them).
-- Groups are shown by the highest priority of their sensors, and folded when it is below 35; the sensors of a
-- group by priority. Each visitor may then reorder, fold or hide them in their own browser.
-- Changed with SQL, as the collector user (or root), e.g.:
--   UPDATE sensors SET home_group = 'rain' WHERE name = 'WaterRes';
-- Read at each request: no restart. Without this migration, the sensors are in one group, by priority.
ALTER TABLE sensors
    ADD COLUMN IF NOT EXISTS home_group VARCHAR(32) NULL;

-- The sensors of the Raspberry Pi stations, and the fields of the stations read from the WeatherLink cloud
-- (bin/db_weatherlink_sensors_example.sql). Only when not set: a re-run never undoes a change
UPDATE sensors SET home_group = 'outdoor'
    WHERE home_group IS NULL
      AND (name IN ('temp_ext', 'pressure')
           OR sensor_type LIKE 'weatherlink:%:temp' OR sensor_type LIKE 'weatherlink:%:temp@%'
           OR sensor_type LIKE 'weatherlink:%:temp\_out%'
           OR sensor_type LIKE 'weatherlink:%:hum' OR sensor_type LIKE 'weatherlink:%:hum@%'
           OR sensor_type LIKE 'weatherlink:%:hum\_out%'
           OR sensor_type LIKE 'weatherlink:%:bar\_sea\_level%'
           OR sensor_type LIKE 'weatherlink:%:bar' OR sensor_type LIKE 'weatherlink:%:bar@%'
           OR sensor_type LIKE 'weatherlink:%:dew\_point' OR sensor_type LIKE 'weatherlink:%:dew\_point@%');
UPDATE sensors SET home_group = 'sun'
    WHERE home_group IS NULL
      AND (name = 'lum_ext'
           OR sensor_type LIKE 'weatherlink:%:solar\_rad%' OR sensor_type LIKE 'weatherlink:%:uv\_index%');
UPDATE sensors SET home_group = 'wind'
    WHERE home_group IS NULL AND sensor_type LIKE 'weatherlink:%:wind\_%';
UPDATE sensors SET home_group = 'rain'
    WHERE home_group IS NULL AND (name = 'WaterRes' OR sensor_type LIKE 'weatherlink:%:rain%');
UPDATE sensors SET home_group = 'technical'
    WHERE home_group IS NULL
      AND (name IN ('CPU_temp', 'CPU_tmp1')
           OR sensor_type LIKE 'weatherlink:%:temp\_in%' OR sensor_type LIKE 'weatherlink:%:hum\_in%'
           OR sensor_type LIKE 'weatherlink:%:dew\_point\_in%'
           OR sensor_type LIKE 'weatherlink:%:battery\_percent%');
