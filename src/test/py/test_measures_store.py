"""measures_store.py (measures stored without loss nor duplicate) and failed_request.py (what could not be stored,
stored later): with a fake table everywhere; with MariaDB too when SUSANOO_TEST_MARIADB=host:port:user:password is
set (a disposable server, e.g. Docker mariadb:10.11 or 10.3): two databases standing for a Raspberry Pi and the NAS.
"""
import importlib.util
import logging
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py"))
import failed_request  # noqa: E402
import measures_store  # noqa: E402

REPOSITORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
SETTINGS = os.environ.get("SUSANOO_TEST_MARIADB")
MIGRATIONS = os.path.join(REPOSITORY, "bin", "db_migrations")
MIGRATION_010 = "010_raw_measures_unique_sensor_second.sql"
T = 1796770740  # a minute of 2026-12-09
SELECT = ("SELECT epochtimestamp, measure FROM raw_measures"
          " WHERE sensor = %s AND epochtimestamp BETWEEN %s AND %s")


def local(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


class FakeTable:
    """raw_measures: rows (epoch, measure, sensor); `unique`: with the unique key of migration 010; `meanwhile`:
    rows that another session stores between the read of store() and its insert."""

    def __init__(self, rows=(), unique=False):
        self.rows = list(rows)
        self.unique = unique
        self.meanwhile = []
        self.other_requests = []


class FakeCursor:
    def __init__(self, table):
        self.table = table
        self.result = []
        self.rowcount = -1

    def execute(self, sql, params=()):
        sql % tuple("x" for _ in params)  # the query must survive pymysql's % formatting
        if sql not in (SELECT, SELECT + " LOCK IN SHARE MODE"):
            self.table.other_requests.append(sql)
            return
        sensor, first, last = params
        self.result = [(epoch, measure) for (epoch, measure, name) in self.table.rows
                       if name == sensor and first <= epoch <= last]

    def fetchall(self):
        return self.result

    def executemany(self, sql, rows):
        assert sql == measures_store.INSERT, sql
        sql % tuple("x" for _ in rows[0])
        self.table.rows += self.table.meanwhile
        self.table.meanwhile = []
        inserted = 0
        for epoch, measure, sensor in rows:
            if self.table.unique and any((e, s) == (epoch, sensor) for (e, m, s) in self.table.rows):
                continue  # ON DUPLICATE KEY UPDATE with no change: 0 rows affected
            self.table.rows.append((epoch, measure, sensor))
            inserted += 1
        self.rowcount = inserted

    def close(self):
        pass


class FakeConn:
    def __init__(self, table, broken=False):
        self.table = table
        self.broken = broken  # the database unreachable
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        if self.broken:
            raise OSError("(2003, \"Can't connect to MySQL server\")")
        return FakeCursor(self.table)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class Files(unittest.TestCase):
    """The files of the module in a temporary folder."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="measures-store-test-")
        self.conflicts = os.path.join(self.folder, "conflicting_measures.tsv")
        self.saved = (measures_store.CONFLICTS_FILE, failed_request.request_file)
        measures_store.CONFLICTS_FILE = self.conflicts
        failed_request.request_file = os.path.join(self.folder, "failed_request.sql")

    def tearDown(self):
        measures_store.CONFLICTS_FILE, failed_request.request_file = self.saved
        shutil.rmtree(self.folder, ignore_errors=True)

    def store(self, table, rows, origin="collector"):
        """store() and the lines it logged (a debug line first: assertLogs needs one)."""
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger("measures_store").debug("start")
            stored = measures_store.store(FakeCursor(table), rows, origin)
        return stored, [line for line in logs.output if line.startswith("ERROR")]

    def conflict_lines(self):
        with open(self.conflicts, encoding="utf-8") as kept:
            return [line.rstrip("\n").split("\t") for line in kept]


class StoreTest(Files):

    def test_new_measures(self):
        table = FakeTable()
        stored, errors = self.store(table, [(T, 1.5, "temp"), (T, 40.0, "cpu"), (T + 60, 1.6, "temp")])
        self.assertEqual((3, 0, 0), stored)
        self.assertEqual([(T, 1.5, "temp"), (T, 40.0, "cpu"), (T + 60, 1.6, "temp")], table.rows)
        self.assertEqual([], errors)
        self.assertFalse(os.path.exists(self.conflicts))

    def test_same_value_already_stored_is_not_stored_again(self):
        # E.g. the master copying again measures whose marking failed on the remote
        table = FakeTable([(T, 1.5, "temp")])
        stored, errors = self.store(table, [(T, 1.5, "temp"), (T + 60, 1.6, "temp")], "copy from 192.168.1.169")
        self.assertEqual((1, 1, 0), stored)
        self.assertEqual([(T, 1.5, "temp"), (T + 60, 1.6, "temp")], table.rows)
        self.assertEqual(["ERROR:measures_store:copy from 192.168.1.169: 1 measure(s) already stored with the same"
                          " value, not stored again (e.g. temp %s = 1.5)" % local(T)], errors)

    def test_another_value_at_a_second_already_stored_is_kept_apart(self):
        # E.g. two runs of the collector in the same second: never lost, nor stored twice
        table = FakeTable([(T, 1.5, "temp")])
        stored, errors = self.store(table, [(T, 1.7, "temp"), (T + 60, 1.6, "temp")])
        self.assertEqual((1, 0, 1), stored)
        self.assertEqual([(T, 1.5, "temp"), (T + 60, 1.6, "temp")], table.rows)
        lines = self.conflict_lines()
        self.assertEqual(["logged_at", "origin", "sensor", "epochtimestamp", "local_time", "stored", "new"], lines[0])
        self.assertEqual(["collector", "temp", str(T), local(T), "1.5", "1.7"], lines[1][1:])
        self.assertEqual(["ERROR:measures_store:collector: 1 measure(s) of a second already stored with another"
                          " value, kept in %s instead (e.g. temp %s: stored 1.5, new 1.7)" % (self.conflicts, local(T))],
                         errors)
        self.store(table, [(T, 1.8, "temp")])  # appended, the header once
        self.assertEqual(3, len(self.conflict_lines()))

    def test_twice_in_the_same_batch(self):
        table = FakeTable()
        stored, errors = self.store(table, [(T, 1.5, "temp"), (T, 1.5, "temp"), (T, 1.8, "temp")])
        self.assertEqual((1, 1, 1), stored)
        self.assertEqual([(T, 1.5, "temp")], table.rows)
        self.assertEqual(2, len(errors))
        self.assertEqual("1.5", self.conflict_lines()[1][5])

    def test_stored_meanwhile_by_another_session_with_the_unique_key(self):
        # Migration 010: a second stored after the read of store() is not an error that refuses the whole batch
        table = FakeTable(unique=True)
        table.meanwhile = [(T, 2.0, "temp"), (T + 60, 1.6, "temp")]
        stored, errors = self.store(table, [(T, 1.5, "temp"), (T + 60, 1.6, "temp"), (T + 120, 1.7, "temp")])
        self.assertEqual((1, 1, 1), stored)
        self.assertEqual([(T, 2.0, "temp"), (T + 60, 1.6, "temp"), (T + 120, 1.7, "temp")], table.rows)
        self.assertEqual(["collector", "temp", str(T), local(T), "2.0", "1.5"], self.conflict_lines()[1][1:])
        self.assertIn("ERROR:measures_store:collector: 2 measure(s) stored meanwhile by another session (1 with"
                      " another value: kept in %s)" % self.conflicts, errors)

    def test_nothing_to_store(self):
        table = FakeTable()
        self.assertEqual((0, 0, 0), measures_store.store(None, [], "collector"))  # no query at all

    def test_sensor_names_read_from_the_database(self):
        table = FakeTable()
        self.assertEqual((1, 0, 0), self.store(table, [(T, None, b"temp")])[0])
        self.assertEqual([(T, None, "temp")], table.rows)
        self.assertEqual((0, 1, 0), self.store(table, [(T, None, "temp")])[0])  # NULL is the same NULL


class FailedRequestTest(Files):

    def kept(self):
        if not os.path.exists(failed_request.request_file):
            return []
        with open(failed_request.request_file) as kept:
            return kept.read().splitlines()

    def replay(self, conn):
        with self.assertLogs(level="DEBUG") as logs:
            failed_request.fix_previously_failed_requests(conn)
        return logs.output

    def test_measures_kept_then_stored(self):
        with self.assertLogs("failed_request.py", level="ERROR") as logs:
            failed_request.append_measures([(T, 1.5, "temp"), (T, 40.0, b"cpu")], "collector")
        self.assertIn("collector: 2 measure(s) kept in %s to be stored later" % failed_request.request_file,
                      logs.output[0])
        self.assertEqual(['MEASURES {"origin": "collector", "rows": [[%d, 1.5, "temp"], [%d, 40.0, "cpu"]]}'
                          % (T, T)], self.kept())
        table = FakeTable()
        conn = FakeConn(table)
        self.replay(conn)
        self.assertEqual([(T, 1.5, "temp"), (T, 40.0, "cpu")], table.rows)
        self.assertEqual([], self.kept())
        self.assertEqual(1, conn.commits)

    def test_kept_measures_stored_meanwhile_are_not_duplicated(self):
        # An insert that had in fact succeeded (connection lost after it): replayed, nothing stored twice
        with self.assertLogs("failed_request.py", level="ERROR"):
            failed_request.append_measures([(T, 1.5, "temp")], "collector")
        table = FakeTable([(T, 1.5, "temp")])
        output = self.replay(FakeConn(table))
        self.assertEqual([(T, 1.5, "temp")], table.rows)
        self.assertIn("replay of collector: 1 measure(s) already stored with the same value", "\n".join(output))

    def test_insert_of_the_older_collector_read_as_measures(self):
        failed_request.append("INSERT INTO raw_measures(epochtimestamp, measure, sensor) VALUES"
                              " (%d,30.7, 'CPU_tmp1'),(%d,-2, 'temp_ext'),(%d,1e-05, 'lum_ext');" % (T, T, T))
        table = FakeTable([(T, 30.7, "CPU_tmp1")])
        self.replay(FakeConn(table))
        self.assertEqual([(T, 30.7, "CPU_tmp1"), (T, -2.0, "temp_ext"), (T, 1e-05, "lum_ext")], table.rows)
        self.assertEqual([], table.other_requests)

    def test_other_requests_replayed_as_they_are(self):
        for request in ("UPDATE sensors SET priority = 16 WHERE name = 'CPU_temp'",
                        "INSERT INTO raw_measures(epochtimestamp, measure, sensor) VALUES"
                        " ((SELECT 1), 30.7, 'CPU_tmp1')"):
            failed_request.append(request)
            table = FakeTable()
            self.replay(FakeConn(table))
            self.assertEqual([request], table.other_requests)
            self.assertEqual([], table.rows)

    def test_failing_again_is_an_error_and_kept(self):
        with self.assertLogs("failed_request.py", level="ERROR"):
            failed_request.append_measures([(T, 1.5, "temp")], "collector")
        conn = FakeConn(FakeTable(), broken=True)
        output = "\n".join(self.replay(conn))
        self.assertIn("ERROR:failed_request.py:Previously failed request failed again ((2003, \"Can't connect", output)
        self.assertEqual(1, len(self.kept()))  # never dropped
        self.assertEqual(1, conn.rollbacks)


@unittest.skipUnless(importlib.util.find_spec("pymysql"), "needs pymysql")
class ConnectionTest(unittest.TestCase):
    """The connections of db_module.get_conn(), local and remote, read the values committed by now (READ COMMITTED):
    see the MariaDB test of a measure stored meanwhile by another connection."""

    def test_connections_read_committed(self):
        from public_html import db_module
        home = tempfile.mkdtemp(prefix="connection-test-")
        os.makedirs(os.path.join(home, ".config"))
        with open(os.path.join(home, ".config", "susanoo_WeatherStation.conf"), "w") as out:
            out.write("[DATABASE]\nuser = u\npassword = p\n[remote:192.168.1.170]\nuser = r\npassword = q\n")
        opened = []
        real_connect, real_home = db_module.db_module.Connect, db_module.get_home
        db_module.db_module.Connect = lambda **settings: opened.append(settings)
        db_module.get_home = lambda: home
        try:
            db_module.get_conn()
            db_module.get_conn(host="192.168.1.170")
        finally:
            db_module.db_module.Connect, db_module.get_home = real_connect, real_home
            shutil.rmtree(home, ignore_errors=True)
        self.assertEqual(["SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED"] * 2,
                         [settings.get("init_command") for settings in opened])
        self.assertEqual("192.168.1.170", opened[1]["host"])


@unittest.skipUnless(SETTINGS, "needs SUSANOO_TEST_MARIADB=host:port:user:password")
class MariaDBTest(Files):
    """store() and copy_new_measures() run by MariaDB: databases created as new stations (the tables, the
    migrations), one for a Raspberry Pi, one for the NAS, dropped afterwards. Without the unique key of the migration
    010, as before it (two measures of a second possible): the tests that need it add it."""

    def setUp(self):
        super().setUp()
        import pymysql
        from public_html import db_module
        host, port, user, password = SETTINGS.split(":", 3)
        self.connections = {}
        for station in ("pi", "nas"):
            database = "susanoo_store_test_%s_%d" % (station, os.getpid())
            # As the collector's connections (db_module.get_conn())
            conn = pymysql.connect(host=host, port=int(port), user=user, password=password,
                                   client_flag=pymysql.constants.CLIENT.MULTI_STATEMENTS,
                                   init_command=db_module.SESSION_SETUP)
            curs = conn.cursor()
            curs.execute("DROP DATABASE IF EXISTS " + database)
            curs.execute("CREATE DATABASE " + database)
            conn.select_db(database)
            paths = [os.path.join(REPOSITORY, "bin", "db_initialization1_tables.sql")] + sorted(
                os.path.join(MIGRATIONS, name) for name in os.listdir(MIGRATIONS) if name != MIGRATION_010)
            for path in paths:
                with open(path, encoding="utf-8") as source:
                    curs.execute(source.read())
                while curs.nextset():
                    pass
            curs.execute("INSERT INTO sensors (name, priority, sensor_label) VALUES ('temp', 90, 'T'), ('cpu', 16, 'C')")
            conn.commit()
            self.connections[station] = (conn, database)

    def tearDown(self):
        for conn, database in self.connections.values():
            conn.cursor().execute("DROP DATABASE IF EXISTS " + database)
            conn.close()
        super().tearDown()

    def rows(self, station, synchronised=False):
        conn = self.connections[station][0]
        conn.commit()  # a new snapshot
        curs = conn.cursor()
        curs.execute("SELECT epochtimestamp, measure, sensor" + (", synchronised" if synchronised else "") +
                     " FROM raw_measures ORDER BY sensor, epochtimestamp, measure")
        return [(row[0], row[1], row[2].decode()) + tuple(row[3:]) for row in curs.fetchall()]

    def test_store(self):
        conn = self.connections["nas"][0]
        stored = measures_store.store(conn.cursor(), [(T, 1.5, "temp"), (T + 60, 1.6, "temp")], "collector")
        conn.commit()
        self.assertEqual((2, 0, 0), stored)
        with self.assertLogs("measures_store", level="ERROR"):
            stored = measures_store.store(conn.cursor(), [(T, 1.5, "temp"), (T, 1.7, "temp"), (T + 120, 1.8, "temp")],
                                          "collector")
        conn.commit()
        self.assertEqual((1, 1, 1), stored)
        self.assertEqual([(T, 1.5, "temp"), (T + 60, 1.6, "temp"), (T + 120, 1.8, "temp")], self.rows("nas"))
        self.assertEqual("1.7", self.conflict_lines()[1][6])

    def test_store_with_the_unique_key_of_migration_010(self):
        # The key refuses a second second; ON DUPLICATE KEY UPDATE with no change makes it skip it, not fail
        conn = self.connections["nas"][0]
        with open(os.path.join(MIGRATIONS, MIGRATION_010), encoding="utf-8") as source:
            conn.cursor().execute(source.read())
        measures_store.store(conn.cursor(), [(T, 2.0, "temp"), (T + 60, 1.6, "temp")], "other session")
        conn.commit()
        real = measures_store.stored_values
        reads = []

        def read_before_the_other_session(curs, rows, **options):  # its first read sees nothing yet
            reads.append(rows)
            return {} if len(reads) == 1 else real(curs, rows, **options)
        measures_store.stored_values = read_before_the_other_session
        try:
            with self.assertLogs("measures_store", level="ERROR") as logs:
                stored = measures_store.store(conn.cursor(), [(T, 1.5, "temp"), (T + 60, 1.6, "temp"),
                                                              (T + 120, 1.7, "temp")], "collector")
        finally:
            measures_store.stored_values = real
        conn.commit()
        self.assertEqual((1, 1, 1), stored)
        self.assertEqual([(T, 2.0, "temp"), (T + 60, 1.6, "temp"), (T + 120, 1.7, "temp")], self.rows("nas"))
        self.assertEqual(["temp", str(T), local(T), "2.0", "1.5"], self.conflict_lines()[1][2:])
        self.assertIn("2 measure(s) stored meanwhile by another session (1 with another value", logs.output[0])

    def test_stored_meanwhile_by_another_connection(self):
        # Migration 010 and two connections, as two runs of the collector storing the same seconds: the other one
        # commits after the first read of store(). After the insert, its values must be seen: the same value as stored
        # meanwhile, another one as a conflict with it. Under REPEATABLE READ, a plain read would show the snapshot of
        # the first read again (both taken for conflicts with nothing stored), and MariaDB 11.6 and later refuse the
        # insert, rolling back the whole transaction (1020): the connections are READ COMMITTED (db_module.get_conn())
        import pymysql
        from public_html import db_module
        conn, database = self.connections["nas"]
        with open(os.path.join(MIGRATIONS, MIGRATION_010), encoding="utf-8") as source:
            conn.cursor().execute(source.read())
        conn.commit()
        host, port, user, password = SETTINGS.split(":", 3)
        other = pymysql.connect(host=host, port=int(port), user=user, password=password, database=database,
                                init_command=db_module.SESSION_SETUP)
        real = measures_store.stored_values
        reads = []

        def read_then_the_other_connection_stores(curs, rows, **options):
            values = real(curs, rows, **options)
            reads.append(rows)
            if len(reads) == 1:
                other.cursor().executemany("INSERT INTO raw_measures (epochtimestamp, measure, sensor)"
                                           " VALUES (%s, %s, %s)", [(T, 1.5, "temp"), (T + 60, 1.9, "temp")])
                other.commit()
            return values
        measures_store.stored_values = read_then_the_other_connection_stores
        try:
            with self.assertLogs("measures_store", level="ERROR") as logs:
                stored = measures_store.store(conn.cursor(), [(T, 1.5, "temp"), (T + 60, 1.6, "temp"),
                                                              (T + 120, 1.7, "temp")], "collector")
            conn.commit()
        finally:
            measures_store.stored_values = real
            other.close()
        self.assertEqual((1, 1, 1), stored)
        self.assertEqual([(T, 1.5, "temp"), (T + 60, 1.9, "temp"), (T + 120, 1.7, "temp")], self.rows("nas"))
        self.assertEqual(["temp", str(T + 60), local(T + 60), "1.9", "1.6"], self.conflict_lines()[1][2:])
        self.assertIn("2 measure(s) stored meanwhile by another session (1 with another value", logs.output[0])

    def test_copy_from_a_remote_never_loses_nor_duplicates(self):
        pi, nas = self.connections["pi"][0], self.connections["nas"][0]
        pi.cursor().executemany("INSERT INTO raw_measures (epochtimestamp, measure, sensor) VALUES (%s, %s, %s)",
                                [(T, 1.5, "temp"), (T + 60, 1.6, "temp"), (T + 120, 1.7, "temp"),
                                 (T + 120, 1.9, "temp"),  # two runs of the Pi's collector in the same second
                                 (T, 40.0, "cpu")])
        pi.commit()
        with self.assertLogs("measures_store", level="ERROR"):
            read, stored = measures_store.copy_new_measures(pi, nas, "temp", "copy from pi", 3000)
        self.assertEqual((4, (3, 0, 1)), (read, stored))
        self.assertEqual([(T, 1.5, "temp"), (T + 60, 1.6, "temp"), (T + 120, 1.7, "temp")], self.rows("nas"))
        self.assertEqual("1.9", self.conflict_lines()[1][6])
        self.assertEqual([1, 1, 1, 1], [row[3] for row in self.rows("pi", True) if row[2] == "temp"])
        self.assertEqual([("cpu", 0)], [(row[2], row[3]) for row in self.rows("pi", True) if row[2] == "cpu"])
        # The marking on the Pi failed (e.g. a timeout): copied again next run, found already stored
        pi.cursor().execute("UPDATE raw_measures SET synchronised = FALSE WHERE sensor = 'temp' AND epochtimestamp < %s",
                            (T + 120,))
        pi.commit()
        with self.assertLogs("measures_store", level="ERROR") as logs:
            read, stored = measures_store.copy_new_measures(pi, nas, "temp", "copy from pi", 3000)
        self.assertEqual((2, (0, 2, 0)), (read, stored))
        self.assertIn("copy from pi: 2 measure(s) already stored with the same value", logs.output[0])
        self.assertEqual(3, len(self.rows("nas")))
        self.assertEqual({1}, {row[3] for row in self.rows("pi", True) if row[2] == "temp"})


if __name__ == "__main__":
    unittest.main()
