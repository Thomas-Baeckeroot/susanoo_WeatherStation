"""Tests of the graphs: chart.py (buckets, scales, SVG) and the CGI scripts graph.svg.py and measures.json.py.

The database is replaced by a fake cursor: no MariaDB nor pymysql needed (the SQL itself is MariaDB-specific).
Run from the repository root with any python3 >= 3.7:
    python3 -m unittest discover -s src/test/py -p test_chart.py -v
"""
import configparser
import contextlib
import datetime
import fcntl
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
import xml.etree.ElementTree as ElementTree

PUBLIC_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py", "public_html")
sys.path.insert(0, os.path.abspath(PUBLIC_HTML))

import chart  # noqa: E402
import i18n  # noqa: E402

SVG = "{http://www.w3.org/2000/svg}"
DAY = 86400


def parse_svg(text):
    root = ElementTree.fromstring(text)
    assert root.tag == SVG + "svg", root.tag
    return root


# Central European Time, as the stations: CET / CEST
PARIS_LIKE = ("CET", "CEST")


@contextlib.contextmanager
def timezone(name):
    """Local time of this process set to the time zone `name` (e.g. 'Europe/Paris') inside the block: yields True,
    or False where time.tzset() is missing (Synology's Python), the local time then being unchanged."""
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


def buckets_every(step, start, count, value=lambda i: float(i)):
    return [(start + i * step, value(i), value(i) - 1, value(i) + 1, 1) for i in range(count)]


class BucketStepTest(unittest.TestCase):

    def test_one_bucket_per_pixel_column_at_most(self):
        self.assertEqual(900, chart.bucket_step(0, DAY, 100))  # index thumbnail: one point per 15 min
        self.assertEqual(120, chart.bucket_step(0, DAY, 720))
        self.assertEqual(60, chart.bucket_step(0, DAY, 3000))  # never below the measuring period

    def test_long_periods_use_whole_days(self):
        # Buckets of 6 or 12 h would alternate day and night
        self.assertEqual(DAY, chart.bucket_step(0, 365 * DAY, 1200))
        self.assertEqual(2 * DAY, chart.bucket_step(0, 365 * DAY, 300))
        self.assertEqual(10800, chart.bucket_step(0, 30 * DAY, 300))


class SegmentsTest(unittest.TestCase):

    def test_line_broken_over_gaps_only(self):
        buckets = buckets_every(60, 0, 5) + buckets_every(60, 3600, 3)
        runs = chart.segments(buckets, 60)
        self.assertEqual([5, 3], [len(run) for run in runs])

    def test_short_gap_kept_continuous(self):
        # A missing minute or two (e.g. the daily reboot of a Pi) does not break the line
        buckets = [(0, 1.0, 1.0, 1.0, 1), (60, 1.0, 1.0, 1.0, 1), (300, 1.0, 1.0, 1.0, 1)]
        self.assertEqual(1, len(chart.segments(buckets, 60)))

    def test_gap_threshold_grows_with_buckets(self):
        self.assertEqual(3 * DAY, chart.gap_threshold(DAY))

    def test_sensor_measured_less_often_than_its_buckets(self):
        # A station read from the cloud: a record per 15 min, in buckets of 2 min (graph page, 24 h). A line,
        # not a dot per record; broken over a gap of more than 3 records
        records = [epoch // 120 * 120 for epoch in range(1764000000, 1764000000 + 6 * 3600, 900)]
        buckets = [(epoch, 5.0, 5.0, 5.0, 1) for epoch in records]
        self.assertIn(chart.measure_interval(buckets), (840, 960))  # gaps of 840 and 960 s
        self.assertEqual(1, len(chart.segments(buckets, 120)))
        missing = [b for b in buckets if not 1764003600 <= b[0] < 1764003600 + 3600]  # 4 records missing
        self.assertEqual(2, len(chart.segments(missing, 120)))
        self.assertEqual(0, chart.measure_interval(buckets[:1]))
        self.assertEqual(0, chart.measure_interval(buckets[:3]))  # 2 gaps: too few for a usual one

    def test_outage_not_taken_for_a_slow_sensor(self):
        # A sensor back after a 20 h outage, in the 24 h view: its 3 buckets are not a sensor measured every 20 h
        start = 1764000000
        buckets = [(start, 1.0, 1.0, 1.0, 1), (start + 120, 1.0, 1.0, 1.0, 1), (start + 72000, 1.0, 1.0, 1.0, 1)]
        self.assertEqual([2, 1], [len(run) for run in chart.segments(buckets, 120)])
        # Outages as many as the usual gaps: lower median, and at most MAX_MEASURE_INTERVAL
        buckets.append((start + 72000 + 30000, 1.0, 1.0, 1.0, 1))
        self.assertEqual(chart.MAX_MEASURE_INTERVAL, chart.measure_interval(buckets))
        self.assertEqual([2, 1, 1], [len(run) for run in chart.segments(buckets, 120)])


class NiceTicksTest(unittest.TestCase):

    def test_round_values_covering_the_range(self):
        ticks, step = chart.nice_ticks(10.2, 21.7, 5)
        self.assertIn(step, (2, 2.5, 5))
        self.assertLessEqual(ticks[0], 10.2)
        self.assertGreaterEqual(ticks[-1], 21.7)
        for tick in ticks:
            self.assertAlmostEqual(0, (tick / step) - round(tick / step))

    def test_flat_values_still_get_a_scale(self):
        ticks, _ = chart.nice_ticks(3.3, 3.3, 5)
        self.assertLess(ticks[0], 3.3)
        self.assertGreater(ticks[-1], 3.3)

    def test_labels_without_spurious_decimals(self):
        self.assertEqual("1013", chart.format_number(1013.0, 1))
        self.assertEqual("2.5", chart.format_number(2.5, 0.5))
        self.assertEqual("0", chart.format_number(-0.0001, 1))

    def test_labels_keep_the_decimals_of_the_step(self):
        # Steps 2.5 / 0.25 / 25: every label shows its value, not a rounded one (12.5 is not '12' or '13')
        ticks, step = chart.nice_ticks(10.2, 21.7, 5)
        self.assertEqual(2.5, step)
        self.assertEqual(["10.0", "12.5", "15.0", "17.5", "20.0", "22.5"],
                         [chart.format_number(tick, step) for tick in ticks])
        self.assertEqual("0.75", chart.format_number(0.75, 0.25))
        self.assertEqual("1025", chart.format_number(1025.0, 25))
        self.assertEqual("0.0", chart.format_number(-0.01, 0.5))


class GraphSettingsTest(unittest.TestCase):
    BANDS = [(None, -10.0, "#b9cbf0"), (0.0, 10.0, "#ddf2d6"), (20.0, 30.0, "#fcf4c2"), (40.0, None, "#f9cbc7")]

    def cursor(self, rows=None, error=None):
        class Cursor:
            def execute(self, sql, params):
                sql % tuple(repr(param) for param in params)  # pymysql-style formatting must work
                if error:
                    raise error

            def fetchall(self):
                return list(rows)
        return Cursor()

    def test_min_range_and_bands_from_the_lowest(self):
        rows = [(10, None, None, None, lower, upper, colour) for lower, upper, colour in self.BANDS]
        self.assertEqual((10.0, self.BANDS, None, None, None), chart.graph_settings(self.cursor(rows), "temp_ext"))

    def test_sensor_without_settings(self):
        # LEFT JOIN: one row of NULLs for a sensor without colour scale; no row for an unknown sensor
        none = (None, [], None, None, None)
        self.assertEqual((20.0, [], None, None, None),
                         chart.graph_settings(self.cursor([(20,) + (None,) * 6]), "pressure"))
        self.assertEqual(none, chart.graph_settings(self.cursor([(None,) * 7]), "lum_ext"))
        self.assertEqual(none, chart.graph_settings(self.cursor([]), "nope"))
        self.assertEqual(none, chart.graph_settings(self.cursor([(0,) + (None,) * 6]), "x"))
        self.assertEqual(none, chart.graph_settings(self.cursor([(-5,) + (None,) * 6]), "x"))

    def test_kind(self):
        settings = chart.graph_settings(self.cursor([(None, "direction") + (None,) * 5]), "wind_dir")
        self.assertEqual(chart.DIRECTION, settings.kind)
        # An unknown kind (e.g. a typo, or one of a newer version): a line
        self.assertIsNone(chart.graph_settings(self.cursor([(None, "rose") + (None,) * 5]), "x").kind)

    def test_floor_and_ceiling(self):
        settings = chart.graph_settings(self.cursor([(None, None, 0, 100, None, None, None)]), "dv_batt")
        self.assertEqual((0.0, 100.0), (settings.floor, settings.ceiling))
        settings = chart.graph_settings(self.cursor([(5, None, 0, None, None, None, None)]), "dv_rain")
        self.assertEqual((5.0, 0.0, None), (settings.min_range, settings.floor, settings.ceiling))
        # A floor not below its ceiling (a typo): both ignored
        settings = chart.graph_settings(self.cursor([(None, None, 100, 0, None, None, None)]), "x")
        self.assertEqual((None, None), (settings.floor, settings.ceiling))

    def test_invalid_bands_ignored(self):
        # The colour is written into the SVG and the page: only CSS colour syntax
        rows = [(None,) * 4 + band for band in [
            (None, 0, 'red" onload="alert(1)'), (0, 10, "url(javascript:x)"), (30, 20, "red"),
            (10, 20, "rgba(255, 0, 0, 0.2)"), (20, None, "LightYellow"), (None, None, "#abc")]]
        self.assertEqual((None, [(10.0, 20.0, "rgba(255, 0, 0, 0.2)"), (20.0, None, "LightYellow"),
                                 (None, None, "#abc")], None, None, None),
                         chart.graph_settings(self.cursor(rows), "x"))

    def test_database_without_the_migration(self):
        class OperationalError(Exception):
            pass
        for code in (1054, 1146):  # unknown column, unknown table
            error = OperationalError(code, "Unknown column 's.graph_min_range' in 'field list'")
            self.assertEqual(chart.NO_SETTINGS, chart.graph_settings(self.cursor(error=error), "temp_ext"))
        with self.assertRaises(OperationalError):  # any other error is not hidden
            chart.graph_settings(self.cursor(error=OperationalError(2013, "Lost connection")), "temp_ext")

    def missing_column_cursor(self, column, executed):
        class Cursor:
            def execute(self, sql, params):
                sql % tuple(repr(param) for param in params)
                executed.append(sql)
                if column in sql:
                    raise RuntimeError(1054, "Unknown column 's.%s' in 'field list'" % column)

            def fetchall(self):
                # The columns not read are NULL
                return [(10, None if "graph_kind" not in executed[-1] else "direction", None, None, 0, 10, "#ddf2d6")]
        return Cursor()

    def test_database_without_migration_005(self):
        # Migration 004 applied, not 005: its settings kept, drawn as a line
        executed = []
        self.assertEqual((10.0, [(0.0, 10.0, "#ddf2d6")], None, None, None),
                         chart.graph_settings(self.missing_column_cursor("graph_kind", executed), "temp_ext"))
        self.assertEqual(3, len(executed))

    def test_database_without_migration_006(self):
        # Migrations 004 and 005 applied, not 006: their settings kept, scale fitted to the values
        executed = []
        self.assertEqual((10.0, [(0.0, 10.0, "#ddf2d6")], chart.DIRECTION, None, None),
                         chart.graph_settings(self.missing_column_cursor("graph_floor", executed), "wind_dir"))
        self.assertEqual(2, len(executed))


class MinRangeTest(unittest.TestCase):

    def test_scale_widened_around_the_values(self):
        buckets = [(0, 1013.0, 1012.0, 1014.5, 1)]
        self.assertEqual((1003.25, 1023.25), chart.value_range(buckets, 20))
        self.assertEqual((1012.0, 1014.5), chart.value_range(buckets))
        self.assertEqual((1012.0, 1014.5), chart.value_range(buckets, 2))  # values already higher than that
        self.assertEqual((5.0, 15.0), chart.value_range([(0, 10.0, 10.0, 10.0, 1)], 10))  # flat

    def test_floor_and_ceiling(self):
        no_rain = [(0, 0.0, 0.0, 0.0, 1)]
        self.assertEqual((-0.5, 0.5), chart.value_range(no_rain))  # a flat line in the middle
        self.assertEqual((0.0, 1.0), chart.value_range(no_rain, floor=0))  # at the bottom
        drizzle = [(0, 0.2, 0.0, 0.4, 1)]
        self.assertEqual((0.0, 0.4), chart.value_range(drizzle, floor=0))
        self.assertEqual((0.0, 5.0), chart.value_range(drizzle, 5, floor=0))  # widened upwards
        humid = [(0, 92.0, 90.0, 95.0, 1)]
        self.assertEqual((80.0, 100.0), chart.value_range(humid, 20, ceiling=100))  # widened downwards
        self.assertEqual((90.0, 100.0), chart.value_range(humid, ceiling=100))
        # Both: a fixed scale, whatever min_range; a value beyond is still drawn
        battery = [(0, 50.0, 40.0, 60.0, 1)]
        self.assertEqual((0.0, 100.0), chart.value_range(battery, 500, floor=0, ceiling=100))
        self.assertEqual((0.0, 100.0), chart.value_range([(0, 100.0, 100.0, 100.0, 1)], floor=0, ceiling=100))
        self.assertEqual((-1.0, 105.0), chart.value_range([(0, 50.0, -1.0, 105.0, 1)], floor=0, ceiling=100))

    def test_no_rain_drawn_at_the_bottom(self):
        start = 1764000000
        buckets = [(start + i * 900, 0.0, 0.0, 0.0, 1) for i in range(96)]
        root = parse_svg(chart.chart_svg(buckets, start, start + DAY, 900, 980, 392, unit="mm", floor=0))
        values = [float(t.text) for t in root.iter(SVG + "text") if t.get("text-anchor") == "end"]
        self.assertEqual((0.0, 1.0), (min(values), max(values)))
        bottom = max(float(line.get("y1")) for line in root.iter(SVG + "line"))
        points = root.find(SVG + "polyline").get("points").split()
        self.assertEqual({bottom}, {float(point.split(",")[1]) for point in points})
        # Thumbnail: the line along the bottom edge (its padding apart)
        root = parse_svg(chart.sparkline_svg(buckets, start, start + DAY, 900, 100, 40, floor=0))
        points = root.find(SVG + "polyline").get("points").split()
        self.assertEqual({38.0}, {float(point.split(",")[1]) for point in points})


class FetchBucketsTest(unittest.TestCase):

    def test_query_parameters_and_bucket_times(self):
        executed = []

        class Cursor:
            def execute(self, sql, params):
                executed.append((sql, params))

            def fetchall(self):
                return [(1000, 10.5, 10.0, 11.0, 3), (1001, None, None, None, 0)]

        result = chart.fetch_buckets(Cursor(), "temp_ext", 900000, 986400, 900)
        sql, params = executed[0]
        self.assertEqual((0, 900, "temp_ext", 900000, 986400), params)  # parameterised: no SQL injection
        self.assertNotIn("temp_ext", sql)
        self.assertEqual([(900000, 10.5, 10.0, 11.0, 3)], result)  # empty buckets dropped

    def test_long_periods_in_sampled_chunks_of_whole_buckets(self):
        executed = []

        class Cursor:
            def execute(self, sql, params):
                sql % tuple(repr(param) for param in params)  # pymysql-style formatting must work
                executed.append((sql, params))

            def fetchall(self):
                return []

        start, end = 1700000000, 1700000000 + 365 * DAY
        chart.fetch_buckets(Cursor(), "temp_ext", start, end, DAY)
        bounds = [params[-2:] for _, params in executed]
        self.assertEqual(start, bounds[0][0])
        self.assertEqual(end, bounds[-1][1])
        for (_, previous_end), (next_start, _) in zip(bounds, bounds[1:]):
            self.assertEqual(previous_end, next_start)  # contiguous
            # On bucket boundaries (13 chunks), or, for local days, where the clocks change (any time zone here)
            if next_start % DAY:
                self.assertNotEqual(time.localtime(next_start - 1).tm_gmtoff, time.localtime(next_start).tm_gmtoff)
        self.assertEqual(13, len([b for b in bounds[1:] if b[0] % DAY == 0]) + 1)
        self.assertIn("% 600 < 60", executed[0][0] % tuple(repr(p) for p in executed[0][1]))
        self.assertEqual((time.localtime(start).tm_gmtoff, DAY), executed[0][1][:2])  # local days: + UTC offset
        executed.clear()
        chart.fetch_buckets(Cursor(), "temp_ext", start, start + DAY, 120)
        self.assertEqual(1, len(executed))
        self.assertNotIn("600", executed[0][0])  # short periods: every measure
        self.assertEqual((0, 120), executed[0][1][:2])

    def test_local_days_in_paris(self):
        # A cursor computing the SQL grouping, over a measure every 10 min for a year: the buckets of whole days
        # are the local days, those of 23 and 25 hours included, whatever the chunks and the clock changes
        first = 1735000000 // 600 * 600  # on the sampled minutes (sampling(): one measure per 10 min)
        measures = [(epoch, float(epoch // 600 % 97)) for epoch in range(first, first + 366 * DAY, 600)]

        class Cursor:
            def execute(self, sql, params):
                sql % tuple(repr(param) for param in params)
                offset, step, _, low, high = params
                groups = {}
                for epoch, value in measures:
                    if low <= epoch < high and epoch % 600 < 60:
                        groups.setdefault((epoch + offset) // step, []).append(value)
                self.rows = [(key, sum(v) / len(v), min(v), max(v), len(v)) for key, v in sorted(groups.items())]

            def fetchall(self):
                return self.rows

        with timezone("Europe/Paris") as switched:
            if not switched and time.tzname != PARIS_LIKE:
                self.skipTest("needs time.tzset() or a CET / CEST local time")
            start, end = first + 3 * 3600, first + 365 * DAY
            for days in (1, 2, 3):
                expected = {}
                for epoch, value in measures:
                    if start <= epoch < end:
                        local = time.localtime(epoch)
                        key = (datetime.date(*local[:3]) - datetime.date(1970, 1, 1)).days // days
                        expected.setdefault(key, []).append(value)
                buckets = chart.fetch_buckets(Cursor(), "temp_ext", start, end, days * DAY)
                self.assertEqual(len(expected), len(buckets), days)
                for (key, values), bucket in zip(sorted(expected.items()), buckets):
                    self.assertEqual(chart.local_midnight(key * days), bucket[0])
                    self.assertEqual(time.localtime(bucket[0])[3:6], (0, 0, 0))  # a local midnight
                    self.assertEqual((min(values), max(values), len(values)), bucket[2:])
                    self.assertAlmostEqual(sum(values) / len(values), bucket[1])
                hours = sorted({round((b2[0] - b1[0]) / 3600.0) for b1, b2 in zip(buckets, buckets[1:])})
                self.assertEqual([24 * days - 1, 24 * days, 24 * days + 1], hours)  # clock changes

    def test_utc_offset_ranges(self):
        with timezone("Europe/Paris") as switched:
            if not switched and time.tzname != PARIS_LIKE:
                self.skipTest("needs time.tzset() or a CET / CEST local time")
            spring = int(time.mktime((2026, 3, 29, 3, 0, 0, 0, 0, 1)))  # 02:00 CET -> 03:00 CEST
            autumn = int(time.mktime((2026, 10, 25, 2, 0, 0, 0, 0, 0)))  # 03:00 CEST -> 02:00 CET
            start, end = spring - 40 * DAY, autumn + 40 * DAY
            self.assertEqual([(start, spring, 3600), (spring, autumn, 7200), (autumn, end, 3600)],
                             chart.utc_offset_ranges(start, end))
            self.assertEqual([(spring, spring + DAY, 7200)], chart.utc_offset_ranges(spring, spring + DAY))
        with timezone("UTC") as switched:
            if switched:
                self.assertEqual([(start, end, 0)], chart.utc_offset_ranges(start, end))

    def test_deadline_stops_a_long_period(self):
        # max_statement_time limits each chunk only: 20 years would be 244 queries of up to 30 s each
        executed = []

        class Cursor:
            def execute(self, sql, params):
                executed.append(params)

            def fetchall(self):
                return []

        start = 1100000000
        with self.assertRaises(chart.QueryTimeout):
            chart.fetch_buckets(Cursor(), "temp_ext", start, start + 20 * 365 * DAY, DAY, deadline=time.monotonic() - 1)
        self.assertEqual([], executed)
        chart.fetch_buckets(Cursor(), "temp_ext", start, start + 365 * DAY, DAY, deadline=time.monotonic() + 60)
        self.assertIn(len(executed), (13, 14, 15))  # 13 chunks, split where the clocks change


class DirectionTest(unittest.TestCase):

    def cursor(self, measures):
        """Computes the SQL grouping of directions over [(epoch, degrees)], as MariaDB would."""
        import math

        class Cursor:
            def execute(self, sql, params):
                sql % tuple(repr(param) for param in params)
                assert "AVG(COS(RADIANS(measure))), AVG(SIN(RADIANS(measure)))" in sql, sql
                assert "MIN(" not in sql and "MAX(" not in sql
                offset, step, _, low, high = params
                groups = {}
                for epoch, value in measures:
                    if low <= epoch < high:
                        groups.setdefault((epoch + offset) // step, []).append(math.radians(value))
                self.rows = [(key, sum(map(math.cos, v)) / len(v), sum(map(math.sin, v)) / len(v), None, len(v))
                             for key, v in sorted(groups.items())]

            def fetchall(self):
                return self.rows
        return Cursor()

    def test_mean_of_unit_vectors(self):
        start = 1764000000 // 3600 * 3600
        measures = [(start + 60, 350.0), (start + 120, 10.0),  # around the north: 0°, not 180°
                    (start + 3600, 80.0), (start + 3660, 100.0), (start + 3720, 90.0),
                    (start + 7200, 90.0), (start + 7260, 270.0)]  # opposite: no direction
        buckets = chart.fetch_buckets(self.cursor(measures), "wind_dir", start, start + 3 * 3600, 3600,
                                      kind=chart.DIRECTION)
        self.assertEqual([start, start + 3600, start + 7200], [b[0] for b in buckets])
        first, second, third = buckets
        self.assertAlmostEqual(0.0, first[1] if first[1] < 180 else first[1] - 360, places=6)
        self.assertEqual((first[1], first[1]), first[2:4])  # min = max = the direction
        self.assertEqual(2, first[4])
        self.assertAlmostEqual(math_cos(10), first[5])
        self.assertAlmostEqual(90.0, second[1])
        self.assertAlmostEqual(3, second[4])
        self.assertLess(third[5], 1e-9)
        for bucket in buckets:
            self.assertTrue(0 <= bucket[1] < 360, bucket)

    def test_local_day_merged_from_two_queries_as_vectors(self):
        # Parts of a local day read by two queries (chunks): their vectors are merged, not their degrees
        merged = chart.direction_bucket(chart.merge_vectors((0, math_cos(350), math_sin(350), None, 3),
                                                            (0, math_cos(20), math_sin(20), None, 1)))
        self.assertAlmostEqual(357.5, merged[1], places=0)
        self.assertEqual(4, merged[4])

    def test_compass_points(self):
        english, french = i18n.Texts(), i18n.Texts("fr")
        self.assertEqual(["N", "N", "NNE", "E", "S", "W", "NNW", "N", "N"],
                         [english.compass_point(d) for d in (0, 11.2, 11.3, 90, 180, 270, 337, 349, 360)])
        self.assertEqual("NW", english.compass_point(-45))
        self.assertEqual("NNW (337°)", english.direction(337.0))
        self.assertEqual("N (0°)", english.direction(359.6))
        self.assertEqual("NNO (337°)", french.direction(337.0))  # O: ouest, west
        self.assertEqual("北北西 (337°)", i18n.Texts("ja").direction(337.0))

    def test_svg_dots_on_a_compass_scale(self):
        start = 1764000000
        buckets = [(start + i * 900, (i * 40.0) % 360, (i * 40.0) % 360, (i * 40.0) % 360, 1, 1.0 if i % 2 else 0.2)
                   for i in range(96)]
        for svg in (chart.sparkline_svg(buckets, start, start + DAY, 900, 100, 40, kind=chart.DIRECTION),
                    chart.chart_svg(buckets, start, start + DAY, 900, 980, 392, unit="°", kind=chart.DIRECTION,
                                    min_range=10, bands=[(None, None, "#abc")])):
            root = parse_svg(svg)
            self.assertIsNone(root.find(SVG + "polyline"))  # no line across the scale at each turn past north
            self.assertIsNone(root.find(SVG + "polygon"))
            circles = list(root.iter(SVG + "circle"))
            self.assertEqual(96, len(circles))
            opacities = {c.get("fill-opacity") for c in circles[:-1]}
            self.assertEqual({"0.40", "1.00"}, opacities)  # paler where the directions spread out
            height = float(root.get("height"))
            self.assertTrue(all(0 <= float(c.get("cy")) <= height for c in circles))
            self.assertFalse([r for r in root.iter(SVG + "rect") if r.get("fill") == "#abc"])  # no bands
        labels = [t.text for t in root.iter(SVG + "text")]
        self.assertEqual(["N", "NE", "E", "SE", "S", "SW", "W", "NW", "N"], [l for l in labels if not l[0].isdigit()])
        self.assertNotIn("°", labels)
        small = parse_svg(chart.chart_svg(buckets, start, start + DAY, 900, 300, 120, kind=chart.DIRECTION,
                                          texts=i18n.Texts("fr")))
        self.assertEqual(["N", "E", "S", "O", "N"], [t.text for t in small.iter(SVG + "text") if not t.text[0].isdigit()])


def math_cos(degrees):
    import math
    return math.cos(math.radians(degrees))


def math_sin(degrees):
    import math
    return math.sin(math.radians(degrees))


class SvgTest(unittest.TestCase):

    def test_sparkline_is_small_valid_svg(self):
        start = 1764000000
        buckets = buckets_every(900, start, 96, lambda i: (i % 24) - 5.0)
        svg = chart.sparkline_svg(buckets, start, start + DAY, 900, 100, 40, title="Température <ext>")
        root = parse_svg(svg)
        self.assertEqual("100", root.get("width"))
        self.assertIsNotNone(root.find(SVG + "polyline"))
        self.assertIsNone(root.find(SVG + "text"))  # no text on thumbnails
        self.assertLess(len(svg), 5000)

    def test_chart_has_scales_and_survives_flat_values(self):
        start = 1764000000
        buckets = buckets_every(120, start, 720, lambda i: 3.3)
        root = parse_svg(chart.chart_svg(buckets, start, start + DAY, 120, 980, 392, unit="V"))
        labels = [text.text for text in root.iter(SVG + "text")]
        self.assertIn("V", labels)
        self.assertTrue(any(label.endswith(":00") for label in labels), labels)  # hours on the time scale
        root = parse_svg(chart.chart_svg(buckets, start, start + DAY, 120, 980, 392, unit="V", texts=i18n.Texts("fr")))
        self.assertTrue(any(text.text.endswith("h") for text in root.iter(SVG + "text")))  # in French: 14h

    def test_no_data(self):
        for function in (chart.sparkline_svg, chart.chart_svg):
            root = parse_svg(function([], 0, DAY, 900, 500, 200))
            self.assertEqual(1, len(list(root.iter(SVG + "text"))))
        self.assertEqual("—", parse_svg(chart.sparkline_svg([], 0, DAY, 900, 500, 200)).find(SVG + "text").text)
        large = parse_svg(chart.chart_svg([], 0, DAY, 900, 500, 200, texts=i18n.Texts("es")))
        self.assertEqual("Sin medidas en este periodo", large.find(SVG + "text").text)

    def test_time_ticks_inside_the_period(self):
        start = 1764000000
        ticks = chart.time_ticks(start, start + DAY, 10)
        self.assertTrue(4 <= len(ticks) <= 10, ticks)
        self.assertTrue(all(start < epoch < start + DAY for epoch, _ in ticks))
        week = chart.time_ticks(start, start + 7 * DAY, 8, i18n.Texts("fr"))
        self.assertTrue(all("/" in label for _, label in week), week)  # dates only
        with timezone("UTC") as changed:
            if changed:
                self.assertEqual("25 Nov", chart.time_ticks(start, start + 7 * DAY, 8)[0][1])  # English by default

    def rects(self, root):
        """(y, height, colour) of the colour bands (the white background of the plot left out)."""
        return [(float(r.get("y")), float(r.get("height")), r.get("fill"))
                for r in root.iter(SVG + "rect") if r.get("fill") != "#fff"]

    def test_bands_behind_the_curve_within_the_scale(self):
        start = 1764000000
        bands = [(None, -10.0, "#b9cbf0"), (-10.0, 0.0, "#dcedfb"), (0.0, 10.0, "#ddf2d6"), (20.0, None, "#fcf4c2")]
        buckets = buckets_every(900, start, 96, lambda i: (i % 8) - 2.0)  # -3 to 6 °C
        for svg in (chart.sparkline_svg(buckets, start, start + DAY, 900, 100, 40, bands=bands),
                    chart.chart_svg(buckets, start, start + DAY, 900, 980, 392, bands=bands)):
            root = parse_svg(svg)
            rects = self.rects(root)
            # Only the bands crossing the scale: below 0 and 0-10 (10-20 has none, 20+ and -10- are off scale)
            self.assertEqual(["#dcedfb", "#ddf2d6"], [colour for _, _, colour in rects])
            height = float(root.get("height"))
            for y, h, _ in rects:
                self.assertTrue(0 <= y and h > 0 and y + h <= height, (y, h, height))
            # Drawn first: the grid and the curve are over them
            tags = [child.tag for child in root]
            first_curve = min(tags.index(tag) for tag in (SVG + "polygon", SVG + "polyline") if tag in tags)
            self.assertTrue(all(i < first_curve for i, child in enumerate(root) if child.get("fill") == "#ddf2d6"))
        # Thumbnail: the bands fill the image up to its edges (beyond the padding), with the line alone over them
        root = parse_svg(chart.sparkline_svg(buckets, start, start + DAY, 900, 100, 40, bands=bands))
        rects = self.rects(root)
        self.assertAlmostEqual(0, rects[-1][0])
        self.assertAlmostEqual(40, rects[0][0] + rects[0][1])
        self.assertIsNone(root.find(SVG + "polygon"))
        self.assertIsNotNone(parse_svg(chart.sparkline_svg(buckets, start, start + DAY, 900, 100, 40)).find(SVG + "polygon"))

    def test_min_range_keeps_a_calm_day_flat(self):
        start = 1764000000
        buckets = buckets_every(900, start, 96, lambda i: 1013.0 + (i % 4) * 0.5)  # 2.5 hPa
        root = parse_svg(chart.chart_svg(buckets, start, start + DAY, 900, 980, 392, unit="hPa", min_range=20))
        values = [float(t.text) for t in root.iter(SVG + "text") if t.text.replace(".", "").isdigit()]
        self.assertGreaterEqual(max(values) - min(values), 20)


class FakeCursor:
    """Answers the few queries of graph.svg.py and measures.json.py."""
    SENSORS = [(b"temp_ext", "Température", "°C", 1, 0), (b"pressure", "Pression", "hPa", 1, 0),
               (b"wind_dir", "Direction du vent", "°", 0, 0)]
    # graph_settings(): rows of the LEFT JOIN sensors / graph_colour_bands
    SETTINGS = {"temp_ext": [(10, None, None, None, None, 0, "#dcedfb"), (10, None, None, None, 0, 10, "#ddf2d6"),
                             (10, None, None, None, 20, None, "#fcf4c2")],
                "pressure": [(20,) + (None,) * 6],
                "wind_dir": [(None, "direction") + (None,) * 5]}

    failing_sensor = None  # its measures cannot be read (e.g. a query cut by max_statement_time)

    def __init__(self, log):
        self.log = log
        self.rows = []

    def execute(self, sql, params=()):
        sql % tuple(repr(param) for param in params)  # as pymysql does: a lone '%' in the SQL would fail
        sql = " ".join(sql.split())
        self.log.append((sql, params))
        if sql.startswith("SET SESSION"):
            self.rows = []
        elif sql.startswith("SELECT name FROM sensors WHERE name IN"):  # thumbnails.json
            self.rows = [(s[0],) for s in self.SENSORS if s[0].decode() in params]
        elif sql.startswith("SELECT name, sensor_label"):
            self.rows = self.SENSORS
        elif sql.startswith("SELECT sensor_label, unit FROM sensors"):
            self.rows = [(s[1], s[2]) for s in self.SENSORS if s[0].decode() == params[0]]
        elif sql.startswith("SELECT s.graph_min_range"):
            self.rows = self.SETTINGS.get(params[0], [])
        elif sql.startswith("SELECT MIN(epochtimestamp)"):
            self.rows = [(1500000000,)]
        elif sql.startswith("SELECT epochtimestamp, measure"):
            self.rows = [(1764000000, 12.345678)]
        elif "DIV" in sql and params[2] == self.failing_sensor:
            raise RuntimeError(1969, "Query execution was interrupted (max_statement_time exceeded)")
        elif "DIV" in sql and "RADIANS" in sql:  # directions: north, east components of their mean vector
            offset, step, _, start, end = params
            self.rows = [((epoch + offset) // step, -0.6, -0.6, None, 4) for epoch in range(start, end, step)]
        elif "DIV" in sql:
            offset, step, _, start, end = params
            self.rows = [((epoch + offset) // step, 12.345678, 11.0, 13.0, 15) for epoch in range(start, end, step)]
        else:
            raise AssertionError("unexpected SQL: " + sql)

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class CgiScriptsTest(unittest.TestCase):

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="chart-test-")
        self.queries = []
        fake_db = types.ModuleType("db_module")
        fake_db.get_home = lambda: self.home
        fake_db.get_conn = lambda host=None: types.SimpleNamespace(
            cursor=lambda: FakeCursor(self.queries), close=lambda: None)
        self.config = configparser.ConfigParser()  # the web server's: no language set, English
        fake_db.get_config = lambda: self.config
        self.saved_db_module = sys.modules.get("db_module")
        sys.modules["db_module"] = fake_db

    def tearDown(self):
        if self.saved_db_module is None:
            sys.modules.pop("db_module", None)
        else:
            sys.modules["db_module"] = self.saved_db_module
        os.environ.pop("QUERY_STRING", None)
        os.environ.pop("HTTP_COOKIE", None)
        import shutil
        shutil.rmtree(self.home, ignore_errors=True)

    def run_script(self, name, query):
        spec = importlib.util.spec_from_file_location(name.replace(".", "_"), os.path.join(PUBLIC_HTML, name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        os.environ["QUERY_STRING"] = query
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            module.main()
        head, _, body = output.getvalue().partition("\n\n")
        return head, body

    def test_measures_json(self):
        head, body = self.run_script("measures.json", "sensor=pressure&end=1764086400&span=86400&points=96")
        self.assertIn("Content-Type: application/json", head)
        data = json.loads(body)
        self.assertEqual("pressure", data["sensor"]["name"])
        self.assertEqual(["temp_ext", "pressure", "wind_dir"], [s["name"] for s in data["sensors"]])
        self.assertEqual(900, data["step"])
        self.assertEqual(1764000000, data["start"])
        self.assertEqual(96, len(data["buckets"]))
        self.assertEqual([1764000000, 12.35, 11.0, 13.0, 15], data["buckets"][0])  # decimals + 1
        self.assertEqual([1764000000, 12.35], data["last"])
        self.assertEqual(20, data["sensor"]["min_range"])
        self.assertEqual([], data["sensor"]["bands"])
        self.assertIsNone(data["sensor"]["kind"])

    def test_measures_json_tells_whether_the_export_page_is_linked(self):
        # The graph page links the export page once it is in the web root (the server's working directory)
        saved = os.getcwd()
        try:
            os.chdir(self.home)
            self.assertFalse(json.loads(self.run_script("measures.json", "sensor=pressure")[1])["export"])
            for name in ("export.html", "export.csv"):
                open(os.path.join(self.home, name), "w").close()
            self.assertTrue(json.loads(self.run_script("measures.json", "sensor=pressure")[1])["export"])
        finally:
            os.chdir(saved)

    def test_thumbnails_json(self):
        # The thumbnails of the home page in one request: graph.svg's SVG, for the known sensors only
        head, body = self.run_script("thumbnails.json", "sensors=temp_ext,wind_dir%2Cnope,bad'name,temp_ext"
                                                        "&end=1764086399&width=150&height=40")
        self.assertIn("Content-Type: application/json", head)
        self.assertIn("max-age=300", head)  # an unknown sensor is not a missing thumbnail
        data = json.loads(body)
        self.assertEqual((1764086399, 150, 40), (data["end"], data["width"], data["height"]))
        self.assertEqual(["temp_ext", "wind_dir"], sorted(data["svg"]))
        line = parse_svg(data["svg"]["temp_ext"])
        self.assertEqual(("150", "40"), (line.get("width"), line.get("height")))
        self.assertIsNotNone(line.find(SVG + "polyline"))
        self.assertIsNone(line.find(SVG + "title"))  # the tile's own title (time of the measure) shows
        self.assertEqual(["#ddf2d6"], [r.get("fill") for r in line.iter(SVG + "rect")])  # bands: 7 to 17 °C
        self.assertTrue(list(parse_svg(data["svg"]["wind_dir"]).iter(SVG + "circle")))  # directions: dots
        names = [params for sql, params in self.queries if "WHERE name IN" in sql]
        self.assertEqual([("temp_ext", "wind_dir", "nope")], names)  # one query for the labels, valid names only
        head, body = self.run_script("thumbnails.json", "sensors=pressure&end=1764086399")
        self.assertIn("max-age=300", head)
        self.assertEqual(["pressure"], list(json.loads(body)["svg"]))

    def test_thumbnails_json_without_one_sensor(self):
        # A query cut by max_statement_time on one sensor: the others still get their thumbnail
        try:
            FakeCursor.failing_sensor = "pressure"
            head, body = self.run_script("thumbnails.json", "sensors=temp_ext,pressure,wind_dir&end=1764086399")
        finally:
            FakeCursor.failing_sensor = None
        self.assertEqual(["temp_ext", "wind_dir"], sorted(json.loads(body)["svg"]))
        self.assertIn("no-store", head)

    def test_thumbnails_json_deadline(self):
        spec = importlib.util.spec_from_file_location("thumbnails_json", os.path.join(PUBLIC_HTML,
                                                                                      "thumbnails.json.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # Near the deadline: the session's queries are cut at it
        svgs, known = module.thumbnails(FakeCursor(self.queries), ["temp_ext", "pressure"], 1764086400, 100, 40,
                                        time.monotonic() + 5)
        self.assertEqual(2, known)
        self.assertEqual(["pressure", "temp_ext"], sorted(svgs))
        limits = [params[0] for sql, params in self.queries if sql.startswith("SET SESSION max_statement_time")]
        self.assertEqual(1, len(limits))
        self.assertTrue(4 <= limits[0] <= 5, limits)
        # Past it: no query, no thumbnail
        del self.queries[:]
        self.assertEqual(({}, 1), module.thumbnails(FakeCursor(self.queries), ["temp_ext"], 1764086400, 100, 40,
                                                    time.monotonic() + 0.5))
        self.assertFalse([sql for sql, params in self.queries if "DIV" in sql])

    def test_thumbnails_json_without_sensors(self):
        head, body = self.run_script("thumbnails.json", "")
        self.assertEqual({}, json.loads(body)["svg"])
        self.assertFalse([sql for sql, params in self.queries if "WHERE name IN" in sql])

    def test_measures_json_directions(self):
        data = json.loads(self.run_script("measures.json", "sensor=wind_dir&end=1764086400&span=86400&points=96")[1])
        self.assertEqual("direction", data["sensor"]["kind"])
        # Mean vector (-0.6 north, -0.6 east): south-west, 225°, steadiness 0.85; min = max = the direction
        self.assertEqual([1764000000, 225.0, 225.0, 225.0, 4, 0.85], data["buckets"][0])

    def test_graph_svg_directions(self):
        _, body = self.run_script("graph.svg", "sensor=wind_dir&maxepoch=1764086399&width=980")
        root = parse_svg(body)
        self.assertIsNone(root.find(SVG + "polyline"))
        self.assertEqual(DAY // 120, len(list(root.iter(SVG + "circle"))))  # a dot per bucket of 2 min
        self.assertIn("SW", [t.text for t in root.iter(SVG + "text")])

    def test_measures_json_graph_settings(self):
        data = json.loads(self.run_script("measures.json", "sensor=temp_ext")[1])
        self.assertEqual(10, data["sensor"]["min_range"])
        self.assertEqual([[None, 0, "#dcedfb"], [0, 10, "#ddf2d6"], [20, None, "#fcf4c2"]], data["sensor"]["bands"])
        self.assertNotIn("bands", data["sensors"][0])  # only for the sensor shown
        self.assertEqual((None, None), (data["sensor"]["floor"], data["sensor"]["ceiling"]))

    def test_floor_and_ceiling(self):
        saved = FakeCursor.SETTINGS
        try:
            FakeCursor.SETTINGS = dict(saved, pressure=[(None, None, 0, 100, None, None, None)])
            data = json.loads(self.run_script("measures.json", "sensor=pressure")[1])
            _, body = self.run_script("graph.svg", "sensor=pressure&maxepoch=1764086399&width=980")
        finally:
            FakeCursor.SETTINGS = saved
        self.assertEqual((0, 100), (data["sensor"]["floor"], data["sensor"]["ceiling"]))
        labels = [t.text for t in parse_svg(body).iter(SVG + "text")]
        self.assertIn("0", labels)
        self.assertIn("100", labels)

    def test_graph_svg_bands_and_min_range(self):
        # Measures from 11 to 13 °C, scale of at least 10 °C: from 7 to 17, over the bands below 10 and 10-20
        _, body = self.run_script("graph.svg", "sensor=temp_ext&maxepoch=1764086399&width=100")
        fills = [r.get("fill") for r in parse_svg(body).iter(SVG + "rect")]
        self.assertEqual(["#ddf2d6"], fills)

    def test_graph_svg_without_the_migration(self):
        # A station updated by 'git pull' before running db_migrate.sh: graphs drawn as before
        class OperationalError(Exception):
            pass
        saved = FakeCursor.execute

        def execute(cursor, sql, params=()):
            if "graph_min_range" in sql:
                raise OperationalError(1054, "Unknown column 's.graph_min_range' in 'field list'")
            return saved(cursor, sql, params)
        try:
            FakeCursor.execute = execute
            head, body = self.run_script("graph.svg", "sensor=temp_ext&maxepoch=1764086399&width=100")
            self.assertIn("max-age", head)
            self.assertIsNotNone(parse_svg(body).find(SVG + "polyline"))
            data = json.loads(self.run_script("measures.json", "sensor=temp_ext")[1])
            self.assertEqual((None, [], None, None, None), (data["sensor"]["min_range"], data["sensor"]["bands"],
                                                            data["sensor"]["kind"], data["sensor"]["floor"],
                                                            data["sensor"]["ceiling"]))
        finally:
            FakeCursor.execute = saved

    def test_measures_json_defaults_and_unknown_sensor(self):
        data = json.loads(self.run_script("measures.json", "")[1])
        self.assertEqual("temp_ext", data["sensor"]["name"])  # highest priority
        self.assertEqual(86400, data["end"] - data["start"])
        data = json.loads(self.run_script("measures.json", "sensor=nope'%20OR%201=1")[1])
        self.assertIn("error", data)
        self.assertEqual(3, len(data["sensors"]))

    def test_texts_in_the_site_or_the_visitor_language(self):
        data = json.loads(self.run_script("measures.json", "sensor=nope")[1])
        self.assertEqual("Unknown sensor: nope", data["error"])
        self.assertEqual({"language": "en", "title": "Weather station"},
                         {key: data["page"][key] for key in ("language", "title")})
        self.assertEqual(["format", "graph"], sorted(data["page"]["texts"]))
        # The site's language and title (web server's config)
        self.config.read_string("[DEFAULT]\nLanguage = fr\nTitle = Météo 100 %\n")  # '%': not an interpolation
        data = json.loads(self.run_script("measures.json", "sensor=temp_ext&end=1764086400&span=86400")[1])
        self.assertEqual(("fr", "Météo 100 %"), (data["page"]["language"], data["page"]["title"]))
        self.assertEqual("Graphique", data["page"]["texts"]["graph"]["title"])
        self.assertEqual("Capteur inconnu : nope",
                         json.loads(self.run_script("measures.json", "sensor=nope")[1])["error"])
        root = parse_svg(self.run_script("graph.svg", "sensor=wind_dir&maxepoch=1764086399&width=980")[1])
        self.assertIn("SO", [t.text for t in root.iter(SVG + "text")])
        # The visitor's choice (cookie of the home page); one without a catalogue: the site's
        os.environ["HTTP_COOKIE"] = "other=1; lang=ja"
        data = json.loads(self.run_script("measures.json", "sensor=nope")[1])
        self.assertEqual(("ja", "不明なセンサー：nope"), (data["page"]["language"], data["error"]))
        os.environ["HTTP_COOKIE"] = "lang=../../etc/passwd"
        self.assertEqual("fr", json.loads(self.run_script("measures.json", "sensor=nope")[1])["page"]["language"])
        os.environ["HTTP_COOKIE"] = "lang=ko"
        self.assertEqual("fr", json.loads(self.run_script("measures.json", "sensor=nope")[1])["page"]["language"])

    def test_measures_json_clamps_parameters(self):
        data = json.loads(self.run_script("measures.json", "end=1764086400&span=abc&points=999999")[1])
        self.assertEqual(86400, data["end"] - data["start"])
        self.assertEqual(60, data["step"])  # 3000 points at most

    def test_graph_svg_thumbnail_and_large(self):
        head, body = self.run_script("graph.svg", "sensor=temp_ext&maxepoch=1764086399&width=100")
        self.assertIn("Content-Type: image/svg+xml", head)
        self.assertIsNone(parse_svg(body).find(SVG + "text"))
        _, body = self.run_script("graph.svg", "sensor=temp_ext&maxepoch=1764086399&width=980")
        self.assertTrue(list(parse_svg(body).iter(SVG + "text")))
        self.assertIn(("SET SESSION max_statement_time = %s", (30,)), self.queries)  # time limit

    def test_infinite_numbers_fall_back_to_defaults(self):
        head, body = self.run_script("graph.svg", "sensor=temp_ext&width=inf&maxepoch=1e999")
        self.assertIn("Content-Type: image/svg+xml", head)
        self.assertEqual("500", parse_svg(body).get("width"))
        data = json.loads(self.run_script("measures.json", "sensor=temp_ext&end=1764086400&span=inf")[1])
        self.assertEqual(86400, data["end"] - data["start"])

    def test_errors_are_not_cached_nor_detailed(self):
        def broken_conn(host=None):
            raise RuntimeError("(1045, \"Access denied for user 'web'@'localhost'\")")
        sys.modules["db_module"].get_conn = broken_conn
        head, body = self.run_script("graph.svg", "sensor=temp_ext&width=100")
        self.assertIn("Cache-Control: no-store", head)
        parse_svg(body)
        data = json.loads(self.run_script("measures.json", "sensor=temp_ext")[1])
        self.assertNotIn("web", data["error"])

    def test_long_reads_limited(self):
        # Both slots taken (e.g. two year-long reads running): a third long read is refused at once
        folder = os.path.join(self.home, ".cache", "measures-json-slots")
        os.makedirs(folder)
        held = [open(os.path.join(folder, "%d.lock" % slot), "w") for slot in range(2)]
        try:
            for lock_file in held:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            data = json.loads(self.run_script("measures.json", "sensor=temp_ext&span=31536000")[1])
            self.assertIn("try again", data["error"])
            self.assertFalse(any("DIV" in sql for sql, _ in self.queries))
            data = json.loads(self.run_script("measures.json", "sensor=temp_ext&span=86400")[1])  # short: not limited
            self.assertNotIn("error", data)
        finally:
            for lock_file in held:
                lock_file.close()
        data = json.loads(self.run_script("measures.json", "sensor=temp_ext&span=31536000")[1])
        self.assertNotIn("error", data)

    @unittest.skipIf(os.geteuid() == 0, "root writes any file")
    def test_long_reads_not_refused_without_writable_slots(self):
        # Lock files left by another user (or read-only): long reads are served, not limited
        folder = os.path.join(self.home, ".cache", "measures-json-slots")
        os.makedirs(folder)
        for slot in range(2):
            open(os.path.join(folder, "%d.lock" % slot), "w").close()
            os.chmod(os.path.join(folder, "%d.lock" % slot), 0o444)
        data = json.loads(self.run_script("measures.json", "sensor=temp_ext&span=31536000")[1])
        self.assertNotIn("error", data)
        self.assertTrue(any("DIV" in sql for sql, _ in self.queries))

    def test_sensor_without_label_shows_its_name(self):
        saved = FakeCursor.SENSORS
        try:
            FakeCursor.SENSORS = [(b"temp_ext", None, "°C", 1, 0)]
            data = json.loads(self.run_script("measures.json", "sensor=temp_ext")[1])
        finally:
            FakeCursor.SENSORS = saved
        self.assertEqual("temp_ext", data["sensor"]["label"])
        self.assertEqual("temp_ext", data["sensors"][0]["label"])

    def test_timeout_recognised_by_its_error_code(self):
        class DatabaseError(Exception):
            pass

        saved = FakeCursor.execute

        def failing(message_args):
            def execute(cursor, sql, params=()):
                if "DIV" in sql:
                    raise DatabaseError(*message_args)
                return saved(cursor, sql, params)
            return execute

        try:
            FakeCursor.execute = failing((1969, "Query execution was interrupted (max_statement_time exceeded)"))
            self.assertIn("too long", json.loads(self.run_script("measures.json", "sensor=temp_ext")[1])["error"])
            FakeCursor.execute = failing((1146, "Table 'x' doesn't exist since 1969-12-31"))
            self.assertNotIn("trop longue", json.loads(self.run_script("measures.json", "sensor=temp_ext")[1])["error"])
        finally:
            FakeCursor.execute = saved

    def test_graph_svg_unknown_sensor_does_not_query_measures(self):
        _, body = self.run_script("graph.svg", "sensor=x'%3B%20DROP%20TABLE%20sensors&width=100")
        parse_svg(body)
        self.assertFalse(any("DIV" in sql for sql, _ in self.queries))


if __name__ == "__main__":
    unittest.main()
