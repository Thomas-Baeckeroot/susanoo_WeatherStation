"""Tests of the CGI script health.json.py (the checks of the page html/health.html), run in-process with a fake
database module, in a temporary web root.

Run from the repository root:
    /usr/local/share/susanoo-py-venv/bin/python3 -m unittest discover -s src/test/py -p test_health.py -v
"""
import configparser
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
import unittest.mock

PUBLIC_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py", "public_html")
sys.path.insert(0, os.path.abspath(PUBLIC_HTML))
NOW = 1798122000  # 2026-12-24 14:20 UTC

# name, label, unit, sensor_type, picture path (LEFT JOIN captures), by priority
SENSORS = [
    (b"temp_ext", "Température", "°C", "temperature", None),
    (b"WaterRes", "Cuve", "cm", "distance", None),  # its latest measure is 2 hours old
    (b"pressure", "Pression", "hPa", "pressure", None),  # never measured
    (b"remote_t", "Serre <b>", "°C", "remote:192.168.1.169", None),  # copied from a remote: may hold anything
    (b"grangette", "Caméra", "picture", "camera", "grangette/2026/12-24/grangette_2026-12-24Z14-15-09.jpg"),
    (b"cam_old", None, "picture", "camera", None),  # no folder: no picture
    (b"lum_ext", "Luminosité", "lux", "ignored", None),  # not read: not checked
]
LATEST = [(b"temp_ext", NOW - 60), (b"WaterRes", NOW - 7200), (b"remote_t", NOW - 120), (b"lum_ext", NOW - 999999)]


class Cursor:
    failing = False

    def __init__(self):
        self.rows = []

    def execute(self, sql, params=()):
        sql % tuple(repr(param) for param in params)  # as pymysql does: a lone '%' in the SQL would fail
        if Cursor.failing:
            raise RuntimeError(1045, "Access denied for user 'web'@'localhost' (using password: YES)")
        if "MAX(epochtimestamp)" in sql:
            self.rows = LATEST
        elif "FROM    sensors" in sql:
            self.rows = SENSORS
        else:
            raise AssertionError("unexpected SQL: " + sql)

    def fetchall(self):
        return list(self.rows)


def local_hhmm(epoch):
    return time.strftime("%H:%M", time.localtime(epoch))


class HealthTest(unittest.TestCase):

    def setUp(self):
        self.saved_cwd = os.getcwd()
        self.root = tempfile.mkdtemp(prefix="health-test-")
        os.chdir(self.root)
        self.picture("grangette/2026/12-24/grangette_2026-12-24Z14-15-09.jpg")
        self.picture("grangette/2026/12-23/grangette_2026-12-23Z23-45-09.jpg")
        self.picture("grangette/2026/@eaDir/x_2027-01-01Z00-00-00.jpg")  # Synology's: left out
        self.write("thermal", "47250\n")
        self.write("uptime", "15000.42 50000.00\n")
        fake_db = types.ModuleType("db_module")
        fake_db.get_home = lambda: self.root
        fake_db.epoch_now = lambda: NOW
        fake_db.get_conn = lambda host=None: types.SimpleNamespace(cursor=Cursor, close=lambda: None)
        self.config = configparser.ConfigParser()
        self.config.read_string("[DEFAULT]\nLanguage = fr\n")
        fake_db.get_config = lambda: self.config
        self.saved_db_module = sys.modules.get("db_module")
        sys.modules["db_module"] = fake_db
        spec = importlib.util.spec_from_file_location("health_json", os.path.join(PUBLIC_HTML, "health.json.py"))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.module.THERMAL_ZONE = os.path.join(self.root, "thermal")
        self.module.UPTIME = os.path.join(self.root, "uptime")

    def tearDown(self):
        os.chdir(self.saved_cwd)
        Cursor.failing = False
        os.environ.pop("HTTP_COOKIE", None)
        if self.saved_db_module is None:
            sys.modules.pop("db_module", None)
        else:
            sys.modules["db_module"] = self.saved_db_module
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, name, content):
        with open(os.path.join(self.root, name), "w") as file:
            file.write(content)

    def picture(self, path):
        os.makedirs(os.path.dirname(os.path.join(self.root, "captures", path)), exist_ok=True)
        open(os.path.join(self.root, "captures", path), "w").close()

    def answer(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.module.main()
        head, _, body = output.getvalue().partition("\n\n")
        self.assertEqual("Content-Type: application/json; charset=utf-8\nCache-Control: no-cache", head)
        return json.loads(body)

    def checks(self, document, group):
        return {check["name"]: (check["status"], check["detail"]) for check in document["checks"]
                if check["group"] == group}

    def test_the_latest_measure_of_each_sensor_read(self):
        document = self.answer()
        self.assertEqual({"Température": ("passed", "il y a 1 min (%s)" % local_hhmm(NOW - 60)),
                          "Cuve": ("failed", "il y a 2 h 00 (%s)" % local_hhmm(NOW - 7200)),
                          "Pression": ("failed", "Aucune mesure"),
                          "Serre <b>": ("passed", "il y a 2 min (%s)" % local_hhmm(NOW - 120))},
                         self.checks(document, "measures"))  # not lum_ext: not read
        self.assertEqual("failed", document["status"])
        self.assertEqual({"Accès": ("passed", "Lue par le serveur web")}, self.checks(document, "database"))

    def test_the_newest_picture_of_each_camera(self):
        self.assertEqual({"Caméra": ("passed", "il y a 4 min (%s)" % local_hhmm(NOW - 291)),
                          "cam_old": ("failed", "Aucune photo")},
                         self.checks(self.answer(), "pictures"))

    def test_a_camera_whose_pictures_stopped(self):
        shutil.rmtree(os.path.join(self.root, "captures", "grangette", "2026", "12-24"))
        status, detail = self.checks(self.answer(), "pictures")["Caméra"]
        self.assertEqual("failed", status)
        self.assertTrue(detail.startswith("il y a 14 h 34 ("), detail)  # the 23 Dec one, at 23:45 UTC

    def test_all_well(self):
        global LATEST, SENSORS
        saved = LATEST, SENSORS
        try:
            LATEST = [(b"temp_ext", NOW - 60)]
            SENSORS = [row for row in saved[1] if row[0] in (b"temp_ext", b"grangette")]
            with unittest.mock.patch.object(self.module, "disk_check",
                                            lambda texts: self.module.check("system", "Disque", "passed", "")):
                document = self.answer()
        finally:
            LATEST, SENSORS = saved
        self.assertEqual("passed", document["status"])  # the load and the start: information only
        self.assertEqual(["passed", "passed", "passed", "passed", "passed", "info", "info"],
                         [check["status"] for check in document["checks"]])

    def test_database_unreachable(self):
        Cursor.failing = True
        document = self.answer()
        self.assertEqual("failed", document["status"])
        self.assertEqual({"Accès": ("failed", "Inaccessible (détails dans le journal du serveur web)")},
                         self.checks(document, "database"))
        self.assertNotIn("web'@'localhost", json.dumps(document))  # the error in the log only
        self.assertIn("Température du processeur", self.checks(document, "system"))  # the other checks still made

    def test_system(self):
        system = self.checks(self.answer(), "system")
        self.assertEqual(("passed", "47.2 °C"), system["Température du processeur"])
        status, detail = system["Charge du processeur"]
        self.assertEqual("info", status)
        self.assertRegex(detail, r"^\d+\.\d\d / \d+\.\d\d / \d+\.\d\d \(1, 5, 15 min ; \d+ cœurs\)$")
        self.assertEqual(("info", "il y a 4 h 10 (%s)" % local_hhmm(NOW - 15000.42)), system["Démarrage du système"])
        status, detail = system["Disque des photos"]
        self.assertRegex(detail, r"^\d+ % utilisé, \d+\.\d Go libres$")

    def test_processor_temperature(self):
        for millidegrees, status in (("69999", "passed"), ("70000", "warning"), ("80500", "failed")):
            self.write("thermal", millidegrees)
            self.assertEqual(status, self.checks(self.answer(), "system")["Température du processeur"][0])
        os.remove(os.path.join(self.root, "thermal"))  # e.g. a NAS
        self.assertEqual(("info", "Non disponible"), self.checks(self.answer(), "system")["Température du processeur"])

    def test_disk_of_the_pictures(self):
        def disk(used, available):
            # 'df' counts the used and the available blocks: those reserved for root (free - available) left out
            return types.SimpleNamespace(f_blocks=used + available + 50, f_bfree=available + 50, f_bavail=available,
                                         f_frsize=1000000000)
        for used, available, status in ((84, 16, "passed"), (85, 15, "warning"), (95, 5, "failed")):
            with unittest.mock.patch.object(self.module.os, "statvfs", lambda path: disk(used, available)):
                self.assertEqual((status, "%d %% utilisé, %d.0 Go libres" % (used, available)),
                                 self.checks(self.answer(), "system")["Disque des photos"])

    def test_ages(self):
        texts = self.module.i18n.Texts("en")
        self.assertEqual(["0 s", "45 s", "1 min", "59 min", "1 h 00", "3 h 05", "47 h 59", "2 days"],
                         [self.module.age_text(seconds, texts)
                          for seconds in (-3, 45, 60, 3599, 3600, 11100, 2 * 86400 - 1, 2 * 86400)])

    def test_texts_of_the_page_in_the_visitors_language(self):
        os.environ["HTTP_COOKIE"] = "lang=de"
        document = self.answer()
        self.assertEqual("de", document["page"]["language"])
        self.assertEqual("Zustand der Station", document["page"]["texts"]["health"]["title"])
        self.assertEqual(("failed", "Kein Messwert"), self.checks(document, "measures")["Pression"])


if __name__ == "__main__":
    unittest.main()
