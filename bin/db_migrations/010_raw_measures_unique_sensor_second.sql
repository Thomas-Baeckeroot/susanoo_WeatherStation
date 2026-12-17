-- One measure per sensor and second: a unique key on raw_measures (sensor, epochtimestamp). The collector, the copies
-- from a remote and the WeatherLink records already store their measures without duplicating them
-- (src/main/py/measures_store.py); this key makes a duplicate impossible whatever writes it (two runs of the collector
-- in the same second, a copy made twice by the master's synchronisation). measures_store's inserts end with
-- ON DUPLICATE KEY UPDATE: a measure found already stored meanwhile is skipped, the batch is never refused. Apply it
-- once every station runs measures_store.py (an older collector would lose a whole batch on a duplicate).
-- Refused while duplicates remain (MariaDB: "Duplicate entry '<sensor>-<second>' for key 'sensor_epoch_unique'"):
-- bin/db_check.sh lists them, bin/db_check.sh --fix keeps one measure per sensor and second; then re-run
-- bin/db_migrate.sh.
-- It overlaps sensor_epoch_measure (003), which the graphs and the export read alone because it holds the measure:
-- a unique key cannot hold it, so both are kept (one more index updated by each insert, a few a minute).
-- A secondary index, not a primary key (that would rebuild the whole table: hours on the NAS). sensor and
-- epochtimestamp may be NULL, so InnoDB does not make it the table's clustered index either; ALGORITHM=NOCOPY refuses
-- to run rather than ever copy or rebuild the table. LOCK=NONE: the collector and the pages keep working while it is
-- built. Measures without time stay possible (NULL is never a duplicate).
-- A duplicate written while the key is built makes it fail at its very end. On a Raspberry Pi the build saturates
-- the SD card (34 min for 5.3 million measures on grangette): cron, late, may then start two runs of the collector
-- together, which measure their sensors in the same second (a first attempt failed so). Meanwhile, run the
-- collector through flock in its crontab line (flock ~/.susanoo-sync-locks/collector.lock <collector>: a run waits
-- for the previous one), pause the master's sync of that Pi's values (see db_migrate.sh), run
-- LOCK_WAIT_TIMEOUT=60 bin/db_migrate.sh, then put the crontab line back. The NAS (no sensor of its own, its copies
-- serialised by their locks) needs none of that, but its build is long (17.7 million measures, 16 MB of InnoDB cache: 5.5 min,
-- a hard disk): at night, with LOCK_WAIT_TIMEOUT=120 (a long export would else make it fail at its end), not during
-- the weekly backup.
ALTER TABLE raw_measures
    ADD UNIQUE INDEX IF NOT EXISTS sensor_epoch_unique (sensor, epochtimestamp),
    ALGORITHM=NOCOPY, LOCK=NONE;
