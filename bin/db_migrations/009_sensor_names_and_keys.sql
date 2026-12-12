-- The same keys and sensor names on every station (they differed, see docs/database.md: tables created by older
-- versions of bin/db_initialization1_tables.sql, or changed by hand):
-- - sensor names up to 10 bytes everywhere (a camera such as 'grangette' has 9), as in sensors already;
-- - the primary key of sensors (missing on some stations), its priority and decimals as TINYINT;
-- - the foreign key raw_measures.sensor -> sensors.name: a measure of a sensor missing from sensors is refused.
-- On raw_measures, in place without copying the table (LOCK=NONE: the collector and the pages keep working):
-- metadata only on MariaDB 10.3 (4 to 6 s on the Raspberry Pis), but MariaDB 10.11 rebuilds the indexes holding
-- the sensor's name: 31 min on the NAS (21 million measures, 64 MB of InnoDB cache), its disk saturated and the
-- pages very slow meanwhile. Apply it at night there.
-- The foreign key is added without MariaDB checking the existing measures (foreign_key_checks = 0: else it would
-- copy the whole table), so they are checked first: refused while measures of unknown sensors remain
-- (bin/db_check.sh lists them).

SET SESSION foreign_key_checks = 0;

-- MariaDB 10.5 and later refuse to change a column that a foreign key uses, even with foreign_key_checks = 0:
-- where one of its columns must grow (names of 8 bytes and the foreign key), it is dropped first, added back below
-- (metadata only)
SET @statement = IF(EXISTS(SELECT 1 FROM information_schema.columns
                           WHERE table_schema = DATABASE()
                             AND ((table_name = 'sensors' AND column_name = 'name')
                                  OR (table_name = 'raw_measures' AND column_name = 'sensor'))
                             AND column_type <> 'varbinary(10)')
                    AND EXISTS(SELECT 1 FROM information_schema.referential_constraints
                               WHERE constraint_schema = DATABASE() AND table_name = 'raw_measures'
                                 AND constraint_name = 'raw_measures_ibfk_1'),
                    'ALTER TABLE raw_measures DROP FOREIGN KEY raw_measures_ibfk_1', 'DO 0');
PREPARE statement FROM @statement;
EXECUTE statement;
DEALLOCATE PREPARE statement;

ALTER TABLE sensors
    MODIFY name     VARBINARY(10) NOT NULL,
    MODIFY priority TINYINT,
    MODIFY decimals TINYINT;
-- MariaDB has no ADD PRIMARY KEY IF NOT EXISTS: added where it is missing
SET @statement = IF(EXISTS(SELECT 1 FROM information_schema.table_constraints
                           WHERE table_schema = DATABASE() AND table_name = 'sensors'
                             AND constraint_type = 'PRIMARY KEY'),
                    'DO 0', 'ALTER TABLE sensors ADD PRIMARY KEY (name)');
PREPARE statement FROM @statement;
EXECUTE statement;
DEALLOCATE PREPARE statement;

ALTER TABLE captures MODIFY sensor_name VARBINARY(10);
ALTER TABLE consolidated_measures MODIFY sensor VARBINARY(10);
ALTER TABLE raw_measures MODIFY sensor VARBINARY(10), ALGORITHM=INPLACE, LOCK=NONE;

-- Measures of a sensor missing from sensors: stopped here by a query on a column that does not exist, its name
-- telling why (the way to fail that both the mysql client and pymysql understand in a plain SQL file)
SET @statement = IF(EXISTS(SELECT 1 FROM (SELECT DISTINCT sensor FROM raw_measures) AS measured
                           WHERE sensor NOT IN (SELECT name FROM sensors)),
                    'SELECT measures_of_sensors_missing_from_table_sensors__see_bin_db_check_sh FROM raw_measures',
                    'DO 0');
PREPARE statement FROM @statement;
EXECUTE statement;
DEALLOCATE PREPARE statement;

-- Named as MariaDB names the first foreign key of the table (the one of a station that has it already)
ALTER TABLE raw_measures
    ADD CONSTRAINT raw_measures_ibfk_1 FOREIGN KEY IF NOT EXISTS (sensor) REFERENCES sensors (name),
    ALGORITHM=INPLACE, LOCK=NONE;

SET SESSION foreign_key_checks = 1;
