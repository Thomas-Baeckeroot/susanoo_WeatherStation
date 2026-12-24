"""Tests of the CGI script index.html.py (the home page), run in-process with a fake database module.

Run from the repository root:
    /usr/local/share/susanoo-py-venv/bin/python3 -m unittest discover -s src/test/py -p test_index.py -v
"""
import calendar
import configparser
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import types
import unittest

PUBLIC_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py", "public_html")
# The script imports chart.py from its own (real) directory
sys.path.insert(0, os.path.abspath(PUBLIC_HTML))
NOW = 1764331200  # 2025-11-28 12:00 UTC

# name, priority, label, unit, decimals, picture path (LEFT JOIN captures)
SENSORS = [
    (b"temp_ext", 80, "Température <ext>", "°C", 1, None),
    (b"lum_ext", 60, "Luminosité", "lux", 0, None),  # an old value: its time is shown
    (b"counter", 55, "Compteur", "", None, None),  # no decimals set
    (b"pressure", 50, "Pression", "hPa", 1, None),  # no recent value
    (b"wind_dir", 45, "Direction du vent", "°", 0, None),
    (b"cpu", 20, "CPU", "°C", 1, None),
    (b"hidden", 8, "Point de rosée", "°C", 1, None),  # priority 10 or less: not listed
    (b"cam1", 5, "Caméra & jardin", "picture", None, "cam1/2025/11-28/cam1_2025-11-28Z11-30-00.jpg"),
    # Values copied from a remote station: may hold anything
    (b"cam2", 5, "<script>alert(1)</script>", "picture", None, 'cam2/x" onerror="alert(1).jpg'),
    (b"cam3", 5, "Nouvelle caméra", "picture", None, None),  # no captures row yet
]
# sensors.home_group (migration 008)
GROUPS = [(b"temp_ext", "outdoor"), (b"lum_ext", "outdoor"), (b"cpu", "technical"), (b"wind_dir", 'Serre "<x>"'),
          (b"counter", "_photos")]  # a key of the page's own: kept apart


class Cursor:
    missing_migrations = ()  # e.g. ("005", "008"): a station updated by 'git pull' only
    wind_dir = 337.0
    failing = False

    def __init__(self):
        self.rows = []

    def execute(self, sql, params=()):
        sql % tuple(repr(param) for param in params)  # as pymysql does: a lone '%' in the SQL would fail
        if Cursor.failing:
            raise RuntimeError(2013, "Lost connection to server during query")
        if "MAX(epochtimestamp)" in sql:
            self.rows = [(b"temp_ext", NOW - 60, 12.34), (b"wind_dir", NOW - 60, Cursor.wind_dir),
                         (b"lum_ext", NOW - 3 * 3600, 25.0), (b"cpu", NOW - 60, 41.0), (b"counter", NOW - 60, 1234567.0)]
        elif sql.lstrip().startswith("SELECT  name, priority"):
            self.rows = SENSORS
        elif sql.startswith("SELECT name FROM sensors WHERE graph_kind = %s"):
            if "005" in Cursor.missing_migrations:
                raise RuntimeError(1054, "Unknown column 'graph_kind' in 'where clause'")
            self.rows = [(b"wind_dir",)] if params == ("direction",) else []
        elif sql.startswith("SELECT name, home_group FROM sensors"):
            if "008" in Cursor.missing_migrations:
                raise RuntimeError(1054, "Unknown column 'home_group' in 'field list'")
            self.rows = GROUPS
        else:
            raise AssertionError("unexpected SQL: " + sql)

    def fetchall(self):
        return list(self.rows)


class IndexTest(unittest.TestCase):

    def setUp(self):
        self.saved_cwd = os.getcwd()
        self.root = tempfile.mkdtemp(prefix="index-test-")
        # The graph page exists in the web root: tiles link to it
        os.makedirs(os.path.join(self.root, "html"))
        for name in ("html/graph.html", "measures.json"):
            open(os.path.join(self.root, name), "w").close()
        os.chdir(self.root)
        fake_db = types.ModuleType("db_module")
        fake_db.get_home = lambda: self.root
        fake_db.epoch_now = lambda: NOW
        fake_db.get_conn = lambda host=None: types.SimpleNamespace(cursor=Cursor, close=lambda: None)
        # The web server's config: a site in French (the texts expected below)
        self.config = configparser.ConfigParser()
        self.config.read_string("[DEFAULT]\nLanguage = fr\n")
        fake_db.get_config = lambda: self.config
        self.saved_db_module = sys.modules.get("db_module")
        sys.modules["db_module"] = fake_db

    def tearDown(self):
        os.chdir(self.saved_cwd)
        Cursor.missing_migrations, Cursor.wind_dir, Cursor.failing = (), 337.0, False
        os.environ.pop("HTTP_COOKIE", None)
        if self.saved_db_module is None:
            sys.modules.pop("db_module", None)
        else:
            sys.modules["db_module"] = self.saved_db_module
        shutil.rmtree(self.root, ignore_errors=True)

    def page(self):
        spec = importlib.util.spec_from_file_location("index_html", os.path.join(PUBLIC_HTML, "index.html.py"))
        module = importlib.util.module_from_spec(spec)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):  # errors: stderr
            spec.loader.exec_module(module)
            module.main()
        head, _, body = output.getvalue().partition("\n\n")
        self.assertEqual("Content-type: text/html; charset=utf-8", head)
        return body

    def tile(self, page, sensor):
        found = re.search(r'<div class="[^"]*" data-sensor="' + sensor + r'">.*?</a></div>', page)
        self.assertIsNotNone(found, sensor)
        return found.group(0)

    def blocks(self, page):
        return re.findall(r'<section class="block[^"]*" data-block="([^"]*)"', page)

    def test_values_in_tiles(self):
        page = self.page()
        self.assertNotIn("Exception", page)
        temperature = self.tile(page, "temp_ext")
        self.assertIn('class="tile major"', temperature)  # priority above 70
        self.assertIn('href="html/graph.html?sensor=temp_ext"', temperature)
        self.assertIn('<span class="value">12.3<span class="unit"> °C</span></span>', temperature)  # 1 decimal
        self.assertIn('<span class="spark"></span>', temperature)  # its thumbnail, loaded by the page
        self.assertNotIn('class="when"', temperature)  # a recent value: no time
        self.assertIn('class="tile minor"', self.tile(page, "cpu"))  # priority below 35
        self.assertNotIn('data-sensor="hidden"', page)
        # No decimals set: up to 6, without trailing zeros nor exponent
        self.assertIn('<span class="value">1234567</span>', self.tile(page, "counter"))

    def test_old_and_missing_values(self):
        page = self.page()
        light = self.tile(page, "lum_ext")
        self.assertIn('<span class="value">25<span class="unit"> lux</span></span>', light)
        self.assertIn('<span class="when">' + time.strftime("%H:%M", time.localtime(NOW - 3 * 3600)), light)
        pressure = self.tile(page, "pressure")
        self.assertIn('class="tile empty"', pressure)
        self.assertIn("pas de mesure récente", pressure)
        self.assertNotIn("spark", pressure)  # nothing to draw
        self.assertIn("Dernier relevé : " + time.strftime("%-d/%m à %H:%M", time.localtime(NOW - 60)), page)

    def test_pictures(self):
        page = self.page()
        self.assertIn('src="captures/cam1/2025/11-28/cam1_2025-11-28Z11-30-00.jpg"', page)
        self.assertIn('href="html/capture.html?s=cam1"', page)
        self.assertIn('<figure class="photo" data-sensor="cam1">', page)  # reordered, hidden and moved by the visitor
        self.assertIn('loading="lazy"', page)  # not loaded while hidden or in a folded group
        # Time of the picture, from its name in UTC
        taken = time.strftime("%H:%M", time.localtime(calendar.timegm((2025, 11, 28, 11, 30, 0))))
        self.assertIn("Caméra &amp; jardin · " + taken + "</figcaption>", page)
        self.assertIn('<div class="none">Pas encore de photo</div><figcaption>Nouvelle caméra', page)

    def test_groups(self):
        page = self.page()
        # By the highest priority of their sensors, the photos after the first group
        self.assertEqual(["outdoor", "_photos", "db_photos", "_sensors", 'Serre &quot;&lt;x&gt;&quot;', "technical"],
                         self.blocks(page))
        self.assertIn('aria-expanded="true">Extérieur</button><span class="count">2</span>', page)
        self.assertIn('aria-expanded="true">Serre &quot;&lt;x&gt;&quot;</button>', page)  # a key of its own
        self.assertIn('aria-expanded="true">Capteurs</button>', page)  # pressure: no group
        # All its sensors below priority 35: folded until the visitor opens it
        self.assertIn('<section class="block collapsed" data-block="technical" data-folded="1">', page)
        self.assertIn('aria-expanded="false">Technique</button>', page)

    def test_database_without_migrations_005_and_008(self):
        # A station updated by 'git pull' only: one group, values as numbers
        Cursor.missing_migrations = ("005", "008")
        page = self.page()
        self.assertNotIn("Exception", page)
        self.assertEqual(["_sensors", "_photos"], self.blocks(page))
        self.assertIn('<span class="value">337<span class="unit"> °</span></span>', self.tile(page, "wind_dir"))

    def test_directions_as_compass_points(self):
        self.assertIn('<span class="value">NNO (337°)</span>', self.tile(self.page(), "wind_dir"))

    def test_direction_without_value(self):
        # A NULL measure (the column allows it, e.g. copied from a remote station) does not break the page
        Cursor.wind_dir = None
        page = self.page()
        self.assertNotIn("Exception", page)
        self.assertIn('<span class="value">—</span>', self.tile(page, "wind_dir"))

    def test_values_from_the_database_are_escaped(self):
        page = self.page()
        self.assertIn("Température &lt;ext&gt;", page)
        self.assertIn("Caméra &amp; jardin", page)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn('x" onerror=', page)
        self.assertIn("captures/cam2/x%22%20onerror%3D%22alert%281%29.jpg", page)

    def test_scripts_written_into_the_page(self):
        page = self.page()
        # The visitor's choices applied before the first paint, then the page's script: no file to link
        self.assertIn("window.susanooHome", page)
        self.assertIn('classList.add("arranging")', page)  # blocks hidden while tiles are moved between groups
        self.assertIn("function moveItem", page)
        self.assertIn("function loadThumbnails", page)
        self.assertEqual(3, page.count("<script>"))  # choices, texts, html/home.js
        self.assertEqual(3, page.count("</script>"))  # none closed early by the scripts' text
        self.assertIn(".tiles {", page)  # html/home.css

    def test_thumbnails_in_one_request_once_linked(self):
        self.assertIn('data-thumbnails="svg"', self.page())  # until create_server_pages.sh links it
        open(os.path.join(self.root, "thumbnails.json"), "w").close()
        page = self.page()
        self.assertIn('data-thumbnails="json"', page)
        self.assertIn('data-end="' + str(NOW - 60) + '"', page)

    def test_export_page_linked_once_in_the_web_root(self):
        self.assertNotIn('href="export.html"', self.page())  # until create_server_pages.sh links it
        for name in ("export.html", "export.csv"):
            open(os.path.join(self.root, name), "w").close()
        self.assertIn('<a class="button" href="export.html">⬇ Exporter</a>', self.page())

    def test_link_to_the_source_code(self):
        # At the bottom, after the blocks (html/home.js moves them within #blocks only)
        self.assertIn('</main>\n<footer class="source"><a href="https://github.com/Thomas-Baeckeroot/'
                      'susanoo_WeatherStation">Code source sur GitHub</a></footer>\n</div>', self.page())

    def test_link_to_the_health_page(self):
        # Once its links are in the web root (create_server_pages.sh), next to the source code
        for name in ("html/health.html", "health.json"):
            open(os.path.join(self.root, name), "w").close()
        self.assertIn('>Code source sur GitHub</a> · <a href="html/health.html">État de la station</a></footer>',
                      self.page())

    def test_without_graph_page_tiles_link_to_the_large_svg(self):
        os.remove(os.path.join(self.root, "measures.json"))
        self.assertIn('href="graph.svg?sensor=temp_ext&amp;maxepoch=' + str(NOW - 60) + '&amp;width=980"',
                      self.tile(self.page(), "temp_ext"))

    def page_texts(self, page):
        """What the page gives html/home.js: texts of the customisation, languages offered."""
        found = re.search(r"window\.susanooTexts = (.*);\n</script>", page)
        self.assertIsNotNone(found)
        return json.loads(found.group(1))

    def test_english_by_default(self):
        self.config = configparser.ConfigParser()  # no language set
        page = self.page()
        self.assertIn('<html lang="en">', page)
        self.assertIn("<title>Weather station</title>", page)
        self.assertIn("Last reading: ", page)
        self.assertIn('aria-expanded="true">Outdoor</button>', page)
        self.assertIn('aria-expanded="true">Sensors</button>', page)
        self.assertIn('<span class="value">NNW (337°)</span>', self.tile(page, "wind_dir"))
        self.assertIn("no recent measure", self.tile(page, "pressure"))
        self.assertIn('>Customise</button>', page)
        self.assertIn('>Source code on GitHub</a></footer>', page)
        self.assertEqual("Customise", self.page_texts(page)["customise"]["customise"])

    def test_title_and_language_of_the_site(self):
        self.config.read_string("[DEFAULT]\nTitle = Météo <St Benoît> 100 %\n")
        page = self.page()
        self.assertIn('<html lang="fr">', page)
        self.assertIn("<title>Météo &lt;St Benoît&gt; 100 %</title>", page)
        self.assertIn("<h1>Météo &lt;St Benoît&gt; 100 %</h1>", page)
        texts = self.page_texts(page)
        # The catalogues
        self.assertEqual(["de", "en", "es", "fr", "hi", "it", "ja", "pt", "zh"], texts["languages"])
        self.assertEqual(("fr", "fr", "lang"), (texts["language"], texts["site_language"], texts["cookie"]))

    def test_language_chosen_by_the_visitor(self):
        os.environ["HTTP_COOKIE"] = "lang=es"
        page = self.page()
        self.assertIn('<html lang="es">', page)
        self.assertIn('aria-expanded="true">Exterior</button>', page)
        self.assertIn("Última lectura: ", page)
        self.assertEqual(("es", "fr"), (self.page_texts(page)["language"], self.page_texts(page)["site_language"]))
        os.environ["HTTP_COOKIE"] = "lang=xx"  # no such catalogue: the site's
        self.assertIn('<html lang="fr">', self.page())

    def test_database_error_still_gives_a_page(self):
        Cursor.failing = True
        page = self.page()
        self.assertIn('<div class="error">Erreur de lecture de la base de données', page)
        self.assertNotIn("Lost connection", page)  # only in the log: it may name the account and host
        self.assertIn("Aucun relevé récent", page)
        self.assertIn("</html>", page)


if __name__ == "__main__":
    unittest.main()
