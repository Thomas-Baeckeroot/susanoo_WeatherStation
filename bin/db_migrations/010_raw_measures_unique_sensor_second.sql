-- One measure per sensor and second: a unique key on raw_measures (sensor, epochtimestamp). The collector, the copies
-- from a remote and the WeatherLink records already store their measures without duplicating them
-- (src/main/py/measures_store.py); this key makes a duplicate impossible whatever writes it (two runs of the collector
-- in the same second, a copy made twice by the master's synchronisation). measures_store's inserts end with
-- ON DUPLICATE KEY UPDATE: a measure found already stored meanwhile is skipped, the batch is never refused. Apply it
-- once every station runs measures_store.py (an older collector would lose a whole batch on a duplicate).
-- Refused while duplicates remain (MariaDB: "Duplicate entry '<sensor>-<second>' for key 'sensor_epoch_unique'"):
-- bin/db_check.sh lists them, bin/db_check.sh --fix keeps one measure per sensor and second; then re-run
-- bin/db_migrate.sh.
-- A secondary index, not a primary key (that would rebuild the whole table: hours on the NAS). sensor and
-- epochtimestamp may be NULL, so InnoDB does not make it the table's clustered index either; ALGORITHM=NOCOPY refuses
-- to run rather than ever copy or rebuild the table. LOCK=NONE: the collector and the pages keep working while it is
-- built: minutes on the Raspberry Pis, longer on the NAS (17.5 million measures, 64 MB of InnoDB cache, a hard disk):
-- apply it at night there. Measures without time stay possible (NULL is never a duplicate).
ALTER TABLE raw_measures
    ADD UNIQUE INDEX IF NOT EXISTS sensor_epoch_unique (sensor, epochtimestamp),
    ALGORITHM=NOCOPY, LOCK=NONE;
