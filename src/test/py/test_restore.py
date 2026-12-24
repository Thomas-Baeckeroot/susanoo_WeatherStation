"""bin/restore.sh (a dump of bin/backup.sh restored into the database of the config) and
bin/create_master_db_account.sh (the master's account on a remote station), run by a disposable MariaDB:
    SUSANOO_TEST_MARIADB=host:port:user:password python3 -m unittest discover -s src/test/py -p test_restore.py -v
(an account allowed to create databases and users) and the mariadb / mysql client and mysqldump.
Each test has its own databases, created as on a new station, dropped afterwards.
"""
import gzip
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
DUMP = shutil.which("mariadb-dump") or shutil.which("mysqldump")
NOW = int(time.time())


@unittest.skipUnless(SETTINGS and CLIENT and DUMP, "needs SUSANOO_TEST_MARIADB=host:port:user:password, the mariadb "
                                                   "client and mysqldump")
class RestoreTest(unittest.TestCase):

    def setUp(self):
        import pymysql
        self.host, self.port, self.user, self.password = SETTINGS.split(":", 3)
        self.conn = pymysql.connect(host=self.host, port=int(self.port), user=self.user, password=self.password,
                                    autocommit=True, client_flag=pymysql.constants.CLIENT.MULTI_STATEMENTS)
        self.old = "susanoo_restore_old_%d" % os.getpid()  # e.g. 'meteo' of an older station
        self.new = "susanoo_restore_new_%d" % os.getpid()  # e.g. 'weather_station' of the new installation
        for database in (self.old, self.new):
            self.new_station(database)
        self.home = tempfile.mkdtemp(prefix="restore-test-")
        # The clients as on a station: --defaults-extra-file first (bin/db_config.sh), then the test server
        for name, command in (("mysql", CLIENT), ("mysqldump", DUMP)):
            with open(os.path.join(self.home, name), "w") as out:
                out.write('#!/bin/sh\nfirst="$1"\nshift\nexec "%s" "$first" --host=%s --port=%s --skip-ssl "$@"\n'
                          % (command, self.host, self.port))
            os.chmod(os.path.join(self.home, name), 0o755)

    def tearDown(self):
        for database in (self.old, self.new):
            self.execute("DROP DATABASE IF EXISTS " + database)
        self.conn.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def execute(self, query, args=None):
        curs = self.conn.cursor()
        curs.execute(query, args)
        rows = curs.fetchall()
        while curs.nextset():
            pass
        return rows

    def new_station(self, database):
        """Tables of a new station, the migrations applied and recorded as bin/db_migrate.sh does."""
        self.execute("DROP DATABASE IF EXISTS " + database)
        self.execute("CREATE DATABASE " + database)
        self.conn.select_db(database)
        with open(os.path.join(BIN, "db_initialization1_tables.sql"), encoding="utf-8") as source:
            self.execute(source.read())
        self.execute("CREATE TABLE schema_migrations (version VARCHAR(255) NOT NULL PRIMARY KEY,"
                     " applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        for name in sorted(os.listdir(MIGRATIONS)):
            with open(os.path.join(MIGRATIONS, name), encoding="utf-8") as source:
                self.execute(source.read())
            self.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (name,))

    def sensors(self, database, *names):
        self.conn.select_db(database)
        for name in names:
            self.execute("INSERT INTO sensors (name, priority, sensor_label, decimals, cumulative, unit, consolidated,"
                         " sensor_type) VALUES (%s, 50, %s, 1, FALSE, '°C', '900', 'temperature')", (name, name))

    def insert(self, database, rows):
        self.conn.select_db(database)
        self.conn.cursor().executemany("INSERT INTO raw_measures (sensor, epochtimestamp, measure, synchronised)"
                                       " VALUES (%s, %s, %s, %s)", rows)

    def measures(self, database):
        self.conn.select_db(database)
        return [(sensor.decode(), time_, measure, synchronised) for sensor, time_, measure, synchronised in
                self.execute("SELECT sensor, epochtimestamp, measure, synchronised FROM raw_measures"
                             " ORDER BY sensor, epochtimestamp")]

    def run_script(self, database, name, *args):
        config = os.path.join(self.home, database + ".conf")
        with open(config, "w") as out:
            out.write("[DATABASE]\nuser = %s\npassword = %s\nport = %s\nname = %s\n"
                      % (self.user, self.password.replace("%", "%%"), self.port, database))
        env = dict(os.environ, HOME=self.home, SUSANOO_CONFIG=config, MYSQL=os.path.join(self.home, "mysql"),
                   MYSQLDUMP=os.path.join(self.home, "mysqldump"))
        return subprocess.run([os.path.join(BIN, name), *args], env=env, capture_output=True, text=True, timeout=120)

    def backup(self):
        """A dump of the old station by bin/backup.sh; its path."""
        result = self.run_script(self.old, "backup.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return result.stdout.strip().split("Backup written to ")[1]

    def test_dump_restored_into_the_database_of_the_config(self):
        self.sensors(self.old, "temp", "cpu")
        old = [("cpu", NOW - 7200, 41.0, 1), ("temp", NOW - 7200, 1.5, 1), ("temp", NOW - 3600, 1.7, 0)]
        self.insert(self.old, old)
        dump = self.backup()
        # The new installation: its own sensors, a few measures already
        self.sensors(self.new, "cpu", "new_one")
        self.insert(self.new, [("cpu", NOW - 7200, 39.0, 0),  # the dump has one at that second: the dump's kept
                               ("cpu", NOW - 60, 38.5, 0),  # after the dump: added back
                               ("new_one", NOW - 60, 5.0, 0)])  # a sensor that the dump does not have
        result = self.run_script(self.new, "restore.sh", dump)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(sorted(old + [("cpu", NOW - 60, 38.5, 0)]), self.measures(self.new))
        self.assertIn("Measures already in the database '%s': 3, set aside" % self.new, result.stdout)
        self.assertIn("Restored: 3 measures.", result.stdout)
        self.assertIn("Measures set aside added back: 1", result.stdout)
        self.assertIn("Measures of sensors that the dump does not have: 1, written to ", result.stdout)
        unknown = result.stdout.split("written to ")[1].split("\n")[0]
        with open(unknown) as source:
            self.assertEqual("new_one\t%d\t5\t0\n" % (NOW - 60), source.read())
        self.assertEqual([("cpu",), ("temp",)], [(name.decode(),) for name, in
                                                 self.execute("SELECT name FROM sensors ORDER BY name")])
        self.assertEqual((), self.execute("SHOW TABLES LIKE 'restore_kept%'"))
        self.assertEqual(3, len(self.measures(self.old)))  # the old one untouched

    def test_older_dump_migrated(self):
        # A dump of a station without migration 010 (as the stations of version 0.0.9)
        self.conn.select_db(self.old)
        self.execute("ALTER TABLE raw_measures DROP INDEX sensor_epoch_unique")
        self.execute("DELETE FROM schema_migrations WHERE version LIKE '010%'")
        self.sensors(self.old, "temp")
        self.insert(self.old, [("temp", NOW - 3600, 1.7, 0)])
        dump = self.backup()
        self.execute("DROP DATABASE " + self.new)
        self.execute("CREATE DATABASE " + self.new)  # an empty database
        result = self.run_script(self.new, "restore.sh", dump)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn("set aside", result.stdout)
        self.conn.select_db(self.new)
        self.assertEqual(1, len(self.execute("SHOW INDEX FROM raw_measures WHERE key_name = 'sensor_epoch_unique'"
                                             " AND seq_in_index = 1")))
        self.assertEqual([("temp", NOW - 3600, 1.7, 0)], self.measures(self.new))

    def test_not_a_dump(self):
        other = os.path.join(self.home, "notes.sql.gz")
        with gzip.open(other, "wt") as out:
            out.write("DROP TABLE raw_measures;\n")
        result = self.run_script(self.new, "restore.sh", other)
        self.assertEqual(1, result.returncode)
        self.assertIn("is not a dump of mysqldump (bin/backup.sh): nothing changed", result.stderr)
        self.conn.select_db(self.new)
        self.assertEqual(1, len(self.execute("SHOW TABLES LIKE 'raw_measures'")))

    def test_master_account(self):
        client = os.path.join(self.home, "root-client")
        with open(client, "w") as out:
            out.write('#!/bin/sh\nexec "%s" --host=%s --port=%s --skip-ssl --user=%s --password=\'%s\' "$@"\n'
                      % (CLIENT, self.host, self.port, self.user, self.password))
        os.chmod(client, 0o755)
        conf = os.path.join(self.home, "conf.d", "90-susanoo-master.cnf")
        os.makedirs(os.path.dirname(conf))
        master = "10.9.8.%d" % (os.getpid() % 250)
        config = os.path.join(self.home, "new.conf")
        with open(config, "w") as out:
            out.write("[DATABASE]\nuser = x\npassword = y\nport = 3307\nname = %s\n" % self.new)
        env = dict(os.environ, HOME=self.home, SUSANOO_CONFIG=config, MYSQL=client, MARIADB_CONF=conf, SUDO="",
                   RESTART_MARIADB="echo MariaDB restarted")
        try:
            outputs = [subprocess.run([os.path.join(BIN, "create_master_db_account.sh"), master], env=env,
                                      capture_output=True, text=True, timeout=60) for _ in range(2)]
            for result in outputs:
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            grants = sorted(grant for grant, in self.execute("SHOW GRANTS FOR 'master'@%s", (master,)))
            self.assertEqual(3, len(grants), grants)
            self.assertTrue(grants[0].startswith("GRANT SELECT ON `%s`.* TO `master`@`%s`" % (self.new, master)))
            self.assertTrue(grants[1].startswith("GRANT UPDATE (`synchronised`) ON `%s`.`raw_measures` TO"
                                                 % self.new), grants[1])
            self.assertTrue(grants[2].startswith("GRANT USAGE ON *.* TO `master`@`%s` IDENTIFIED BY PASSWORD"
                                                 % master), grants[2])
            with open(conf) as source:
                self.assertIn("[mysqld]\nbind-address = 0.0.0.0\n", source.read())
            self.assertIn("MariaDB restarted", outputs[0].stdout)
            self.assertNotIn("MariaDB restarted", outputs[1].stdout)  # the file unchanged
            self.assertIn("MariaDB already listens on the network", outputs[1].stdout)
            passwords = [result.stdout.split("Password = ")[1].split("\n")[0] for result in outputs]
            self.assertNotEqual(passwords[0], passwords[1])  # renewed
            for result in outputs:
                self.assertIn("Name = %s\nPort = 3307\nUser = master\nPassword = " % self.new, result.stdout)
        finally:
            self.execute("DROP USER IF EXISTS 'master'@%s", (master,))


if __name__ == "__main__":
    unittest.main()
