#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Measures of a Davis station read from the WeatherLink cloud (API v2, https://weatherlink.github.io/v2-api/).

For a station whose console has no local access (e.g. the WeatherLink Console 6313): its measures are only
uploaded to weatherlink.com. Each measure kept here is a row of the `sensors` table whose sensor_type is
'weatherlink:<station>:<field>[@<lsid>]':
- <station> names the section [weatherlink:<station>] of the collector's config, which holds the account's API
  key and secret (weatherlink.com/account, "Generate v2 Key") and the station id: secrets stay in that config
  (mode 600), never in the repository nor in the database;
- <field> is a field of the station's current conditions (`/current/{station-id}`), e.g. temp, hum,
  bar_sea_level, wind_speed_avg_last_10_min, rainfall_day_mm, solar_rad, uv_index, temp_in, battery_percent;
- @<lsid> picks one of the station's sensors when several report the same field (e.g. two transmitters);
  without it, the first sensor reporting a value for the field is used.

Values are converted from the API's imperial units to the units of this project (see convert()): °C, hPa,
km/h, mm. Each measure is stored with the time of its record (`ts`), once: a record not newer than the last
one stored for that sensor is skipped, so polling more often than the station records never duplicates.

When to call the API (next_due(), kept per station in a small state file next to its lock): at most once per
collector run, from record_interval after the oldest record used by the station's sensors (their records may
have different times; records more than two intervals old, e.g. of a transmitter offline, left out), then
every run until the new record is published; when the station has been silent for more than two intervals
(console offline), every half interval (a record is never missed when it comes back); after a failed call,
5 minutes later at most. With a Basic (free) subscription the station has one record per 15 minutes and the
API keeps no history: a record missed while the master or the internet is down is lost.
"""

import contextlib
import fcntl
import json
import logging
import measures_store
import os
import re
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("weatherlink")

API_URL = "https://api.weatherlink.com/v2/"
TYPE_PREFIX = "weatherlink:"
SECTION_PREFIX = "weatherlink:"
DEFAULT_RECORD_INTERVAL = 900  # seconds between two records of a Basic subscription (Pro: 300, Pro+: 60)
TIMEOUT_SECONDS = 20  # per socket operation (connect, each read); the call runs after the local measures

# Conversions from the API's units, by field name (first match wins). Timestamps ('ts', '*_at') are never
# converted. '_in' means "inside" for temp_in / hum_in..., but "inches" for the rain and ET fields. Names of the
# older data structures (Vantage consoles behind a WeatherLink IP / USB logger: temp_out, bar, wind_gust_10_min,
# rain_day_in...) are covered too.
FAHRENHEIT_FIELDS = re.compile(r"^(temp|dew_point|heat_index|wind_chill|thw_index|thsw_index|wet_bulb|wbgt)(_|$)")
CONVERSIONS = (
    (re.compile(r"(^ts$|_at$)"), None),
    (FAHRENHEIT_FIELDS, lambda f: (f - 32) * 5 / 9),  # °F -> °C
    (re.compile(r"^wind_(speed|gust)"), lambda mph: mph * 1.609344),  # mph -> km/h
    (re.compile(r"^wind_run"), lambda miles: miles * 1.609344),  # miles -> km
    (re.compile(r"^bar(_|$)"), lambda inhg: inhg * 33.8638866667),  # inHg -> hPa (bar_trend: hPa per 3 h)
    (re.compile(r"^(rain|rainfall).*_in$|^et_"), lambda inches: inches * 25.4),  # inches -> mm
)
NAME = re.compile(r"^[A-Za-z0-9_-]+$")  # station: part of a config section name and of a file name
FIELD = re.compile(r"^[a-z0-9_]+$")


def parse_sensor_type(sensor_type):
    """'weatherlink:<station>:<field>[@<lsid>]' -> (station, field, lsid or None); None if malformed."""
    if not sensor_type or not sensor_type.startswith(TYPE_PREFIX):
        return None
    parts = sensor_type[len(TYPE_PREFIX):].split(":")
    if len(parts) != 2:
        return None
    station, field = parts
    lsid = None
    if "@" in field:
        field, lsid_text = field.split("@", 1)
        if not lsid_text.isdigit():
            return None
        lsid = int(lsid_text)
    if not NAME.match(station) or not FIELD.match(field):
        return None
    return station, field, lsid


def convert(field, value):
    """Value of `field` in the units of this project (°C, hPa, km/h, mm); None stays None."""
    if value is None:
        return None
    for pattern, conversion in CONVERSIONS:
        if pattern.search(field):
            return value if conversion is None else conversion(value)
    return value


def round_value(value, decimals):
    """As sensors_functions.round_value_decimals() (not imported: it needs the Raspberry Pi's gpiozero)."""
    decimals = int(decimals or 0)
    return round(value, decimals) if decimals > 0 else int(round(value, decimals))


def station_settings(config, station):
    """(station id, API key, API secret, record interval) of [weatherlink:<station>]; raises if incomplete."""
    section = SECTION_PREFIX + station
    if not config.has_section(section):
        raise ValueError("no section [{0}] in the config".format(section))
    # raw: a secret may contain '%', which ConfigParser would otherwise take for an interpolation
    settings = [config.get(section, key, raw=True, fallback="").strip()
                for key in ("station_id", "api_key", "api_secret")]
    missing = [key for key, value in zip(("station_id", "api_key", "api_secret"), settings) if not value]
    if missing:
        raise ValueError("[{0}] needs {1}".format(section, ", ".join(missing)))
    interval = config.getint(section, "record_interval", fallback=DEFAULT_RECORD_INTERVAL)
    return settings[0], settings[1], settings[2], interval


def build_request(station_id, api_key, api_secret):
    """Request of the station's current conditions: the key in the query string (as the API requires), the
    secret in a header only (never in a URL, which may end up in a log)."""
    url = API_URL + "current/" + urllib.parse.quote(str(station_id), safe="") + "?" \
        + urllib.parse.urlencode({"api-key": api_key})
    return urllib.request.Request(url, headers={"X-Api-Secret": api_secret, "Accept": "application/json",
                                                "User-Agent": "susanoo-weather-station"})


def fetch_current(station_id, api_key, api_secret, opener=urllib.request.urlopen):
    """Current conditions (decoded JSON). Errors are raised without the key nor the secret in their text."""
    try:
        with opener(build_request(station_id, api_key, api_secret), timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raise RuntimeError("WeatherLink API answered HTTP {0} for station {1}".format(err.code, station_id))
    except Exception as err:  # URLError, timeout, invalid JSON...
        text = str(err)
        for secret in (api_key, api_secret):
            text = text.replace(secret, "***")
        raise RuntimeError("WeatherLink API request for station {0} failed: {1}".format(station_id, text))


def records_with(current, field, lsid=None):
    """[(ts, raw value)] of the records of the current conditions that have `field`, in the API's order (only
    sensor `lsid`'s when given)."""
    found = []
    for sensor in current.get("sensors") or []:
        if lsid is not None and sensor.get("lsid") != lsid:
            continue
        for record in sensor.get("data") or []:
            if field in record and record.get("ts") is not None:
                found.append((int(record["ts"]), record[field]))
    return found


def extract(current, field, lsid=None):
    """(ts, value in project units) of the first record reporting a number for `field`, or None when no sensor
    of the station (or not sensor `lsid`) does: missing, null (e.g. an anemometer not connected) or text."""
    for ts, value in records_with(current, field, lsid):
        if value is not None and not isinstance(value, bool) and isinstance(value, (int, float)):
            return ts, convert(field, value)
    return None


def next_due(record_times, now, interval):
    """Time of the next API call after one at `now` whose answer had these times for the records used by the
    station's sensors: interval after the oldest one (the next record may then exist), so a record of a sensor
    recording at another time is not missed; every run until it is published. Records more than two intervals
    old (e.g. a transmitter offline) do not hold the others back. When all are (console offline) or there is
    none (no field reported): every half interval, so that calls, a minute late at worst (cron), never let a
    record go by unseen when the station comes back."""
    current = [ts for ts in record_times if now - ts <= 2 * interval]
    if not current:
        return now + interval // 2
    return min(current) + interval


def read_due(state_path):
    """Next call time stored for a station, or None (never called, or unreadable state: call now)."""
    try:
        with open(state_path) as state:
            return int(json.load(state)["next_due"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_due(state_path, due):
    with open(state_path + ".tmp", "w") as state:
        json.dump({"next_due": int(due)}, state)
    os.replace(state_path + ".tmp", state_path)


@contextlib.contextmanager
def station_lock(locks_folder, station):
    """Yields True when this run may read the station, False while an earlier run still does (a run may last
    longer than a minute when it also synchronises remote stations): never two inserts of the same record."""
    os.makedirs(locks_folder, exist_ok=True)
    with open(os.path.join(locks_folder, "weatherlink_" + station + ".lock"), "w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
        yield acquired


def last_epochs(curs, names):
    """{sensor name: newest stored epoch or None}; uses the (sensor, epochtimestamp...) index (migration 003)."""
    epochs = {}
    for name in names:
        curs.execute("SELECT MAX(epochtimestamp) FROM raw_measures WHERE sensor = %s", (name,))
        row = curs.fetchone()
        epochs[name] = row[0] if row and row[0] is not None else None
    return epochs


def collect_station(conn, station, sensors, config, now, locks_folder, opener=urllib.request.urlopen, keep=None):
    """Reads the current conditions of one station when due and stores the new records of its sensors.

    `sensors`: [(name, decimals, field, lsid)]. Returns the number of rows inserted (0 when not due). Records that
    cannot be stored (database error) are given to keep(rows, origin) (failed_request.append_measures(): stored by a
    later run, as a Basic subscription has no history to read them again); without `keep`, the error is raised."""
    station_id, api_key, api_secret, interval = station_settings(config, station)
    state_path = os.path.join(locks_folder, "weatherlink_" + station + ".json")
    with station_lock(locks_folder, station) as acquired:
        if not acquired:
            log.warning("WeatherLink station '{0}': an earlier run is still reading it, skipped".format(station))
            return 0
        due = read_due(state_path)
        if due is not None and now < due:
            log.debug("WeatherLink station '{0}': next call due in {1} s".format(station, due - now))
            return 0
        try:
            current = fetch_current(station_id, api_key, api_secret, opener)
        except Exception:
            write_due(state_path, now + min(interval, 300))  # API or internet down: retry later, not every run
            raise
        curs = conn.cursor()
        last = last_epochs(curs, [name for (name, decimals, field, lsid) in sensors])
        rows, record_times = [], []
        for (name, decimals, field, lsid) in sensors:
            found = extract(current, field, lsid)
            if found is None:
                log.info("\tWeatherLink '{0}': no value for '{1}'".format(name, field))
                continue
            ts, value = found
            record_times.append(ts)  # only the records used: not a null field nor another transmitter's
            if last[name] is not None and ts <= last[name]:
                continue  # record already stored
            rows.append((ts, round_value(value, decimals), name))
        origin = "WeatherLink '{0}'".format(station)
        try:
            measures_store.store(curs, rows, origin)
            conn.commit()
        except Exception:
            if keep is None:
                raise
            log.exception("WeatherLink station '{0}': records not stored now".format(station))
            keep(rows, origin)  # first (a dead connection may fail to roll back): stored later, not read again
            try:
                conn.rollback()
            except Exception:
                pass
        write_due(state_path, next_due(record_times, now, interval))  # after the commit: else retried next run
        log.info("WeatherLink station '{0}': {1} new value(s) {2}".format(station, len(rows), rows))
        return len(rows)


def collect(conn, sensor_rows, config, now, locks_folder, opener=urllib.request.urlopen, keep=None):
    """Stores the new records of every WeatherLink sensor. `sensor_rows`: (name, decimals, sensor_type) with
    name as str. A failing station is logged and does not stop the others. Returns the rows inserted. `keep`: see
    collect_station()."""
    stations = {}
    for (name, decimals, sensor_type) in sensor_rows:
        parsed = parse_sensor_type(sensor_type)
        if parsed is None:
            log.error("Sensor '{0}': sensor_type '{1}' is not 'weatherlink:<station>:<field>[@<lsid>]'"
                      .format(name, sensor_type))
            continue
        station, field, lsid = parsed
        stations.setdefault(station, []).append((name, decimals, field, lsid))
    inserted = 0
    for station, sensors in sorted(stations.items()):
        try:
            inserted += collect_station(conn, station, sensors, config, now, locks_folder, opener, keep)
        except Exception as err:
            log.error("WeatherLink station '{0}': {1}".format(station, err))
            try:
                conn.rollback()
            except Exception:
                pass
    return inserted
