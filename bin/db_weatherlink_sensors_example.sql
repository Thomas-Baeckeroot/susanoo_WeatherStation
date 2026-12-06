-- Sensors of a Davis station read from the WeatherLink cloud (src/main/py/weatherlink.py): example for a Vantage
-- Pro2 Plus with a WeatherLink Console, named 'davis' in the collector's config (section [weatherlink:davis],
-- see bin/susanoo_WeatherStation_template.conf). Run once on the station that collects it (the master), as its
-- collector user, from the repository; in a subshell: db_config.sh exits on error and removes its temporary
-- credentials file when its shell ends (Synology: /usr/local/mariadb10/bin/mysql):
--   ( . bin/db_config.sh && mysql --defaults-extra-file="$DB_CREDENTIALS" "$DBNAME" < bin/db_weatherlink_sensors_example.sql )
-- Re-runnable: existing rows are kept (INSERT IGNORE), graph settings only set when empty.
-- Each sensor_type is 'weatherlink:<station>:<field>[@<lsid>]', <field> being a field of the station's current
-- conditions (https://weatherlink.github.io/v2-api/, /current/{station-id}); values are converted to °C, hPa,
-- km/h and mm. Names: VARBINARY(8) on the Raspberry Pis. Priority (index page): above 70 bold, below 35 grey,
-- 10 or less recorded but not listed. A field that a station does not report (e.g. no UV sensor) is simply never
-- stored; an anemometer not connected yet reports null (no value until it is).
SET NAMES utf8mb4;

INSERT IGNORE INTO sensors (name, priority, sensor_label, decimals, cumulative, unit, consolidated, sensor_type) VALUES
    ('dv_temp',  89, 'Température (Davis)',                    1, 0, '°C',   '900', 'weatherlink:davis:temp'),
    ('dv_press', 79, 'Pression atmosphérique (Davis)',         1, 0, 'hPa',  '900', 'weatherlink:davis:bar_sea_level'),
    ('dv_solar', 69, 'Rayonnement solaire (Davis)',            0, 0, 'W/m²', '900', 'weatherlink:davis:solar_rad'),
    ('dv_wind',  68, 'Vent moyen sur 10 min (Davis)',          0, 0, 'km/h', '900', 'weatherlink:davis:wind_speed_avg_last_10_min'),
    ('dv_gust',  67, 'Rafale max sur 10 min (Davis)',          0, 0, 'km/h', '900', 'weatherlink:davis:wind_speed_hi_last_10_min'),
    ('dv_wdir',  66, 'Direction du vent (Davis)',              0, 0, '°',    '900', 'weatherlink:davis:wind_dir_scalar_avg_last_10_min'),
    ('dv_rain',  65, 'Pluie depuis minuit (Davis)',            1, 1, 'mm',   '900', 'weatherlink:davis:rainfall_day_mm'),
    ('dv_hum',   64, 'Humidité (Davis)',                       0, 0, '%',    '900', 'weatherlink:davis:hum'),
    ('dv_uv',    63, 'Indice UV (Davis)',                      1, 0, '',     '900', 'weatherlink:davis:uv_index'),
    ('dv_tin',   30, 'Température intérieure (console Davis)', 1, 0, '°C',   '900', 'weatherlink:davis:temp_in'),
    ('dv_batt',  14, 'Batterie de la console Davis',           0, 0, '%',    '900', 'weatherlink:davis:battery_percent'),
    ('dv_dew',    9, 'Point de rosée (Davis)',                 1, 0, '°C',   '900', 'weatherlink:davis:dew_point'),
    ('dv_rrate',  8, 'Intensité de pluie max sur 15 min (Davis)', 1, 0, 'mm/h', '900', 'weatherlink:davis:rain_rate_hi_last_15_min_mm'),
    ('dv_hin',    7, 'Humidité intérieure (console Davis)',    0, 0, '%',    '900', 'weatherlink:davis:hum_in');

-- Graph settings (migrations 004 to 007: run bin/db_migrate.sh first), as for the other outdoor temperature
-- and pressure
UPDATE sensors SET graph_colour_scale = 'outdoor_temp' WHERE name = 'dv_temp' AND graph_colour_scale IS NULL;
UPDATE sensors SET graph_min_range = 10 WHERE name = 'dv_temp' AND graph_min_range IS NULL;
UPDATE sensors SET graph_min_range = 20 WHERE name = 'dv_press' AND graph_min_range IS NULL;
-- Wind direction (migration 005): averaged as vectors, drawn as dots on a compass scale
UPDATE sensors SET graph_kind = 'direction' WHERE name = 'dv_wdir' AND graph_kind IS NULL;
-- Never negative (migration 006): drawn from 0 at the bottom (no rain: a line at the bottom, not in the middle);
-- the console's battery on a fixed scale of 0 to 100 %
UPDATE sensors SET graph_floor = 0
    WHERE name IN ('dv_solar', 'dv_wind', 'dv_gust', 'dv_rain', 'dv_uv', 'dv_batt', 'dv_rrate') AND graph_floor IS NULL;
UPDATE sensors SET graph_ceiling = 100 WHERE name = 'dv_batt' AND graph_ceiling IS NULL;
-- Outdoor humidity: up to 100 %, at least 30 % high (a day at 82-90 % is drawn from 70 to 100 %, its colours seen)
UPDATE sensors SET graph_ceiling = 100 WHERE name = 'dv_hum' AND graph_ceiling IS NULL;
UPDATE sensors SET graph_min_range = 30 WHERE name = 'dv_hum' AND graph_min_range IS NULL;
-- Colour scales of migration 007: pressure (barometer dial), outdoor humidity, UV index (WHO), battery
UPDATE sensors SET graph_colour_scale = 'pressure' WHERE name = 'dv_press' AND graph_colour_scale IS NULL;
UPDATE sensors SET graph_colour_scale = 'humidity' WHERE name = 'dv_hum' AND graph_colour_scale IS NULL;
UPDATE sensors SET graph_colour_scale = 'uv_index' WHERE name = 'dv_uv' AND graph_colour_scale IS NULL;
UPDATE sensors SET graph_colour_scale = 'battery' WHERE name = 'dv_batt' AND graph_colour_scale IS NULL;
