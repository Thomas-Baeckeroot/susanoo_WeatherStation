"""bin/db_check.sh and the migrations 009 (keys and sensor names of every station) and 010 (one measure per sensor
and second), run by a disposable MariaDB:
    SUSANOO_TEST_MARIADB=host:port:user:password python3 -m unittest discover -s src/test/py -p test_db_check.py -v
(e.g. Docker mariadb:10.11 for the NAS, mariadb:10.3 for the Raspberry Pis) and a mysql or mariadb client.
Each test has its own database, created as on a new station (bin/db_initialization1_tables.sql, the migrations
recorded as bin/db_migrate.sh does), dropped afterwards. The scripts run as on a station, with their config.
"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest

REPOSITORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
BIN = os.path.join(REPOSITORY, "bin")
MIGRATIONS = os.path.join(BIN, "db_migrations")
SETTINGS = os.environ.get("SUSANOO_TEST_MARIADB")
CLIENT = shutil.which("mariadb") or shutil.which("mysql")
TABLES = ("sensors", "raw_measures", "captures", "consolidated_measures")
NOW = int(time.time())
MIGRATION_010 = "010_raw_measures_unique_sensor_second.sql"

# The tables of a station created before the migrations 009 and 010 (as found on 2026-12-08), from a new one
OLDER_STATIONS = {
    # No primary key on sensors (nor foreign key), INT columns
    "grangette": """
        ALTER TABLE raw_measures DROP INDEX sensor_epoch_unique, DROP FOREIGN KEY raw_measures_ibfk_1;
        ALTER TABLE sensors DROP PRIMARY KEY, MODIFY name VARBINARY(10) NULL, MODIFY priority INT, MODIFY decimals INT;
        ALTER TABLE raw_measures MODIFY sensor VARBINARY(8);
        ALTER TABLE consolidated_measures MODIFY sensor VARBINARY(8);""",
    # The foreign key already there (MariaDB 10.5 and later refuse to change its columns while it is there)
    "tilleul": """
        ALTER TABLE raw_measures DROP INDEX sensor_epoch_unique, DROP FOREIGN KEY raw_measures_ibfk_1;
        ALTER TABLE raw_measures MODIFY sensor VARBINARY(8);
        ALTER TABLE consolidated_measures MODIFY sensor VARBINARY(8);
        ALTER TABLE raw_measures ADD CONSTRAINT raw_measures_ibfk_1 FOREIGN KEY (sensor) REFERENCES sensors (name);""",
    # The NAS: no foreign key, INT columns
    "NAS": """
        ALTER TABLE raw_measures DROP INDEX sensor_epoch_unique, DROP FOREIGN KEY raw_measures_ibfk_1;
        ALTER TABLE sensors MODIFY priority INT, MODIFY decimals INT;
        ALTER TABLE raw_measures MODIFY sensor VARBINARY(8);
        ALTER TABLE consolidated_measures MODIFY sensor VARBINARY(8);""",
    # As bin/db_initialization1_tables.sql created them before: names of 8 bytes everywhere
    "new station before 009": """
        ALTER TABLE raw_measures DROP INDEX sensor_epoch_unique, DROP FOREIGN KEY raw_measures_ibfk_1;
        ALTER TABLE sensors MODIFY name VARBINARY(8) NOT NULL;
        ALTER TABLE raw_measures MODIFY sensor VARBINARY(8);
        ALTER TABLE captures MODIFY sensor_name VARBINARY(8);
        ALTER TABLE consolidated_measures MODIFY sensor VARBINARY(8);
        ALTER TABLE raw_measures ADD CONSTRAINT raw_measures_ibfk_1 FOREIGN KEY (sensor) REFERENCES sensors (name);""",
}


@unittest.skipUnless(SETTINGS and CLIENT, "needs SUSANOO_TEST_MARIADB=host:port:user:password and a mysql client")
class DbCheckTest(unittest.TestCase):

    def setUp(self):
        import pymysql
        host, port, user, password = SETTINGS.split(":", 3)
        self.database = "susanoo_check_test_%d" % os.getpid()
        self.conn = pymysql.connect(host=host, port=int(port), user=user, password=password, autocommit=True,
                                    client_flag=pymysql.constants.CLIENT.MULTI_STATEMENTS)
        self.execute("DROP DATABASE IF EXISTS " + self.database)
        self.execute("CREATE DATABASE " + self.database)
        self.conn.select_db(self.database)
        with open(os.path.join(BIN, "db_initialization1_tables.sql"), encoding="utf-8") as source:
            self.execute(source.read())
        self.execute("CREATE TABLE schema_migrations (version VARCHAR(255) NOT NULL PRIMARY KEY,"
                     " applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        for name in sorted(os.listdir(MIGRATIONS)):
            with open(os.path.join(MIGRATIONS, name), encoding="utf-8") as source:
                self.execute(source.read())
            self.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (name,))
        self.execute("INSERT INTO sensors (name, priority, sensor_label, decimals, cumulative, unit, consolidated,"
                     " sensor_type) VALUES ('temp', 90, 'Temperature', 1, FALSE, '°C', '900', 'temperature'),"
                     " ('cpu', 16, 'CPU', 1, FALSE, '°C', '900', 'CPU_temp')")
        # The scripts as on a station: the config of this database, a client reaching the test server (the
        # credentials of bin/db_config.sh say localhost and the station's port)
        self.home = tempfile.mkdtemp(prefix="db-check-test-")
        config = os.path.join(self.home, "susanoo.conf")
        with open(config, "w") as out:
            out.write("[DATABASE]\nuser = %s\npassword = %s\nport = %s\nname = %s\n"
                      % (user, password.replace("%", "%%"), port, self.database))
        client = os.path.join(self.home, "mysql")
        with open(client, "w") as out:
            # --defaults-extra-file must stay the first option. No TLS: the disposable servers have none, and
            # recent clients (MariaDB 11.4 and later, e.g. Debian 13's) require it by default
            out.write('#!/bin/sh\nfirst="$1"\nshift\nexec "%s" "$first" --host=%s --port=%s --skip-ssl "$@"\n'
                      % (CLIENT, host, port))
        os.chmod(client, 0o755)
        self.env = dict(os.environ, HOME=self.home, SUSANOO_CONFIG=config, MYSQL=client)

    def tearDown(self):
        self.execute("DROP DATABASE IF EXISTS " + self.database)
        self.conn.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def execute(self, query, args=None):
        curs = self.conn.cursor()
        curs.execute(query, args)
        rows = curs.fetchall()
        while curs.nextset():
            pass
        return rows

    def run_script(self, name, *args, **env):
        return subprocess.run([os.path.join(BIN, name), *args], env=dict(self.env, **env), capture_output=True,
                              text=True, timeout=120)

    def measures(self):
        return [(sensor.decode(), time_, measure, synchronised) for sensor, time_, measure, synchronised in
                self.execute("SELECT sensor, epochtimestamp, measure, synchronised FROM raw_measures"
                             " ORDER BY sensor, epochtimestamp, measure")]

    def tables(self):
        return {table: self.execute("SHOW CREATE TABLE " + table)[0][1] for table in TABLES}

    def unrecord(self, *versions):
        """The migrations as not applied yet (their changes undone by the test)."""
        for version in versions:
            self.execute("DELETE FROM schema_migrations WHERE version LIKE %s", (version + "%",))

    def before_010(self):
        """A station before the migration 010: no unique key, two measures of a sensor in a second possible."""
        self.execute("ALTER TABLE raw_measures DROP INDEX sensor_epoch_unique")
        self.unrecord("010")

    def insert(self, rows, check_keys=True):
        if not check_keys:
            self.execute("SET SESSION foreign_key_checks = 0")
        curs = self.conn.cursor()
        curs.executemany("INSERT INTO raw_measures (sensor, epochtimestamp, measure, synchronised)"
                         " VALUES (%s, %s, %s, %s)", rows)
        self.execute("SET SESSION foreign_key_checks = 1")

    def test_new_station_has_nothing_to_report(self):
        self.insert([("temp", NOW - 120, 1.5, 0), ("temp", NOW - 60, 1.6, 0), ("cpu", NOW - 60, 40.0, 1)])
        result = self.run_script("db_check.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("primary key: yes", result.stdout)
        self.assertIn("foreign key to sensors: yes, unique key (sensor, second): yes", result.stdout)
        self.assertIn("  3 measures", result.stdout)
        self.assertIn("Duplicates: none possible, the unique key of raw_measures refuses them", result.stdout)
        self.assertIn("no problem found", result.stdout)

    def test_migrations_009_and_010_align_the_tables_of_older_stations(self):
        new = self.tables()
        self.insert([("temp", NOW - 60, 1.5, 0)])
        for station, older in OLDER_STATIONS.items():
            with self.subTest(station):
                self.execute(older)
                self.assertNotEqual(new, self.tables())
                self.unrecord("009", "010")
                self.assertEqual(1, self.run_script("db_check.sh").returncode)  # the migrations not applied yet
                result = self.run_script("db_migrate.sh")
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertIn("applied 009_sensor_names_and_keys.sql", result.stdout)
                self.assertIn("applied " + MIGRATION_010, result.stdout)
                self.assertEqual(new, self.tables())
                self.assertEqual([("temp", NOW - 60, 1.5, 0)], self.measures())
                # Run again (e.g. after a failure halfway): nothing changes
                for name in ("009_sensor_names_and_keys.sql", MIGRATION_010):
                    with open(os.path.join(MIGRATIONS, name), encoding="utf-8") as source:
                        self.execute(source.read())
                self.assertEqual(new, self.tables())
        # The foreign key refuses a measure of an unknown sensor; names of 10 bytes
        import pymysql
        with self.assertRaises(pymysql.err.IntegrityError):
            self.insert([("unknown", NOW, 1.0, 0)])
        self.execute("INSERT INTO sensors (name, priority, sensor_label) VALUES ('grangette', 0, 'grangette (camera)')")
        self.insert([("grangette", NOW, 1.0, 0)])
        self.assertIn(("grangette", NOW, 1.0, 0), self.measures())

    def test_migration_009_refused_while_measures_of_unknown_sensors_remain(self):
        self.execute(OLDER_STATIONS["NAS"])
        self.unrecord("009", "010")
        self.insert([("temp", NOW - 60, 1.5, 0), ("ghost", NOW - 60, 2.0, 0), ("ghost", NOW, 2.1, 0)],
                    check_keys=False)
        result = self.run_script("db_migrate.sh")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("measures_of_sensors_missing_from_table_sensors__see_bin_db_check_sh", result.stderr)
        self.assertIn("FAILED: 009_sensor_names_and_keys.sql", result.stderr)
        self.assertNotIn("CONSTRAINT", self.tables()["raw_measures"])
        report = self.run_script("db_check.sh")
        self.assertEqual(1, report.returncode)
        self.assertIn("measures of sensors missing from sensors: ghost (2)", report.stdout)
        self.assertIn("raw_measures: foreign key to sensors: no", report.stdout)
        # The missing keys are those of the migrations not applied yet: one problem, not one more per key
        self.assertIn("2 migration(s) not applied yet: 009_sensor_names_and_keys.sql"
                      " 010_raw_measures_unique_sensor_second.sql (bin/db_migrate.sh)", report.stdout)
        self.assertNotIn("no foreign key", report.stdout)
        self.execute("DELETE FROM raw_measures WHERE sensor = 'ghost'")
        result = self.run_script("db_migrate.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("CONSTRAINT `raw_measures_ibfk_1`", self.tables()["raw_measures"])
        self.assertIn("UNIQUE KEY `sensor_epoch_unique`", self.tables()["raw_measures"])

    def test_key_missing_although_its_migration_is_recorded(self):
        # Dropped by hand after the migration: bin/db_migrate.sh would not add it again, the report says what to do
        self.execute("ALTER TABLE raw_measures DROP INDEX sensor_epoch_unique")
        result = self.run_script("db_check.sh")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("no unique key (sensor, epochtimestamp) on raw_measures, although migration 010 is recorded as"
                      " applied: run its file bin/db_migrations/010_*.sql again", result.stdout)
        self.assertNotIn("not applied yet", result.stdout)

    def duplicates(self):
        """Seconds measured twice or more, as the master's synchronisation could copy them again (on a station before
        the migration 010)."""
        self.before_010()
        self.insert([
            ("temp", NOW - 300, 1.5, 0), ("temp", NOW - 300, 1.5, 0),  # identical
            ("temp", NOW - 240, 10.0, 0), ("temp", NOW - 240, 12.0, 1),  # different: average, copied by the master
            ("cpu", NOW - 180, 40.0, 1), ("cpu", NOW - 180, 40.0, 0), ("cpu", NOW - 180, 40.0, 0),  # three times
            ("temp", NOW - 120, 1.7, 0), ("cpu", NOW - 120, 41.0, 0),  # once
        ])

    def test_report_changes_nothing(self):
        self.duplicates()
        self.insert([("ghost", NOW - 60, 3.0, 0), ("ghost", None, 3.1, 0), ("temp", NOW + 7200, 2.0, 0)],
                    check_keys=False)
        before = self.measures()
        result = self.run_script("db_check.sh")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("measures of sensors missing from sensors: ghost (2)", result.stdout)
        self.assertIn("unique key (sensor, second): no", result.stdout)
        self.assertIn("1 migration(s) not applied yet: 010_raw_measures_unique_sensor_second.sql (bin/db_migrate.sh)",
                      result.stdout)
        self.assertIn("1 without time, 0 before 2000, 1 more than an hour in the future", result.stdout)
        self.assertIn("3 seconds measured more than once: 4 measures too many,"
                      " 1 of these seconds with different values", result.stdout)
        self.assertIn(": 10 / 12", result.stdout)  # the example of different values
        self.assertIn("duplicated measures: bin/db_check.sh --fix", result.stdout)
        self.assertEqual(before, self.measures())
        self.assertEqual((), self.execute("SHOW TABLES LIKE 'db_check%'"))

    def test_fix_keeps_one_measure_per_sensor_and_second(self):
        self.duplicates()
        result = self.run_script("db_check.sh", "--fix", BATCH="2", PAUSE="0.1")  # several transactions, paused
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("4 measures removed, 1 seconds now with the average of their values", result.stdout)
        self.assertIn("1 problem(s) left", result.stdout)  # the migration 010 (its key): bin/db_migrate.sh now
        self.assertEqual([("cpu", NOW - 180, 40.0, 1), ("cpu", NOW - 120, 41.0, 0),
                          ("temp", NOW - 300, 1.5, 0), ("temp", NOW - 240, 11.0, 1), ("temp", NOW - 120, 1.7, 0)],
                         self.measures())
        # The measures replaced by their average, kept
        files = [name for name in os.listdir(self.home) if name.startswith("db_check_merged_")]
        self.assertEqual(1, len(files))
        with open(os.path.join(self.home, files[0])) as merged:
            lines = merged.read().splitlines()
        self.assertEqual("sensor\tepochtimestamp\tlocal_time\tmeasure\tsynchronised", lines[0])
        self.assertEqual([["temp", str(NOW - 240), "10", "0"], ["temp", str(NOW - 240), "12", "1"]],
                         [[fields[0], fields[1], fields[3], fields[4]]
                          for fields in (line.split("\t") for line in lines[1:])])
        self.assertEqual((), self.execute("SHOW TABLES LIKE 'db_check%'"))
        again = self.run_script("db_check.sh")
        self.assertEqual(1, again.returncode, again.stdout + again.stderr)
        self.assertIn("  none\n", again.stdout)  # searched: no unique key yet
        migrated = self.run_script("db_migrate.sh")
        self.assertEqual(0, migrated.returncode, migrated.stdout + migrated.stderr)
        again = self.run_script("db_check.sh")
        self.assertEqual(0, again.returncode, again.stdout + again.stderr)
        self.assertIn("Duplicates: none possible", again.stdout)

    def test_migration_010_refused_while_duplicates_remain(self):
        self.duplicates()
        result = self.run_script("db_migrate.sh")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Duplicate entry", result.stderr)
        self.assertIn("FAILED: " + MIGRATION_010, result.stderr)
        # What to do, from the comments at the top of the migration
        self.assertIn("From the top of", result.stderr)
        self.assertIn("    bin/db_check.sh lists them, bin/db_check.sh --fix keeps one measure per sensor and second; then",
                      result.stderr)
        self.assertTrue(result.stderr.endswith("\n    during the weekly backup.\n"), result.stderr)  # its comments only
        self.assertNotIn("UNIQUE KEY", self.tables()["raw_measures"])
        self.assertEqual(1, self.run_script("db_check.sh", "--fix").returncode)  # merged; the key still to add
        result = self.run_script("db_migrate.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("UNIQUE KEY `sensor_epoch_unique` (`sensor`,`epochtimestamp`)", self.tables()["raw_measures"])
        # A sensor measured again in the same second is refused; a measure without time is never a duplicate
        import pymysql
        with self.assertRaises(pymysql.err.IntegrityError):
            self.insert([("temp", NOW - 120, 1.8, 0)])
        self.insert([("temp", None, 2.0, 0), ("temp", None, 2.1, 0)])
        self.assertEqual(7, len(self.measures()))

    def test_migration_of_raw_measures_announced_as_long_on_a_big_table(self):
        self.before_010()
        result = self.run_script("db_migrate.sh")  # a few measures: said as usual
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn("may take long", result.stdout)
        self.assertIn("1 migration(s) applied: the database is up to date.", result.stdout)
        self.before_010()
        result = self.run_script("db_migrate.sh", LONG_MIGRATION_ROWS="0")  # as if raw_measures were big
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(MIGRATION_010 + " may take long", result.stdout)
        self.assertIn("Let it finish (interrupted, it can simply be run again).", result.stdout)
        again = self.run_script("db_migrate.sh")
        self.assertIn("No migration to apply: the database is up to date.", again.stdout)

    def test_migration_010_never_rebuilds_the_table(self):
        # Columns that may not be NULL would make the key the table's clustered index: the whole table rebuilt
        # (hours on the NAS). ALGORITHM=NOCOPY refuses to run instead.
        self.before_010()
        self.execute("ALTER TABLE raw_measures DROP FOREIGN KEY raw_measures_ibfk_1,"
                     " MODIFY sensor VARBINARY(10) NOT NULL, MODIFY epochtimestamp INT NOT NULL")
        result = self.run_script("db_migrate.sh")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("ALGORITHM=NOCOPY is not supported", result.stderr)
        self.assertIn("FAILED: " + MIGRATION_010, result.stderr)

    def test_mistyped_option_changes_nothing(self):
        self.duplicates()
        before = self.measures()
        result = self.run_script("db_check.sh", "--fixx")
        self.assertEqual(2, result.returncode)
        self.assertIn("Usage", result.stderr)
        self.assertEqual(before, self.measures())


if __name__ == "__main__":
    unittest.main()
