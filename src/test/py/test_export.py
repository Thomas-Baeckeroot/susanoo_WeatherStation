"""Tests of the export of the measures as CSV files: csv_export.py, the CGI scripts export.csv.py and export.html.py
(run in-process with a fake database module), and, when a MariaDB server is given, the queries themselves.

Run from the repository root:
    /usr/local/share/susanoo-py-venv/bin/python3 -m unittest discover -s src/test/py -p test_export.py -v
The queries against a disposable MariaDB server (a database susanoo_export_test_<pid> created and dropped there),
e.g. a Docker container 'docker run -d --rm -e MARIADB_ROOT_PASSWORD=test -e TZ=Europe/Paris -p 127.0.0.1:33307:3306
mariadb:10.11' (10.3 for the Raspberry Pis):
    SUSANOO_TEST_MARIADB=127.0.0.1:33307:root:test python3 -m unittest discover -s src/test/py -p test_export.py -v
"""
import configparser
import contextlib
import datetime
import faulthandler
import fcntl
import glob
import importlib.util
import io
import json
import math
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import types
import unittest
import urllib.parse
from unittest import mock
import xml.etree.ElementTree as ElementTree
import zipfile

PUBLIC_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py", "public_html")
REPOSITORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
sys.path.insert(0, os.path.abspath(PUBLIC_HTML))

import csv_export  # noqa: E402
import i18n  # noqa: E402
import xlsx  # noqa: E402

DAY = 86400
SHEET = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def sheet_rows(data):
    """[[(style, value or text)]] of the rows of an Excel file of xlsx.Book (bytes): each part read as XML."""
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        assert book.testzip() is None
        for name in book.namelist():
            ElementTree.fromstring(book.read(name))
        sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in sheet.iter(SHEET + "row"):
        cells = []
        for cell in row:
            value = cell.find(SHEET + "v")
            text = cell.find(SHEET + "is/" + SHEET + "t")
            cells.append((cell.get("s"), value.text if value is not None else text.text if text is not None else None))
        rows.append(cells)
    return rows


@contextlib.contextmanager
def timezone(name):
    """Local time of this process in the time zone `name` inside the block: yields True, or False where
    time.tzset() is missing (Synology's Python), the local time then being unchanged (as test_chart.py's)."""
    if not hasattr(time, "tzset"):
        yield False
        return
    saved = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield True
    finally:
        if saved is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = saved
        time.tzset()


def midnight(year, month, day):
    return int(time.mktime((year, month, day, 0, 0, 0, 0, 0, -1)))


# name, priority, label, unit, decimals, cumulative
SENSORS = [(b"temp_ext", 90, "Température", "°C", 1, 0), (b"dv_temp", 89, 'Température "Davis"; dehors', "°C", 1, 0),
           (b"dv_wdir", 66, "Direction du vent", "°", 0, 0),
           (b"dv_rain", 65, "Pluie depuis minuit", "mm", 1, 1),
           (b"cpu", 16, "=CPU", "°C", 1, 0), (b"old", 5, "<b>Ancien</b>", "cm", None, 0),
           (b"nodata", 4, "Sans mesure", "", 1, 0)]
GROUPS = [(b"temp_ext", "outdoor"), (b"dv_temp", "outdoor"), (b"dv_wdir", "wind"), (b"dv_rain", "rain"),
          (b"cpu", "technical")]


def measures_of(name, start, end):
    """[(epoch, value)] of the fake station in [start, end): every minute, or 15 min for the Davis ones."""
    if name == "temp_ext":
        return [(epoch, 3.0 + epoch // 60 % 10 / 10.0) for epoch in range(start - start % 60, end, 60)
                if epoch >= start]
    if name == "cpu":
        return [(epoch, 41.0) for epoch in range(start - start % 60, end, 60) if epoch >= start]
    if name in ("dv_temp", "dv_wdir", "dv_rain"):
        epochs = [epoch for epoch in range(start - start % 900, end, 900) if epoch >= start]
        if name == "dv_temp":
            return [(epoch, 2.5) for epoch in epochs]
        if name == "dv_rain":  # the rain since midnight: 0.2 mm every 15 min from 06:00 to 12:00 (local), 4.8 mm a day
            minutes = [time.localtime(epoch).tm_hour * 60 + time.localtime(epoch).tm_min for epoch in epochs]
            return [(epoch, round(0.2 * (max(0, min(minute, 720) - 360) // 15), 1))
                    for epoch, minute in zip(epochs, minutes)]
        return [(epoch, 350.0 if epoch // 900 % 2 else 10.0) for epoch in epochs]  # around the north
    return []


class FakeCursor:
    """Answers the queries of csv_export.py: its GROUP_CONCAT texts computed in Python from measures_of() (what
    MariaDB computes is checked by MariaDBExportTest)."""
    failing_after = None  # number of bucket queries answered before one fails (e.g. a lost connection)
    now = None
    zone_shift = 0  # seconds added to MariaDB's local times: its time zone not the web server's

    def __init__(self, log):
        self.log = log
        self.rows = []

    def execute(self, sql, params=()):
        sql % tuple(repr(param) for param in params)  # as pymysql does: a lone '%' in the SQL would fail
        sql = " ".join(sql.split())
        self.log.append((sql, params))
        if sql.startswith("SET SESSION"):
            self.rows = []
        elif sql.startswith("SELECT FROM_UNIXTIME(%s), FROM_UNIXTIME(%s)"):
            self.rows = [tuple(datetime.datetime.fromtimestamp(epoch + FakeCursor.zone_shift) for epoch in params)]
        elif sql.startswith("SELECT name, priority, sensor_label"):
            self.rows = SENSORS
        elif sql.startswith("SELECT name FROM sensors WHERE graph_kind"):
            self.rows = [(b"dv_wdir",)]
        elif sql.startswith("SELECT name, home_group"):
            self.rows = GROUPS
        elif sql.startswith("SELECT sensor, MIN(epochtimestamp), MAX(epochtimestamp)"):
            now = FakeCursor.now
            self.rows = [(b"temp_ext", now - 400 * DAY, now - 60), (b"dv_temp", now - 2 * DAY, now - 900),
                         (b"dv_wdir", now - 2 * DAY, now - 900), (b"dv_rain", now - 2 * DAY, now - 900),
                         (b"cpu", now - 400 * DAY, now - 60), (b"old", 1600000000, 1650000000)]
        elif sql.startswith("SELECT epochtimestamp FROM raw_measures"):
            interval = {"dv_temp": 900, "dv_wdir": 900, "dv_rain": 900, "old": 3600}.get(params[0], 60)
            self.rows = [(FakeCursor.now - 60 - index * interval,) for index in range(11)]
        elif sql.startswith("SELECT GROUP_CONCAT"):
            buckets = [s for s in self.log if s[0].startswith("SELECT GROUP_CONCAT")]
            if FakeCursor.failing_after is not None and len(buckets) > FakeCursor.failing_after:
                raise RuntimeError(2013, "Lost connection to server 'db.example' during query")
            self.rows = [(self.buckets(sql, *params),)]
        else:
            raise AssertionError("unexpected SQL: " + sql)

    @staticmethod
    def buckets(sql, name, start, end):
        daily = "TO_DAYS" in sql or "DIV 86400" in sql
        step = DAY if daily else int(re.search(r"GROUP BY epochtimestamp DIV (\d+)", sql).group(1))
        with_key = re.search(r"CONCAT_WS\(';', (MIN\(epochtimestamp\) DIV|DATE\(FROM_UNIXTIME\(MIN\(epochtimestamp"
                             r"\)\)\), DATE)", sql) is not None
        aggregates = re.findall(r"ROUND\((AVG|MIN|MAX)\(measure\), (\d+)\)", sql)  # in the order of the columns
        decimals = [int(d) for _, d in aggregates]
        direction = "ATAN2" in sql
        if direction:
            decimals = [int(re.search(r"360\), (\d+)\), 360\)", sql).group(1))]
        grouped = {}
        for epoch, value in measures_of(name, start, end):
            key = time.strftime("%Y-%m-%d", time.localtime(epoch)) if daily else str(epoch // step)
            grouped.setdefault(key, []).append((epoch, value))
        lines = []
        for key in sorted(grouped):
            values = [value for _, value in grouped[key]]
            if direction:
                north = sum(math.cos(math.radians(v)) for v in values) / len(values)
                east = sum(math.sin(math.radians(v)) for v in values) / len(values)
                columns = [round(math.degrees(math.atan2(east, north)) % 360, decimals[0]) % 360]
            else:
                functions = {"AVG": lambda measures: sum(measures) / len(measures), "MIN": min, "MAX": max}
                columns = [functions[function](values) for function, _ in aggregates]
            label = key if daily else time.strftime("%Y-%m-%d %H:%M", time.localtime(int(key) * step))
            fields = ([key] if with_key else []) + [label] + ["%.*f" % (d, v) for d, v in zip(decimals, columns)]
            lines.append(";".join(fields))
        return "\n".join(lines) or None

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class CancelledDownload(io.BytesIO):
    """The output of a CGI script whose visitor leaves after `writes` writes (1: the headers and the header line,
    written at once)."""

    def __init__(self, writes=1):
        super().__init__()
        self.left = writes

    def write(self, data):
        if self.left <= 0:
            raise BrokenPipeError(32, "Broken pipe")
        self.left -= 1
        return super().write(data)


class CsvExportTest(unittest.TestCase):

    def test_chunks_from_local_midnights(self):
        with timezone("Europe/Paris") as changed:
            if not changed and time.localtime(midnight(2026, 7, 1)).tm_gmtoff != 7200:
                self.skipTest("needs time.tzset() or a CET / CEST local time")
            start, end = midnight(2026, 10, 1), midnight(2026, 11, 15)
            minutes = csv_export.chunks(start, end, 60)
            self.assertEqual(7, len(minutes))  # 45 days in weeks
            self.assertEqual((start, end), (minutes[0][0], minutes[-1][1]))
            for chunk_start, chunk_end, _ in minutes:
                self.assertEqual((0, 0), time.localtime(chunk_start)[3:5])  # local midnights, summer time or not
            days = csv_export.chunks(start, end, DAY)
            # The clocks go back on 25 October: that chunk's local days computed by MariaDB (offset None)
            self.assertEqual([(midnight(2026, 10, 1), midnight(2026, 10, 31), None),
                              (midnight(2026, 10, 31), end, 3600)], days)
            self.assertEqual([0, 0], [offset for _, _, offset in csv_export.chunks(start, end, 3600)])

    def test_dates(self):
        with timezone("Europe/Paris"):
            self.assertEqual(midnight(2026, 3, 30), csv_export.local_midnight("2026-03-29", days_after=1))
            self.assertEqual(midnight(2026, 3, 30) - midnight(2026, 3, 29), 23 * 3600)  # summer time
            self.assertEqual("2026-03-29", csv_export.local_date(midnight(2026, 3, 29) + 3600))
        for text in ("2026-02-30", "26-01-01", "2026-1-1", "", None, "2026-01-01x", "9999-12-31"):
            with self.subTest(text):
                self.assertIsNone(csv_export.local_midnight(text, days_after=1))

    def test_estimated_rows(self):
        minutes, davis = (0, 10 * DAY, 60), (0, 10 * DAY, 900)  # (first, last, interval)
        self.assertEqual(1440, csv_export.estimated_rows(DAY, 2 * DAY, 60, [minutes, davis]))
        self.assertEqual(96, csv_export.estimated_rows(DAY, 2 * DAY, 60, [davis]))  # every 15 min: a line per record
        self.assertEqual(24, csv_export.estimated_rows(DAY, 2 * DAY, 3600, [minutes, davis]))
        # Not before the first measure nor after the last one
        self.assertEqual(1440, csv_export.estimated_rows(-100 * DAY, DAY, 60, [minutes]))
        self.assertEqual(2, csv_export.estimated_rows(9 * DAY, 20 * DAY, DAY, [minutes]))
        self.assertEqual(0, csv_export.estimated_rows(20 * DAY, 30 * DAY, DAY, [minutes]))
        self.assertEqual(0, csv_export.estimated_rows(0, DAY, 60, []))

    def test_queries(self):
        sensor = {"name": "temp_ext", "decimals": 1, "direction": False, "cumulative": False}
        sql = csv_export.bucket_sql(sensor, 60, True, 0)
        sql % ("'temp_ext'", 0, 60)  # as pymysql formats it: a lone '%' would fail
        self.assertIn("GROUP BY epochtimestamp DIV 60", sql)
        self.assertIn("ROUND(AVG(measure), 1)", sql)  # to the minute: the measure, its decimals
        self.assertNotIn("MIN(measure)", sql)  # neither min nor max to the minute
        sql = csv_export.bucket_sql(sensor, 3600, True, 0, with_key=False)
        self.assertIn("ROUND(AVG(measure), 2), '')", sql)
        self.assertIn("ROUND(MIN(measure), 1)", sql)
        self.assertNotIn("CONCAT_WS(';', MIN(epochtimestamp) DIV", sql)
        self.assertIn("GROUP BY (epochtimestamp + 3600) DIV 86400",
                      csv_export.bucket_sql(sensor, DAY, False, 3600))
        self.assertIn("GROUP BY TO_DAYS(FROM_UNIXTIME(epochtimestamp))",
                      csv_export.bucket_sql(sensor, DAY, False, None))
        sql = csv_export.bucket_sql(dict(sensor, direction=True), 600, True, 0)
        self.assertIn("ATAN2(AVG(SIN(RADIANS(measure))), AVG(COS(RADIANS(measure))))", sql)
        self.assertNotIn("MIN(measure)", sql)  # the min and max of angles mean nothing
        # A running total (the rain since midnight): its value at the end of the bucket, with its decimals
        for step in (600, 3600, DAY):
            sql = csv_export.bucket_sql(dict(sensor, cumulative=True), step, True, 3600)
            self.assertIn("ROUND(MAX(measure), 1)", sql)
            self.assertNotIn("AVG(measure)", sql)
            self.assertNotIn("MIN(measure)", sql)

    def test_lines_of_several_sensors_merged(self):
        sensors = [{"name": "a", "decimals": 1, "direction": False, "cumulative": False},
                   {"name": "b", "decimals": 1, "direction": False, "cumulative": False},
                   {"name": "c", "decimals": 0, "direction": True, "cumulative": False}]
        texts = {"a": "29900001;2026-12-07 00:01;3.1;3.0;3.2\n29900000;2026-12-07 00:00;3.0;3.0;3.0",
                 "b": "29900002;2026-12-07 00:02;2.5;2.5;2.5\n29900000;2026-12-07 00:00;2.4;2.4;2.4", "c": None}

        class Cursor:
            def execute(self, sql, params):
                self.text = texts[params[0]]

            def fetchone(self):
                return (self.text,)

        lines = csv_export.chunk_lines(Cursor(), sensors, 600, True, 0, DAY, 0)
        self.assertEqual(["2026-12-07 00:00;3.0;3.0;3.0;2.4;2.4;2.4;", "2026-12-07 00:01;3.1;3.0;3.2;;;;",
                          "2026-12-07 00:02;;;;2.5;2.5;2.5;"], lines)
        self.assertEqual("2026-12-07 00:00;3,0\r\n2026-12-07 00:01;", csv_export.localised(
            ["2026-12-07 00:00;3.0", "2026-12-07 00:01;"], ";", ","))
        self.assertEqual("2026-12-07 00:00,3.0,,2.5", csv_export.localised(["2026-12-07 00:00;3.0;;2.5"], ",", "."))

    def test_header(self):
        sensors = [{"label": 'Température "Davis"; dehors', "unit": "°C", "direction": False, "cumulative": False},
                   {"label": "Direction", "unit": "°", "direction": True, "cumulative": False},
                   {"label": "Pluie depuis minuit", "unit": "mm", "direction": False, "cumulative": True},
                   {"label": "=1+1", "unit": "", "direction": False, "cumulative": False}]  # a formula: as a text
        texts = i18n.Texts("fr")
        self.assertEqual('Date;"Température ""Davis""; dehors (°C) moyenne";'
                         '"Température ""Davis""; dehors (°C) min";"Température ""Davis""; dehors (°C) max";'
                         'Direction (°);Pluie depuis minuit (mm) cumul;\'=1+1 moyenne;\'=1+1 min;\'=1+1 max',
                         csv_export.header(sensors, 3600, True, texts, ";"))
        self.assertEqual('Date;"Température ""Davis""; dehors (°C)";Direction (°);Pluie depuis minuit (mm) cumul;'
                         '\'=1+1', csv_export.header(sensors, DAY, False, texts, ";"))
        self.assertEqual('Date;"Température ""Davis""; dehors (°C)";Direction (°);Pluie depuis minuit (mm);\'=1+1',
                         csv_export.header(sensors, 60, True, texts, ";"))  # to the minute: the measures

    def test_dialect_and_file_name(self):
        self.assertEqual((";", ","), csv_export.dialect(i18n.Texts("fr")))
        self.assertEqual((",", "."), csv_export.dialect(i18n.Texts("en")))
        self.assertEqual((",", "."), csv_export.dialect(i18n.Texts("ja")))
        # Chosen on the page: the separators of the computer's regional settings, whatever the page's language
        self.assertEqual((",", "."), csv_export.dialect(i18n.Texts("fr"), "csv-comma"))
        self.assertEqual((";", ","), csv_export.dialect(i18n.Texts("en"), "csv-semicolon"))
        self.assertEqual((";", ","), csv_export.dialect(i18n.Texts("fr"), "xlsx"))
        sensors = [{"name": "temp_ext"}]
        self.assertEqual("meteo_temp_ext_2026-11-01_2026-11-30.xlsx",
                         csv_export.file_name(i18n.Texts("fr"), sensors, "2026-11-01", "2026-11-30", "xlsx"))
        self.assertEqual("meteo_temp_ext_2026-11-01_2026-11-30.csv",
                         csv_export.file_name(i18n.Texts("fr"), sensors, "2026-11-01", "2026-11-30"))
        self.assertEqual("weather_2026-11-01_2026-11-30.csv",
                         csv_export.file_name(i18n.Texts("en"), sensors * 2, "2026-11-01", "2026-11-30"))
        for code in i18n.languages():  # a name that any browser and file system takes
            with self.subTest(code):
                self.assertRegex(i18n.Texts(code)("export.file_name"), r"^[a-z0-9_-]+$")
                self.assertIn(i18n.Texts(code)("format.decimal"), (",", "."))


class XlsxTest(unittest.TestCase):
    def test_dates(self):
        # Excel's numbers of days (shown as dates): 1 January 2000 is its day 36526
        self.assertEqual("36526", xlsx.serial("2000-01-01"))
        self.assertEqual("36526.5", xlsx.serial("2000-01-01 12:00"))
        self.assertEqual("46363.981944444444", xlsx.serial("2026-12-07 23:34"))

    def test_book(self):
        out = io.BytesIO()
        book = xlsx.Book(out, "meteo", ["Date", "<b>Ancien</b> & \"Davis\"", "=CPU\x01"], False)
        book.rows(["2026-12-07 00:00;3.0;;-0.5", "2026-12-07 00:10;;2.5;"])
        book.rows(["2026-12-07 00:20;1;2;3"])
        book.note("Export incomplet")
        book.close()
        book.close()  # once only
        self.assertEqual([[("3", "Date"), ("3", '<b>Ancien</b> & "Davis"'), ("3", "=CPU")],  # texts, not formulas
                          [("1", "46363.0"), (None, "3.0"), (None, None), (None, "-0.5")],
                          [("1", "46363.006944444445"), (None, None), (None, "2.5"), (None, None)],
                          [("1", "46363.01388888889"), (None, "1"), (None, "2"), (None, "3")],
                          [(None, "Export incomplet")]], sheet_rows(out.getvalue()))
        with zipfile.ZipFile(io.BytesIO(out.getvalue())) as book:
            self.assertEqual(["[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels",
                              "xl/styles.xml", "xl/worksheets/sheet1.xml"], book.namelist())
            self.assertIn(b'<sheet name="meteo" sheetId="1" r:id="rId1"/>', book.read("xl/workbook.xml"))
            self.assertIn(b'<col min="1" max="1" width="17" customWidth="1"/>',  # a time not shown as "####"
                          book.read("xl/worksheets/sheet1.xml"))


class ExportScriptsTest(unittest.TestCase):
    """export.csv.py and export.html.py, run in-process with a fake db_module (FakeCursor)."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="export-test-")
        self.queries = []
        fake_db = types.ModuleType("db_module")
        fake_db.get_home = lambda: self.home
        fake_db.get_conn = lambda host=None: types.SimpleNamespace(
            cursor=lambda: FakeCursor(self.queries), close=lambda: None)
        self.config = configparser.ConfigParser()
        self.config.read_string("[DEFAULT]\nLanguage = fr\n")  # a site in French
        fake_db.get_config = lambda: self.config
        self.saved_db_module = sys.modules.get("db_module")
        sys.modules["db_module"] = fake_db
        FakeCursor.now = int(time.time())

    def tearDown(self):
        if self.saved_db_module is None:
            sys.modules.pop("db_module", None)
        else:
            sys.modules["db_module"] = self.saved_db_module
        for name in ("QUERY_STRING", "HTTP_COOKIE"):
            os.environ.pop(name, None)
        FakeCursor.failing_after = None
        FakeCursor.zone_shift = 0
        shutil.rmtree(self.home, ignore_errors=True)

    def run_script(self, name, query, output=None, **settings):
        """(headers, body) of a CGI script, both bytes; `output`: the binary stream the script writes to; `settings`:
        constants of the script changed for the test."""
        spec = importlib.util.spec_from_file_location(name.replace(".", "_"), os.path.join(PUBLIC_HTML, name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for setting, value in settings.items():
            setattr(module, setting, value)
        os.environ["QUERY_STRING"] = query
        raw = output or io.BytesIO()
        stdout = io.TextIOWrapper(raw, encoding="utf-8", newline="")
        with contextlib.redirect_stdout(stdout):
            module.main()
            stdout.flush()
        stdout.detach()  # else closing the wrapper (garbage collected) closes `raw`, read below and by the caller
        if output is not None:
            return None, None
        head, _, body = raw.getvalue().replace(b"\r\n\r\n", b"\n\n", 1).partition(b"\n\n")
        return head.decode("ascii"), body

    def days_ago(self, days):
        return csv_export.local_date(FakeCursor.now - days * DAY)

    def test_csv_file(self):
        first, last = self.days_ago(1), self.days_ago(1)
        head, body = self.run_script("export.csv", "sensor=temp_ext&sensor=dv_temp,dv_wdir&from=" + first + "&to=" +
                                     last + "&step=3600&minmax=1")
        self.assertIn("Content-Type: text/csv; charset=utf-8", head)
        self.assertIn('Content-Disposition: attachment; filename="meteo_' + first + "_" + last + '.csv"', head)
        self.assertTrue(body.startswith(b"\xef\xbb\xbfDate;"))  # UTF-8 BOM: Excel reads the accents
        lines = body.decode("utf-8-sig").split("\r\n")
        self.assertEqual('Date;Température (°C) moyenne;Température (°C) min;Température (°C) max;'
                         '"Température ""Davis""; dehors (°C) moyenne";"Température ""Davis""; dehors (°C) min";'
                         '"Température ""Davis""; dehors (°C) max";Direction du vent (°)', lines[0])
        self.assertEqual(first + " 00:00;3,45;3,0;3,9;2,50;2,5;2,5;0,0", lines[1])  # decimal commas
        self.assertEqual(24, len([line for line in lines[1:] if line]), lines[-3:])  # 23 or 25 on clock changes
        self.assertEqual("", lines[-1])  # a line break after the last line
        # One query per sensor and chunk; the session's limits set first
        sessions = [params for sql, params in self.queries if sql.startswith("SET SESSION")]
        self.assertEqual([(csv_export.MAX_STATEMENT_SECONDS,), (csv_export.GROUP_CONCAT_BYTES,)], sessions)
        self.assertEqual(3, len([sql for sql, _ in self.queries if sql.startswith("SELECT GROUP_CONCAT")]))

    def test_csv_file_in_english(self):
        os.environ["HTTP_COOKIE"] = "lang=en"  # the visitor's language: a comma between columns, decimal points
        day = self.days_ago(1)
        head, body = self.run_script("export.csv", "sensor=temp_ext&from=" + day + "&to=" + day + "&step=86400")
        self.assertIn('filename="weather_temp_ext_' + day + "_" + day + '.csv"', head)
        self.assertEqual(["Date,Température (°C)", day + ",3.45", ""], body.decode("utf-8-sig").split("\r\n"))

    def test_every_measure(self):
        # To the minute: the measures themselves, with their decimals (no min nor max); Davis every 15 min
        day = self.days_ago(1)
        head, body = self.run_script("export.csv", "sensor=dv_temp&sensor=temp_ext&from=" + day + "&to=" + day +
                                     "&minmax=1")
        lines = body.decode("utf-8-sig").split("\r\n")
        self.assertEqual('"Température ""Davis""; dehors (°C)";Température (°C)', lines[0].partition(";")[2])
        self.assertEqual([day + " 00:00;2,5;3,0", day + " 00:01;;3,1"], lines[1:3])
        self.assertIn(len(lines), (24 * 60 + 2, 23 * 60 + 2, 25 * 60 + 2))

    def error_page(self, query):
        head, body = self.run_script("export.csv", query)
        self.assertIn("Content-Type: text/html; charset=utf-8", head)
        self.assertFalse(any(sql.startswith("SELECT GROUP_CONCAT") for sql, _ in self.queries))
        del self.queries[:]
        return body.decode("utf-8")

    def test_requests_refused(self):
        today = self.days_ago(0)
        self.assertIn("Choisissez au moins un capteur.", self.error_page("from=" + today + "&to=" + today))
        self.assertIn("Capteur inconnu : nope, cam&#x27;",
                      self.error_page("sensor=temp_ext,nope&sensor=cam'&from=" + today + "&to=" + today))
        for period in ("from=2026-12-02&to=2026-12-01", "from=2026-02-30&to=2026-03-01", "to=2026-02-30",
                       "to=2026-11-30%0A", "to=" + urllib.parse.quote("٢٠٢٦-١١-٣٠"),  # the file name's header line
                       "from=" + self.days_ago(-1),  # after today, the default end
                       "from=" + today + "&to=" + self.days_ago(-5)):  # far in the future: nothing to read
            with self.subTest(period):
                self.assertIn("Période invalide", self.error_page("sensor=temp_ext&" + period))
        # More lines than Excel opens: from the first measure of 'old' (2020) to the minute of temp_ext
        page = self.error_page("sensor=temp_ext,old&from=" + self.days_ago(3000) + "&to=" + today)
        self.assertIn(" lignes : plus qu&#x27;Excel n&#x27;en ouvre (1048574)", page)
        self.assertIn('<a href="export.html" onclick="history.back(); return false;">← Retour</a>', page)
        # temp_ext alone: measured for 400 days, ~576 000 lines (none before its first measure): served (its
        # headers and header line only: the visitor leaves, as reading it all with FakeCursor takes a minute on the NAS)
        output = CancelledDownload()
        self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(3000) + "&to=" + today, output=output)
        self.assertTrue(output.getvalue().startswith(b"Content-Type: text/csv"))

    def test_running_total(self):
        # The rain since midnight: each period's value is the total at its end (the largest), a day's is the day's
        # rain; one column, even with the min and max (which a total does not have)
        first, last = self.days_ago(2), self.days_ago(1)
        _, body = self.run_script("export.csv", "sensor=temp_ext,dv_rain&from=" + first + "&to=" + last +
                                  "&step=86400&minmax=1")
        lines = body.decode("utf-8-sig").split("\r\n")
        self.assertEqual("Date;Température (°C) moyenne;Température (°C) min;Température (°C) max;"
                         "Pluie depuis minuit (mm) cumul", lines[0])
        self.assertEqual([first + ";3,45;3,0;3,9;4,8", last + ";3,45;3,0;3,9;4,8", ""], lines[1:])
        _, body = self.run_script("export.csv", "sensor=dv_rain&from=" + first + "&to=" + first + "&step=3600")
        lines = body.decode("utf-8-sig").split("\r\n")
        self.assertEqual("Date;Pluie depuis minuit (mm) cumul", lines[0])
        self.assertIn(first + " 05:00;0,0", lines)
        self.assertIn(first + " 07:00;1,4", lines)  # at 07:45: 0.8 mm at 07:00, then 0.2 mm every 15 min
        self.assertIn(first + " 12:00;4,8", lines)
        self.assertIn(first + " 23:00;4,8", lines)

    def test_link_without_dates(self):
        # A link kept as a bookmark: without "from", from the first measure of the sensors (dv_temp and dv_wdir:
        # 2 days ago); without "to", up to today. All their measures, always up to date
        first, today = self.days_ago(2), self.days_ago(0)
        head, body = self.run_script("export.csv", "sensor=dv_temp,dv_wdir")
        self.assertIn('filename="meteo_' + first + "_" + today + '.csv"', head)
        lines = body.decode("utf-8-sig").split("\r\n")
        self.assertTrue(lines[1].startswith(first + " 00:00;"), lines[1])
        self.assertTrue(lines[-2].startswith(today + " "), lines[-2])
        head, _ = self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(1))
        self.assertIn('filename="meteo_temp_ext_' + self.days_ago(1) + "_" + today + '.csv"', head)
        head, _ = self.run_script("export.csv", "sensor=dv_temp&to=" + self.days_ago(1))
        self.assertIn('filename="meteo_dv_temp_' + first + "_" + self.days_ago(1) + '.csv"', head)
        # Up to a day before its first measure: that day only
        head, _ = self.run_script("export.csv", "sensor=dv_temp&to=" + self.days_ago(10))
        self.assertIn('filename="meteo_dv_temp_' + self.days_ago(10) + "_" + self.days_ago(10) + '.csv"', head)

    def test_file_cut_at_the_lines_excel_opens(self):
        # More lines than estimated (e.g. a sensor measured more often in the past): the file stops before
        # Excel's limit, its last line telling why and what to choose instead
        with mock.patch.object(csv_export, "MAX_ROWS", 1000), mock.patch.object(csv_export, "estimated_rows",
                                                                               return_value=0):
            head, body = self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(1) + "&to=" +
                                         self.days_ago(0))
        self.assertIn("text/csv", head)
        lines = body.decode("utf-8-sig").split("\r\n")
        self.assertEqual(1000, len(lines) - 3)  # up to the limit (part of a chunk): header, lines, note, ""
        self.assertEqual("# Export incomplet : plus de 1000 lignes, le maximum qu'Excel ouvre. Choisissez une "
                         "période plus courte ou des moyennes.", lines[-2])

    def test_time_zone_not_the_servers(self):
        # MariaDB in UTC (a Docker container...) would date the lines hours off: refused, the reason in the log
        FakeCursor.zone_shift = -3600
        with self.assertLogs("export.csv", "ERROR") as logs:
            page = self.error_page("sensor=temp_ext&from=" + self.days_ago(1) + "&to=" + self.days_ago(0))
        self.assertIn("Erreur du serveur", page)
        self.assertIn("MariaDB's time zone is not the web server's", logs.output[0])

    def test_slot_free_while_sending(self):
        # The long-read slot is held while reading a chunk only: a visitor reading slowly never keeps it
        folder = os.path.join(self.home, ".cache", "measures-json-slots")

        class SlotsChecked(io.BytesIO):
            held = []

            def write(self, data):
                for slot in range(2):
                    with open(os.path.join(folder, "%d.lock" % slot), "w") as lock_file:
                        try:
                            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            SlotsChecked.held.append(slot)
                return super().write(data)

        for file_format in ("csv-semicolon", "xlsx"):
            output = SlotsChecked()
            self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(20) + "&to=" + self.days_ago(0) +
                            "&format=" + file_format, output=output)
            self.assertGreater(len(output.getvalue()), 100000)  # 3 chunks
            self.assertEqual([], SlotsChecked.held, file_format)

    def test_long_exports_limited(self):
        folder = os.path.join(self.home, ".cache", "measures-json-slots")
        os.makedirs(folder)
        held = [open(os.path.join(folder, "%d.lock" % slot), "w") for slot in range(2)]
        try:
            for lock_file in held:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Both slots taken (graphs of years, another export): refused at once, even a short one
            page = self.error_page("sensor=temp_ext&from=" + self.days_ago(1) + "&to=" + self.days_ago(0) +
                                   "&step=86400")
            self.assertIn("réessayez dans un moment", page)
            held.pop().close()  # one free: served
            head, _ = self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(60) + "&to=" +
                                      self.days_ago(0) + "&step=86400")
            self.assertIn("text/csv", head)
        finally:
            for lock_file in held:
                lock_file.close()

    def test_error_after_the_first_lines(self):
        FakeCursor.failing_after = 1
        with self.assertLogs("export.csv", "ERROR") as logs:
            head, body = self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(20) + "&to=" +
                                         self.days_ago(0))
        self.assertIn("text/csv", head)  # sent before the failure
        lines = body.decode("utf-8-sig").split("\r\n")
        self.assertGreater(len(lines), 1000)  # the first week
        self.assertEqual("# Export incomplet : le serveur n'a pas pu lire la suite de la période. Réessayez, ou "
                         "choisissez une période plus courte. (Erreur du serveur (détails dans son journal))",
                         lines[-2])
        self.assertNotIn("db.example", body.decode("utf-8"))  # the error's details in the log only
        self.assertIn("db.example", "\n".join(logs.output))

    def test_error_before_the_first_line(self):
        # All built before the first byte is sent: an error until then gets a page, not a file holding one
        with mock.patch.object(csv_export, "header", side_effect=KeyError("export.column_min")), \
                self.assertLogs("export.csv", "ERROR"):
            head, body = self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(1) + "&to=" +
                                         self.days_ago(0))
        self.assertIn("Content-Type: text/html; charset=utf-8", head)
        self.assertNotIn("text/csv", head)
        self.assertNotIn(b"Content-Type", body)
        self.assertIn("Erreur du serveur", body.decode("utf-8"))

    def test_download_stalled(self):
        # The visitor's browser stops reading (download paused): given up (here after 2 s: a write that sent a part
        # of the lines returns it after STALL_SECONDS, the next one fails after it), which frees the long-read slot.
        # In the server, the script writes to the visitor's socket without a buffer (PYTHONUNBUFFERED)
        query = "sensor=temp_ext&from=" + self.days_ago(6) + "&to=" + self.days_ago(0)
        whole = io.BytesIO()
        self.run_script("export.csv", query, output=whole)
        visitor, server = socket.socketpair()
        self.addCleanup(visitor.close)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)  # full after a few hundred lines
        visitor.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        output = os.fdopen(server.detach(), "wb", buffering=0)
        faulthandler.dump_traceback_later(60, exit=True)  # a write blocked for ever: the tests stop, with the stacks
        started = time.monotonic()
        try:
            with self.assertLogs("export.csv", "INFO") as logs:
                self.run_script("export.csv", query, output=output, STALL_SECONDS=1)
        finally:
            faulthandler.cancel_dump_traceback_later()
            output.close()
        self.assertLess(time.monotonic() - started, 30)
        self.assertIn("left by the client", "\n".join(logs.output))
        self.assertIn("BlockingIOError", "\n".join(logs.output))
        received = b"".join(iter(lambda: visitor.recv(65536), b""))
        self.assertIn(b"\r\n\xef\xbb\xbfDate;", received)
        self.assertTrue(whole.getvalue().startswith(received))  # the start of the file: no line lost by the parts
        self.assertLess(len(received), len(whole.getvalue()))
        self.assertNotIn(b"\r\n# ", received)
        # Both slots free again
        for slot in range(2):
            with open(os.path.join(self.home, ".cache", "measures-json-slots", "%d.lock" % slot), "w") as lock_file:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_excel_file(self):
        day = self.days_ago(1)
        with self.assertLogs("export.csv", "INFO") as logs:
            head, body = self.run_script("export.csv", "sensor=temp_ext,dv_wdir,dv_rain&from=" + day + "&to=" + day +
                                         "&step=3600&minmax=1&format=xlsx")
        self.assertIn("Content-Type: " + xlsx.CONTENT_TYPE, head)
        self.assertIn('Content-Disposition: attachment; filename="meteo_' + day + "_" + day + '.xlsx"', head)
        self.assertIn("(xlsx)", logs.output[-1])
        rows = sheet_rows(body)
        self.assertEqual(["Date", "Température (°C) moyenne", "Température (°C) min", "Température (°C) max",
                          "Direction du vent (°)", "Pluie depuis minuit (mm) cumul"], [text for _, text in rows[0]])
        # Numbers with decimal points whatever the language, local times as Excel's numbers of days
        self.assertEqual([("1", xlsx.serial(day + " 00:00")), (None, "3.45"), (None, "3.0"), (None, "3.9"),
                          (None, "0.0"), (None, "0.0")], rows[1])
        self.assertEqual(25, len(rows), rows[-1])  # 24 hours (23 or 25 when the clocks change)
        # Days: shown as days, without time
        _, body = self.run_script("export.csv", "sensor=dv_rain&from=" + day + "&to=" + day + "&step=86400&format=xlsx")
        self.assertEqual([[("3", "Date"), ("3", "Pluie depuis minuit (mm) cumul")], [("2", xlsx.serial(day)),
                                                                                     (None, "4.8")]],
                         sheet_rows(body))

    def test_csv_formats(self):
        # Chosen on the page, whatever its language: the separators of the computer's regional settings
        day = self.days_ago(1)
        _, body = self.run_script("export.csv", "sensor=temp_ext&from=" + day + "&to=" + day +
                                  "&step=3600&format=csv-comma")
        self.assertEqual(["Date,Température (°C)", day + " 00:00,3.45"], body.decode("utf-8-sig").split("\r\n")[:2])
        os.environ["HTTP_COOKIE"] = "lang=en"
        _, body = self.run_script("export.csv", "sensor=temp_ext&from=" + day + "&to=" + day +
                                  "&step=3600&format=csv-semicolon")
        self.assertEqual(["Date;Température (°C)", day + " 00:00;3,45"], body.decode("utf-8-sig").split("\r\n")[:2])

    def test_excel_file_cut_or_left(self):
        # Cut at the lines Excel opens: the last row tells why; the file stays whole
        with mock.patch.object(csv_export, "MAX_ROWS", 1000), mock.patch.object(csv_export, "estimated_rows",
                                                                               return_value=0):
            _, body = self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(1) + "&to=" +
                                      self.days_ago(0) + "&format=xlsx")
        rows = sheet_rows(body)
        self.assertEqual(1002, len(rows))  # header, 1000 lines, note
        self.assertEqual([(None, "Export incomplet : plus de 1000 lignes, le maximum qu'Excel ouvre. Choisissez "
                                 "une période plus courte ou des moyennes.")], rows[-1])
        # The visitor leaves after the first part: the reading stops, the rest written for nobody without error
        output = CancelledDownload()
        with self.assertLogs("export.csv", "INFO") as logs:
            self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(30) + "&to=" + self.days_ago(0) +
                            "&format=xlsx", output=output)
        self.assertIn("left by the client", logs.output[-1])
        self.assertTrue(output.getvalue().startswith(b"Content-Type: " + xlsx.CONTENT_TYPE.encode()))
        self.assertLess(len([sql for sql, _ in self.queries if sql.startswith("SELECT GROUP_CONCAT")]), 4)

    def test_download_cancelled(self):
        # The headers and the header line written, then the visitor leaves: the reading stops after its first chunk
        output = CancelledDownload()
        self.run_script("export.csv", "sensor=temp_ext&from=" + self.days_ago(30) + "&to=" + self.days_ago(0),
                        output=output)
        self.assertIn(b"\r\n\xef\xbb\xbfDate;", output.getvalue())
        self.assertEqual(1, len([sql for sql, _ in self.queries if sql.startswith("SELECT GROUP_CONCAT")]))

    def test_export_page(self):
        head, body = self.run_script("export.html", "")
        page = body.decode("utf-8")
        self.assertIn("Content-Type: text/html; charset=utf-8", head)
        self.assertIn('<html lang="fr">', page)
        self.assertIn("<h1>Exporter les données</h1>", page)
        self.assertIn('<form id="export" action="export.csv" method="get">', page)
        # The sensors with measures, in the home page's groups (named in the page's language), all chosen
        self.assertEqual(["temp_ext", "dv_temp", "dv_wdir", "dv_rain", "cpu", "old"],
                         re.findall(r'name="sensor" value="([^"]+)"', page))
        self.assertEqual(6, page.count('name="sensor" value="'))
        self.assertEqual(6, len(re.findall(r'name="sensor" value="[^"]+" checked', page)))
        self.assertEqual(["Extérieur", "Vent", "Pluie", "Technique", "Capteurs"],
                         re.findall(r"<h2>([^<]+)</h2>", page))
        # One column even with the min and max (the size of the file): directions, running totals
        self.assertIn('data-interval="900" data-first="' + self.days_ago(2) + '" data-last="' + self.days_ago(0) +
                      '" data-single="1"> Direction du vent (°) <span class="since">depuis le ', page)
        self.assertIn('data-single="1"> Pluie depuis minuit (mm) <span', page)
        self.assertEqual(2, page.count('data-single="1"'))
        # Its reads stop after the export's longest query (anyone may load the page)
        self.assertEqual([(csv_export.MAX_STATEMENT_SECONDS,)],
                         [params for sql, params in self.queries if sql.startswith("SET SESSION")])
        self.assertIn("&lt;b&gt;Ancien&lt;/b&gt; (cm) <span class=\"since\">du 13/09/2020 au 15/04/2022</span>", page)
        # From 30 days ago to today, between the first measure of all and today
        self.assertIn('name="from" value="' + self.days_ago(29) + '" min="' + csv_export.local_date(1600000000) +
                      '" max="' + self.days_ago(0) + '"', page)
        self.assertIn('<option value="60" selected>Chaque mesure (à la minute)</option>', page)
        # An Excel file by default (the same whatever the computer's regional settings), or a CSV file
        self.assertIn('<select name="format" aria-label="Fichier"><option value="xlsx" selected>Excel (.xlsx)</option>'
                      '<option value="csv-semicolon">CSV, colonnes séparées par « ; », virgule décimale</option>'
                      '<option value="csv-comma">CSV, colonnes séparées par « , », point décimal</option></select>',
                      page)
        self.assertIn("Un fichier CSV ne s&#x27;ouvre bien qu&#x27;avec les séparateurs des réglages régionaux", page)
        data = json.loads(re.search(r"window\.susanooExport = (.*);\n</script>", page).group(1))
        self.assertEqual(("fr", csv_export.MAX_ROWS, self.days_ago(0)), (data["language"], data["maxRows"],
                                                                         data["today"]))
        self.assertEqual("{size} Mo", data["texts"]["size_mb"])
        self.assertIn("function update()", page)  # html/export.js
        self.assertIn(".download", page)  # html/export.css
        self.assertEqual(2, page.count("</script>"))

    def test_export_page_from_the_graph_page(self):
        # The graph page's link: its sensor and the days of its period
        os.environ["HTTP_COOKIE"] = "lang=en"
        _, body = self.run_script("export.html", "sensor=dv_wdir&from=2026-11-01&to=2026-11-30&step=3600&minmax=1"
                                                 "&format=csv-comma")
        page = body.decode("utf-8")
        self.assertIn("<h1>Export the data</h1>", page)
        self.assertEqual(["dv_wdir"], re.findall(r'name="sensor" value="([^"]+)" checked', page))
        self.assertIn('name="from" value="2026-11-01"', page)
        self.assertIn('name="to" value="2026-11-30"', page)
        self.assertIn('<option value="3600" selected>', page)
        self.assertIn('name="minmax" value="1" checked', page)
        self.assertIn('<option value="csv-comma" selected>', page)
        self.assertIn("A CSV file opens well only with the separators of the computer&#x27;s regional settings.",
                      page)
        # Days the date inputs would refuse (the browser would not send the form): from the first measure (the
        # oldest sensor's, 2020-09-13) to the station's today (a visitor in a time zone ahead of it)
        _, body = self.run_script("export.html", "sensor=old&from=2019-06-01&to=" + self.days_ago(-1))
        page = body.decode("utf-8")
        self.assertIn('name="from" value="2020-09-13" min="2020-09-13" max="' + self.days_ago(0) + '"', page)
        self.assertIn('name="to" value="' + self.days_ago(0) + '" min="2020-09-13"', page)
        _, body = self.run_script("export.html", "sensor=old&from=2019-06-01&to=2019-06-30")  # all before it
        page = body.decode("utf-8")
        self.assertIn('name="from" value="2020-09-13"', page)
        self.assertIn('name="to" value="2020-09-13"', page)

    def test_export_page_without_database(self):
        def broken(host=None):
            raise RuntimeError(2003, "Can't connect to MySQL server on 'db.example'")

        sys.modules["db_module"].get_conn = broken
        _, body = self.run_script("export.html", "")
        page = body.decode("utf-8")
        self.assertIn("Erreur de lecture de la base de données", page)
        self.assertNotIn("db.example", page)


@unittest.skipUnless(os.environ.get("SUSANOO_TEST_MARIADB"), "needs SUSANOO_TEST_MARIADB=host:port:user:password")
class MariaDBExportTest(unittest.TestCase):
    """The queries of csv_export.py run by MariaDB, in a database created with bin/db_initialization1_tables.sql and
    the migrations (as on the NAS and the Pis), dropped afterwards. The server's time zone must be the tests'
    (Europe/Paris: its clocks change in the fixtures)."""

    @classmethod
    def setUpClass(cls):
        import pymysql
        host, port, user, password = os.environ["SUSANOO_TEST_MARIADB"].split(":", 3)
        cls.database = "susanoo_export_test_%d" % os.getpid()
        cls.conn = pymysql.connect(host=host, port=int(port), user=user, password=password, autocommit=True,
                                   client_flag=pymysql.constants.CLIENT.MULTI_STATEMENTS)
        cls.zone = timezone("Europe/Paris")
        if not cls.zone.__enter__():
            raise unittest.SkipTest("needs time.tzset()")
        curs = cls.conn.cursor()
        curs.execute("CREATE DATABASE " + cls.database)
        curs.execute("USE " + cls.database)
        for path in [os.path.join(REPOSITORY, "bin", "db_initialization1_tables.sql")] + \
                sorted(glob.glob(os.path.join(REPOSITORY, "bin", "db_migrations", "*.sql"))):
            with open(path, encoding="utf-8") as source:
                curs.execute(source.read())
            while curs.nextset():
                pass
        curs.execute("SELECT @@system_time_zone, FROM_UNIXTIME(1792890000)")
        zone, converted = curs.fetchone()
        if str(converted) != "2026-10-25 02:00:00":  # the second 02:00 of the day the clocks go back (CET)
            raise unittest.SkipTest("the server's time zone is %s, not Europe/Paris" % zone)
        curs.execute("SET SESSION group_concat_max_len = %s", (csv_export.GROUP_CONCAT_BYTES,))
        curs.executemany("INSERT INTO sensors (name, priority, sensor_label, decimals, cumulative, unit, consolidated,"
                         " sensor_type, graph_kind) VALUES (%s, %s, %s, %s, %s, %s, '900', 'test', %s)",
                         [("temp", 90, "Température", 1, False, "°C", None),
                          ("wdir", 66, "Vent", 0, False, "°", "direction"),
                          ("rain", 65, "Pluie depuis minuit", 1, True, "mm", None),
                          ("cam", 0, "Caméra", 0, False, "picture", None)])
        rows = []
        # 24 and 25 October 2026: every 10 min (the clocks go back at 03:00 on the 25th: a day of 25 hours)
        for epoch in range(midnight(2026, 10, 24), midnight(2026, 10, 26), 600):
            rows.append((epoch, round(10 + (epoch - midnight(2026, 10, 24)) / 3600.0 / 10, 1), "temp"))
            rows.append((epoch, 350.0 if epoch // 600 % 2 else 20.0, "wdir"))  # around the north
            # The rain since midnight: 0.2 mm every 10 min from 06:00 to 12:00 (local), 7.2 mm a day
            local = time.localtime(epoch)
            rows.append((epoch, round(0.2 * (max(0, min(local.tm_hour * 60 + local.tm_min, 720) - 360) // 10), 1),
                         "rain"))
        rows.append((midnight(2026, 10, 24) + 30, 30.0, "temp"))  # a second measure in the first minute
        rows.append((midnight(2026, 10, 24) + 1500, None, "temp"))  # a NULL measure: no shift of the columns
        curs.executemany("INSERT INTO raw_measures (epochtimestamp, measure, sensor) VALUES (%s, %s, %s)", rows)
        cls.curs = curs

    @classmethod
    def tearDownClass(cls):
        cls.curs.execute("DROP DATABASE " + cls.database)
        cls.conn.close()
        cls.zone.__exit__(None, None, None)

    def sensors(self):
        return {sensor["name"]: sensor for sensor in csv_export.read_sensors(self.curs)}

    def lines(self, names, step, minmax, start, end):
        sensors = [self.sensors()[name] for name in names]
        result = []
        for chunk_start, chunk_end, offset in csv_export.chunks(start, end, step):
            result += csv_export.chunk_lines(self.curs, sensors, step, minmax, chunk_start, chunk_end, offset)
        return result

    def test_time_zone(self):
        self.assertIsNone(csv_export.time_zone_mismatch(self.curs))

    def test_sensors_and_spans(self):
        sensors = self.sensors()
        self.assertEqual(["temp", "wdir", "rain"], list(sensors))  # not the camera
        self.assertEqual((True, 0), (sensors["wdir"]["direction"], sensors["wdir"]["decimals"]))
        self.assertEqual([False, False, True], [sensor["cumulative"] for sensor in sensors.values()])
        spans = csv_export.read_spans(self.curs, {"temp", "wdir"})
        self.assertEqual((midnight(2026, 10, 24), midnight(2026, 10, 26) - 600, 600), spans["wdir"])

    def test_every_measure(self):
        # Two measures in a minute: their average; a NULL one: empty columns, the next ones in place
        lines = self.lines(["temp", "wdir"], 60, True, midnight(2026, 10, 24), midnight(2026, 10, 24) + 1800)
        self.assertEqual(["2026-10-24 00:00;20.0;20", "2026-10-24 00:10;10.0;350", "2026-10-24 00:20;10.0;20",
                          "2026-10-24 00:25;;"], lines)
        self.assertEqual(["2026-10-24 00:20;10.0", "2026-10-24 00:25;"],  # one sensor: the lines as MariaDB wrote them
                         self.lines(["temp"], 60, False, midnight(2026, 10, 24) + 1200, midnight(2026, 10, 24) + 1800))

    def test_daily_buckets_across_the_change_of_time(self):
        lines = self.lines(["temp", "wdir"], DAY, True, midnight(2026, 10, 24), midnight(2026, 10, 26))
        self.assertEqual(2, len(lines))
        day, average, low, high, direction = lines[1].split(";")
        self.assertEqual(("2026-10-25", "12.4", "14.9"), (day, low, high))  # 25 hours (else 14.8 at most)
        self.assertEqual(150, sum(1 for line in self.lines(["temp"], 600, False, midnight(2026, 10, 25),
                                                           midnight(2026, 10, 26))))
        self.assertEqual("5.0", direction)  # 20° and 350°: 5°, not 185° (the average of the degrees)
        self.assertEqual(["2026-10-24;11.32;10.0;30.0"], self.lines(["temp"], DAY, True, midnight(2026, 10, 24),
                                                                    midnight(2026, 10, 25)))

    def test_running_total(self):
        # The rain since midnight: the day's rain for a day (also the 25 hours of the 25th), the total at the end of
        # each hour; one column even with the min and max
        self.assertEqual(["2026-10-24;7.2", "2026-10-25;7.2"],
                         self.lines(["rain"], DAY, True, midnight(2026, 10, 24), midnight(2026, 10, 26)))
        lines = self.lines(["rain"], 3600, True, midnight(2026, 10, 25), midnight(2026, 10, 26))
        self.assertEqual(25, len(lines))
        self.assertEqual(["2026-10-25 02:00;0.0", "2026-10-25 02:00;0.0"], lines[2:4])  # twice
        self.assertIn("2026-10-25 06:00;1.0", lines)  # at 06:50
        self.assertIn("2026-10-25 11:00;7.0", lines)
        self.assertEqual("2026-10-25 23:00;7.2", lines[-1])
        self.assertEqual(["2026-10-24;11.32;7.2"],  # with another sensor: its average, then the total
                         self.lines(["temp", "rain"], DAY, False, midnight(2026, 10, 24), midnight(2026, 10, 25)))

    def test_hourly_buckets(self):
        lines = self.lines(["temp"], 3600, True, midnight(2026, 10, 25), midnight(2026, 10, 26))
        self.assertEqual(25, len(lines))
        self.assertEqual(["2026-10-25 02:00", "2026-10-25 02:00"], [line[:16] for line in lines[2:4]])  # twice
        self.assertEqual("2026-10-25 00:00;12.43;12.4;12.5", lines[0])
