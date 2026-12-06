"""Tests of the CGI script index.html.py (the home page), run in-process with a fake database module.

The script runs at import (no main()). It imports 'cgi': Python 3.8 to 3.12, or 3.13+ with legacy-cgi (the web
server's venv). Run from the repository root:
    /usr/local/share/susanoo-py-venv/bin/python3 -m unittest discover -s src/test/py -p test_index.py -v
"""
import contextlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import types
import unittest

PUBLIC_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py", "public_html")
# The script imports chart.py from its own (real) directory
sys.path.insert(0, os.path.abspath(PUBLIC_HTML))
NOW = 1764331200  # 2025-11-28 12:00 UTC

try:
    import cgi  # noqa: F401
    CGI_AVAILABLE = True
except ImportError:
    CGI_AVAILABLE = False

SENSORS = [
    (b"temp_ext", 80, "Température <ext>", "°C", None),
    (b"pressure", 50, "Pression", "hPa", None),  # no recent value
    (b"wind_dir", 45, "Direction du vent", "°", None),
    (b"cam1", 5, "Caméra & jardin", "picture", "cam1/2025/11-28/cam1_2025-11-28Z11-30-00.jpg"),
    # Values copied from a remote station: may hold anything
    (b"cam2", 5, "<script>alert(1)</script>", "picture", 'cam2/x" onerror="alert(1).jpg'),
    (b"cam3", 5, "Nouvelle caméra", "picture", None),  # no captures row yet (LEFT JOIN)
]


class Cursor:
    without_migration_005 = False
    wind_dir = 337.0

    def __init__(self):
        self.rows = []

    def execute(self, sql, params=()):
        sql % tuple(repr(param) for param in params)  # as pymysql does: a lone '%' in the SQL would fail
        if "MAX(epochtimestamp)" in sql:
            self.rows = [(b"temp_ext", NOW - 60, 12.3), (b"wind_dir", NOW - 60, Cursor.wind_dir)]
        elif sql.lstrip().startswith("SELECT  name, priority"):
            self.rows = SENSORS
        elif sql.startswith("SELECT name FROM sensors WHERE graph_kind = %s"):
            if Cursor.without_migration_005:
                raise RuntimeError(1054, "Unknown column 'graph_kind' in 'where clause'")
            self.rows = [(b"wind_dir",)] if params == ("direction",) else []
        else:
            raise AssertionError("unexpected SQL: " + sql)

    def fetchall(self):
        return list(self.rows)


@unittest.skipUnless(CGI_AVAILABLE, "needs the cgi module (Python < 3.13, or legacy-cgi)")
class IndexTest(unittest.TestCase):

    def setUp(self):
        self.saved_cwd = os.getcwd()
        self.root = tempfile.mkdtemp(prefix="index-test-")
        # The graph page exists in the web root: thumbnails link to it
        os.makedirs(os.path.join(self.root, "html"))
        for name in ("html/graph.html", "measures.json"):
            open(os.path.join(self.root, name), "w").close()
        os.chdir(self.root)
        fake_db = types.ModuleType("db_module")
        fake_db.get_home = lambda: self.root
        fake_db.epoch_now = lambda: NOW
        fake_db.get_conn = lambda host=None: types.SimpleNamespace(cursor=Cursor, close=lambda: None)
        self.saved_db_module = sys.modules.get("db_module")
        sys.modules["db_module"] = fake_db

    def tearDown(self):
        os.chdir(self.saved_cwd)
        if self.saved_db_module is None:
            sys.modules.pop("db_module", None)
        else:
            sys.modules["db_module"] = self.saved_db_module
        shutil.rmtree(self.root, ignore_errors=True)

    def page(self):
        spec = importlib.util.spec_from_file_location("index_html", os.path.join(PUBLIC_HTML, "index.html.py"))
        module = importlib.util.module_from_spec(spec)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            spec.loader.exec_module(module)  # the script runs at import
        return output.getvalue()

    def test_values_pictures_and_thumbnails(self):
        page = self.page()
        self.assertNotIn("Exception", page)
        self.assertIn("12.3 °C", page)
        self.assertIn('src="captures/cam1/2025/11-28/cam1_2025-11-28Z11-30-00.jpg"', page)
        self.assertIn("2025-11-28Z11-30", page)  # date of the picture
        self.assertIn('href="html/graph.html?sensor=temp_ext"', page)
        self.assertIn("graph.svg?sensor=temp_ext", page)
        self.assertIn("Nouvelle caméra<br/>Pas encore de photo", page)

    def test_directions_as_compass_points(self):
        self.assertIn(">NNO (337°)</td>", self.page())
        try:
            Cursor.without_migration_005 = True  # a station updated by 'git pull' only: values as before
            page = self.page()
        finally:
            Cursor.without_migration_005 = False
        self.assertNotIn("Exception", page)
        self.assertIn(">337.0 °</td>", page)
        self.assertIn("12.3 °C", page)

    def test_direction_without_value(self):
        # A NULL measure (the column allows it, e.g. copied from a remote station) does not break the page
        try:
            Cursor.wind_dir = None
            page = self.page()
        finally:
            Cursor.wind_dir = 337.0
        self.assertNotIn("Exception", page)
        self.assertIn(">None °</td>", page)
        self.assertIn("12.3 °C", page)

    def test_values_from_the_database_are_escaped(self):
        page = self.page()
        self.assertIn("Température &lt;ext&gt;", page)
        self.assertIn("Caméra &amp; jardin", page)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn('x" onerror=', page)
        self.assertIn("captures/cam2/x%22%20onerror%3D%22alert%281%29.jpg", page)


if __name__ == "__main__":
    unittest.main()
