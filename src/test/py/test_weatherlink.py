"""Tests of weatherlink.py (Davis station read from the WeatherLink cloud, API v2), without network nor database.

Run from the repository root: python3 -m unittest discover -s src/test/py -v
"""
import configparser
import fcntl
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py"))
import measures_store  # noqa: E402
import weatherlink  # noqa: E402

KEY = "k3y0123456789abcdef0123456789abc"
SECRET = "s3cr3t0123456789abcdef012345678"
TS = 1796514300

# Shape of a real /current answer of a WeatherLink Console 6313 with a Vantage Pro2 Plus (trimmed)
CURRENT = {
    "station_id": 123456,
    "generated_at": TS + 775,
    "sensors": [
        {"lsid": 1000004, "sensor_type": 50, "data_structure_type": 23, "data": [{
            "ts": TS, "tz_offset": 3600, "temp": 36.9, "hum": 81.9, "dew_point": 31.9, "solar_rad": 0,
            "uv_index": None, "wind_speed_avg_last_10_min": None, "wind_speed_hi_last_10_min": None,
            "wind_dir_scalar_avg_last_10_min": None, "rainfall_day_mm": 0.762, "rainfall_day_in": 0.03,
            "rain_storm_current_start_at": TS - 21147, "et_day": 0.01}]},
        {"lsid": 1000003, "sensor_type": 365, "data_structure_type": 21, "data": [{
            "ts": TS, "tz_offset": 3600, "temp_in": 71.7, "hum_in": 45.6}]},
        {"lsid": 1000002, "sensor_type": 242, "data_structure_type": 19, "data": [{
            "ts": TS, "tz_offset": 3600, "bar_sea_level": 30.577, "bar_trend": 0.801}]},
        {"lsid": 1000001, "sensor_type": 509, "data_structure_type": 27, "data": [{
            "ts": TS, "battery_percent": 15, "console_sw_version": "1.4.93", "charger_plugged": 0}]},
    ],
}


def config_with(section_text):
    config = configparser.ConfigParser()
    config.read_string(section_text)
    return config


CONFIG = config_with("[weatherlink:davis]\nstation_id = 123456\napi_key = " + KEY + "\napi_secret = " + SECRET + "\n")


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def at(current, ts):
    """A copy of the answer `current` with all its records at `ts`."""
    copy = json.loads(json.dumps(current))
    for sensor in copy["sensors"]:
        sensor["data"][0]["ts"] = ts
    return copy


class FakeOpener:
    """Stands for urllib.request.urlopen: records the requests, answers `answers` in turn (dict or exception)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(json.dumps(answer).encode("utf-8"))


class FakeCursor:
    def __init__(self, rows, failing):
        self.rows = rows  # [(epoch, measure, sensor)] shared with the connection
        self.failing = failing  # inserts raise, as with the database unreachable
        self.result = None
        self.rowcount = -1

    def execute(self, sql, params=()):
        sql % tuple("x" for _ in params)  # the query must survive pymysql's % formatting
        if sql.startswith("SELECT MAX(epochtimestamp) FROM raw_measures WHERE sensor = %s"):
            epochs = [epoch for (epoch, measure, sensor) in self.rows if sensor == params[0]]
            self.result = [(max(epochs) if epochs else None,)]
        else:  # the values already stored at these seconds, read by measures_store.store()
            assert sql.startswith("SELECT epochtimestamp, measure FROM raw_measures WHERE sensor = %s"), sql
            sensor, first, last = params
            self.result = [(epoch, measure) for (epoch, measure, name) in self.rows
                           if name == sensor and first <= epoch <= last]

    def fetchone(self):
        return self.result[0]

    def fetchall(self):
        return self.result

    def executemany(self, sql, rows):
        assert sql == measures_store.INSERT, sql
        if self.failing:
            raise OSError("(2003, \"Can't connect to MySQL server\")")
        self.rows.extend(rows)
        self.rowcount = len(rows)


class FakeConn:
    def __init__(self, rows=None, failing=False):
        self.rows = rows if rows is not None else []
        self.failing = failing
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return FakeCursor(self.rows, self.failing)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


SENSOR_ROWS = [
    ("dv_temp", 1, "weatherlink:davis:temp"),
    ("dv_hum", 0, "weatherlink:davis:hum"),
    ("dv_press", 1, "weatherlink:davis:bar_sea_level"),
    ("dv_wind", 0, "weatherlink:davis:wind_speed_avg_last_10_min"),
    ("dv_rain", 1, "weatherlink:davis:rainfall_day_mm"),
    ("dv_batt", 0, "weatherlink:davis:battery_percent"),
]


class ParseSensorTypeTest(unittest.TestCase):
    def test_station_and_field(self):
        self.assertEqual(weatherlink.parse_sensor_type("weatherlink:davis:temp"), ("davis", "temp", None))

    def test_sensor_picked_by_lsid(self):
        self.assertEqual(weatherlink.parse_sensor_type("weatherlink:davis:temp@1000004"),
                         ("davis", "temp", 1000004))

    def test_malformed(self):
        for sensor_type in ("weatherlink:davis", "weatherlink::temp", "weatherlink:davis:", "weatherlink:a:b:c",
                            "weatherlink:davis:temp@x", "weatherlink:davis:Temp", "weatherlink:davis:te mp",
                            "weatherlink:a/b:temp", "weatherlink:../x:temp", "remote:192.168.1.169", "", None):
            self.assertIsNone(weatherlink.parse_sensor_type(sensor_type), sensor_type)
        self.assertEqual(weatherlink.parse_sensor_type("weatherlink:Davis-2:temp"), ("Davis-2", "temp", None))


class ConvertTest(unittest.TestCase):
    def test_temperatures_to_celsius(self):
        self.assertAlmostEqual(weatherlink.convert("temp", 32), 0)
        self.assertAlmostEqual(weatherlink.convert("temp", 212), 100)
        for field in ("temp_in", "dew_point", "dew_point_in", "heat_index", "wind_chill", "thsw_index", "wet_bulb"):
            self.assertAlmostEqual(weatherlink.convert(field, 50), 10, msg=field)

    def test_pressure_wind_rain(self):
        self.assertAlmostEqual(weatherlink.convert("bar_sea_level", 30.577), 1035.46, places=2)
        self.assertAlmostEqual(weatherlink.convert("wind_speed_avg_last_10_min", 10), 16.09344)
        self.assertAlmostEqual(weatherlink.convert("rainfall_day_in", 1), 25.4)
        self.assertAlmostEqual(weatherlink.convert("rain_rate_last_in", 0.5), 12.7)
        self.assertAlmostEqual(weatherlink.convert("et_day", 0.1), 2.54)

    def test_older_data_structures(self):  # Vantage consoles behind a WeatherLink IP / USB logger
        self.assertAlmostEqual(weatherlink.convert("bar", 30), 1015.92, places=2)
        self.assertAlmostEqual(weatherlink.convert("wind_gust_10_min", 10), 16.09344)
        self.assertAlmostEqual(weatherlink.convert("temp_out", 50), 10)
        self.assertAlmostEqual(weatherlink.convert("rain_day_in", 1), 25.4)

    def test_rounding_as_local_sensors(self):
        self.assertEqual(weatherlink.round_value(2.7222, 1), 2.7)
        self.assertEqual(weatherlink.round_value(81.9, 0), 82)
        self.assertEqual(weatherlink.round_value(1037.2, -1), 1040)

    def test_unchanged(self):
        for field in ("hum", "hum_in", "rainfall_day_mm", "rain_rate_last_mm", "solar_rad", "uv_index",
                      "wind_dir_scalar_avg_last_10_min", "battery_percent", "ts", "rain_storm_current_start_at"):
            self.assertEqual(weatherlink.convert(field, 42.5), 42.5, field)
        self.assertIsNone(weatherlink.convert("temp", None))


class ExtractTest(unittest.TestCase):
    def test_fields_of_each_sensor(self):
        ts, value = weatherlink.extract(CURRENT, "temp")
        self.assertEqual(ts, TS)
        self.assertAlmostEqual(value, 2.722, places=3)
        self.assertAlmostEqual(weatherlink.extract(CURRENT, "temp_in")[1], 22.06, places=2)
        self.assertAlmostEqual(weatherlink.extract(CURRENT, "bar_sea_level")[1], 1035.46, places=2)
        self.assertEqual(weatherlink.extract(CURRENT, "battery_percent"), (TS, 15))

    def test_null_missing_or_text(self):
        self.assertIsNone(weatherlink.extract(CURRENT, "wind_speed_avg_last_10_min"))  # anemometer not connected
        self.assertIsNone(weatherlink.extract(CURRENT, "no_such_field"))
        self.assertIsNone(weatherlink.extract(CURRENT, "console_sw_version"))
        self.assertIsNone(weatherlink.extract({}, "temp"))

    def test_lsid(self):
        self.assertIsNotNone(weatherlink.extract(CURRENT, "temp", 1000004))
        self.assertIsNone(weatherlink.extract(CURRENT, "temp", 1000003))

    def test_first_sensor_with_a_value(self):  # e.g. two transmitters, the first one not reporting
        two = {"sensors": [{"lsid": 1, "data": [{"ts": TS, "temp": None}]},
                           {"lsid": 2, "data": [{"ts": TS + 60, "temp": 50}]}]}
        self.assertEqual(weatherlink.extract(two, "temp"), (TS + 60, 10))
        self.assertIsNone(weatherlink.extract(two, "temp", 1))
        self.assertEqual(weatherlink.records_with(two, "temp"), [(TS, None), (TS + 60, 50)])


class NextDueTest(unittest.TestCase):
    def test_interval_after_the_oldest_record_used(self):
        self.assertEqual(weatherlink.next_due([TS, TS + 600], TS + 700, 900), TS + 900)
        self.assertEqual(weatherlink.next_due([TS], TS + 960, 900), TS + 900)  # not published yet: next run
        # A record more than 2 intervals old (e.g. a transmitter offline) does not hold the others back
        self.assertEqual(weatherlink.next_due([TS - 3600, TS], TS + 120, 900), TS + 900)

    def test_silent_station_or_no_field_every_half_interval(self):
        self.assertEqual(weatherlink.next_due([TS], TS + 1900, 900), TS + 2350)
        self.assertEqual(weatherlink.next_due([], TS, 900), TS + 450)

    def test_state_file(self):
        path = os.path.join(tempfile.mkdtemp(), "weatherlink_davis.json")
        self.assertIsNone(weatherlink.read_due(path))
        weatherlink.write_due(path, TS)
        self.assertEqual(weatherlink.read_due(path), TS)
        with open(path, "w") as broken:
            broken.write("{")
        self.assertIsNone(weatherlink.read_due(path))


class RequestTest(unittest.TestCase):
    def test_secret_only_in_a_header(self):
        request = weatherlink.build_request("123456", KEY, SECRET)
        self.assertEqual(request.full_url, "https://api.weatherlink.com/v2/current/123456?api-key=" + KEY)
        self.assertEqual(request.get_header("X-api-secret"), SECRET)
        self.assertNotIn(SECRET, request.full_url)

    def test_station_id_cannot_change_the_path(self):
        self.assertTrue(weatherlink.build_request("../stations", KEY, SECRET).full_url
                        .startswith("https://api.weatherlink.com/v2/current/..%2Fstations?"))

    def test_errors_without_key_nor_secret(self):
        http_error = urllib.error.HTTPError("https://x/?api-key=" + KEY, 401, "Unauthorized", {}, None)
        url_error = urllib.error.URLError("failed for https://api/?api-key=" + KEY + " " + SECRET)
        for error in (http_error, url_error):
            with self.assertRaises(RuntimeError) as raised:
                weatherlink.fetch_current("123456", KEY, SECRET, FakeOpener(error))
            self.assertNotIn(KEY, str(raised.exception))
            self.assertNotIn(SECRET, str(raised.exception))

    def test_settings(self):
        self.assertEqual(weatherlink.station_settings(CONFIG, "davis"), ("123456", KEY, SECRET, 900))
        with self.assertRaises(ValueError):
            weatherlink.station_settings(CONFIG, "other")
        with self.assertRaises(ValueError):
            weatherlink.station_settings(config_with("[weatherlink:davis]\nstation_id = 1\n"), "davis")
        percent = config_with("[weatherlink:davis]\nstation_id = 1\napi_key = a%b\napi_secret = c%d\n"
                              "record_interval = 300\n")
        self.assertEqual(weatherlink.station_settings(percent, "davis"), ("1", "a%b", "c%d", 300))


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.locks = tempfile.mkdtemp()
        self.saved_conflicts_file = measures_store.CONFLICTS_FILE
        measures_store.CONFLICTS_FILE = os.path.join(self.locks, "conflicting_measures.tsv")

    def tearDown(self):
        measures_store.CONFLICTS_FILE = self.saved_conflicts_file

    def collect(self, conn, opener, now, rows=SENSOR_ROWS, config=CONFIG, keep=None):
        with self.assertLogs("weatherlink", level="DEBUG") as logs:
            inserted = weatherlink.collect(conn, rows, config, now, self.locks, opener, keep)
        text = "\n".join(logs.output)
        self.assertNotIn(KEY, text)
        self.assertNotIn(SECRET, text)
        return inserted, text

    def test_first_record_then_not_due_then_same_record_then_new_one(self):
        conn, opener = FakeConn(), FakeOpener(CURRENT)
        inserted, text = self.collect(conn, opener, TS + 120)
        self.assertEqual(inserted, 5)  # no wind: anemometer not connected
        self.assertEqual(sorted(conn.rows), sorted([(TS, 2.7, "dv_temp"), (TS, 82, "dv_hum"),
                                                    (TS, 1035.5, "dv_press"), (TS, 0.8, "dv_rain"),
                                                    (TS, 15, "dv_batt")]))
        self.assertIn("no value for 'wind_speed_avg_last_10_min'", text)
        self.assertEqual(conn.commits, 1)
        self.assertEqual(opener.requests[0][1], weatherlink.TIMEOUT_SECONDS)

        self.assertEqual(self.collect(conn, opener, TS + 600)[0], 0)  # next record not due: no API call
        self.assertEqual(len(opener.requests), 1)

        self.assertEqual(self.collect(conn, opener, TS + 960)[0], 0)  # due, but not published yet
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(len(conn.rows), 5)

        opener.answers = [at(CURRENT, TS + 900)]
        self.assertEqual(self.collect(conn, opener, TS + 1020)[0], 5)
        self.assertEqual(len(conn.rows), 10)

    def test_silent_station_called_every_half_interval(self):
        conn, opener = FakeConn(), FakeOpener(CURRENT)
        self.assertEqual(self.collect(conn, opener, TS + 120)[0], 5)
        self.assertEqual(self.collect(conn, opener, TS + 1900)[0], 0)  # console offline: same record
        self.assertEqual(self.collect(conn, opener, TS + 1960)[0], 0)
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(self.collect(conn, opener, TS + 2350)[0], 0)
        self.assertEqual(len(opener.requests), 3)
        # Back online: its first record is stored by the next call
        opener.answers = [at(CURRENT, TS + 2700)]
        self.assertEqual(self.collect(conn, opener, TS + 2800)[0], 5)

    def test_offline_transmitter_does_not_slow_the_calls(self):
        # A second transmitter, offline for 2 hours, still in the answer: only the records used set the next call
        stale = json.loads(json.dumps(CURRENT))
        stale["sensors"].append({"lsid": 9, "data": [{"ts": TS - 7200, "temp": 40.0,
                                                      "wind_speed_avg_last_10_min": None}]})
        conn, opener = FakeConn(), FakeOpener(stale)
        self.assertEqual(self.collect(conn, opener, TS + 120)[0], 5)
        self.collect(conn, opener, TS + 900)
        self.assertEqual(len(opener.requests), 2)

    def test_api_failure_is_logged_rolled_back_and_retried_later(self):
        conn = FakeConn()
        opener = FakeOpener(urllib.error.HTTPError("u", 401, "Unauthorized", {}, None), CURRENT)
        inserted, text = self.collect(conn, opener, TS)
        self.assertEqual(inserted, 0)
        self.assertEqual(conn.rows, [])
        self.assertEqual(conn.rollbacks, 1)
        self.assertIn("HTTP 401", text)
        self.assertEqual(self.collect(conn, opener, TS + 60)[0], 0)  # not every run
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(self.collect(conn, opener, TS + 300)[0], 5)

    def test_records_kept_when_the_database_refuses_them(self):
        # Basic subscription: no history, a record not stored now would be lost. Kept, then not read again
        conn, opener, kept = FakeConn(failing=True), FakeOpener(CURRENT), []
        inserted, text = self.collect(conn, opener, TS + 120, keep=lambda rows, origin: kept.append((rows, origin)))
        self.assertEqual(conn.rows, [])
        self.assertEqual(1, len(kept))
        self.assertEqual("WeatherLink 'davis'", kept[0][1])
        self.assertIn((TS, 2.7, "dv_temp"), kept[0][0])
        self.assertEqual(5, len(kept[0][0]))
        self.assertIn("ERROR:weatherlink:WeatherLink station 'davis': records not stored now", text)
        self.assertEqual(conn.rollbacks, 1)
        self.assertEqual(self.collect(conn, opener, TS + 180, keep=kept.append)[0], 0)  # next record not due yet
        self.assertEqual(len(opener.requests), 1)
        # Without anywhere to keep them, the error is raised as before: logged, read again next run
        conn = FakeConn(failing=True)
        shutil.rmtree(self.locks)
        os.makedirs(self.locks)
        inserted, text = self.collect(conn, FakeOpener(CURRENT), TS + 120)
        self.assertEqual(inserted, 0)
        self.assertIn("Can't connect to MySQL server", text)

    def test_missing_section_and_malformed_type_do_not_stop_the_others(self):
        rows = [("bad", 0, "weatherlink:davis"), ("other", 1, "weatherlink:other:temp")] + SENSOR_ROWS[:1]
        conn = FakeConn()
        inserted, text = self.collect(conn, FakeOpener(CURRENT), TS, rows)
        self.assertEqual(inserted, 1)
        self.assertIn("no section [weatherlink:other]", text)
        self.assertIn("'bad'", text)

    def test_skipped_while_an_earlier_run_reads_the_station(self):
        conn, opener = FakeConn(), FakeOpener(CURRENT)
        with open(os.path.join(self.locks, "weatherlink_davis.lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            inserted, text = self.collect(conn, opener, TS)
        self.assertEqual(inserted, 0)
        self.assertEqual(opener.requests, [])
        self.assertIn("still reading it", text)


if __name__ == "__main__":
    unittest.main()
