-- The sensors of a new station (install.sh). Only the CPU temperature is read, as every Raspberry Pi has it. The others
-- are examples: not read ('ignored') nor shown (priority 0) until their sensor_type says how to read them and their
-- priority (1 to 100, the higher the first on the home page; 10 or less: not shown) puts them on the home page:
--   'temperature', 'pressure': a BMP085 / BMP180 on the I2C bus (the pressure at sea level: SensorKnownAltitude of
--                              the config)
--   'luminosity':              a TSL2561 on the I2C bus
--   'distance':                an HC-SR04 (its GPIO pins: src/main/py/hc_sr04.py)
--   'remote:<address>':        the same sensor of a remote station, copied by this one (section [remote:<address>] of
--                              the config)
-- e.g. UPDATE sensors SET sensor_type = 'temperature', priority = 90 WHERE name = 'temp_ext';
-- name     | priority | sensor_label               | decimals | cumulative | unit | consolidated | sensor_type
INSERT INTO sensors VALUES('CPU_temp', 40, 'CPU temperature'            , 1, false, '°C' , '900', 'CPU_temp');
INSERT INTO sensors VALUES('temp_ext',  0, 'Temperature'                , 1, false, '°C' , '900', 'ignored');
INSERT INTO sensors VALUES('pressure',  0, 'Atmospheric pressure'       , 1, false, 'hPa', '900', 'ignored');
INSERT INTO sensors VALUES('lum_ext' ,  0, 'Brightness'                 , 0, false, 'lux', '900', 'ignored');
INSERT INTO sensors VALUES('WaterRes',  0, 'Rainwater tank'             , 1, false, 'cm' , '900', 'ignored');
-- A camera: a row of unit 'picture' named after it (its pictures go to captures/<name>/), shown on the home page:
-- INSERT INTO sensors VALUES('camera', 0, 'Camera', 0, false, 'picture', '900', 'camera');


COMMIT;
