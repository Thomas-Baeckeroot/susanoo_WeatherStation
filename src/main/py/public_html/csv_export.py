# -*- coding: utf-8 -*-
"""
Measures of several sensors written as a CSV file (export.csv.py), and what the export page (export.html.py) needs to
choose them. One row per minute ("every measure": the collector measures once a minute), 10 minutes, hour or local
day, in time order; one column per sensor, or three (average, minimum, maximum); a running total (e.g. the rain since
midnight) as its value at the end of each period: a day's total; times in the station's local time (the web
server's, on the database's host), as Excel reads them: "2026-12-07 23:34".

Speed on the NAS (an old ARM; pymysql, written in Python, reads ~10 000 rows a second): each query reads one sensor
over a chunk of days and returns all its buckets as one text (GROUP_CONCAT), their lines already written by
MariaDB; Python only merges the sensors' columns. Measured on the NAS: a week of 20 sensors to the minute in 1.3 s,
a year of a sensor measured every minute in 20 s. One query per row was ~5 times slower, and one query for all the
sensors (a column per sensor with IF()) 2 to 9 times slower.

Kept compatible with Python 3.7 (system python3 of the Raspberry Pis) and free of third-party modules.
"""

import datetime
import logging
import re
import time

import chart

MINUTE, HOUR, DAY = 60, 3600, 86400
# Rows of the file: one per minute (all the measures), per 10 minutes, per hour, per local day
STEPS = (MINUTE, 600, HOUR, DAY)
# Excel opens at most 1 048 576 rows: the header, this many lines and a last one telling why a file stops (if it
# does). Also what the NAS may be asked for at once
MAX_ROWS = 1048574
# Days read by a query: a week of minutes is ~10 000 buckets of a sensor (~300 kB of text)
CHUNK_DAYS = {MINUTE: 7, 600: 30, HOUR: 30, DAY: 30}
# Longest text of a query (the session's group_concat_max_len; the server's max_allowed_packet, 16 MB by default,
# caps it too): a chunk's is below 1 MB
GROUP_CONCAT_BYTES = 16 * 1024 * 1024
# Longest query (s) of the page and of the file, which anyone may ask for: one sensor over a chunk of days (a week of
# minutes: below a second on the NAS), the first and last measures of the sensors (~0.5 s with migration 003's index)
MAX_STATEMENT_SECONDS = 30
# Measures needed to find a sensor's usual time between two (its last ones)
INTERVAL_MEASURES = 11
# A whole text (fullmatch: "$" also takes a last line break, a file name's header line would be cut), ASCII digits
DATE_PATTERN = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
# A cell that a spreadsheet would run as a formula (a label from the database, possibly from a remote station)
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")

log = logging.getLogger("csv_export")


def optional_rows(curs, sql, params=()):
    """Rows of a query on a column of a migration, [] on a database without it (as index.html.py)."""
    try:
        curs.execute(sql, params)
        return curs.fetchall()
    except Exception as error:
        if (getattr(error, "args", None) or (None,))[0] not in chart.MISSING_SCHEMA_ERRORS:
            raise
        log.warning("Export without a setting, migration not applied? %s", error)
        return []


def read_sensors(curs):
    """The sensors that are measured (not the cameras), by priority: [{"name", "label", "unit", "decimals",
    "priority", "direction", "cumulative", "group"}]. Those not on the home page (low priority) too: they are
    recorded. "cumulative" (sensors.cumulative, of the first schema): a running total, reset at midnight, e.g. the
    rain since midnight of a Davis station."""
    curs.execute("SELECT name, priority, sensor_label, unit, decimals, cumulative FROM sensors"
                 " WHERE unit IS NULL OR unit <> 'picture' ORDER BY priority DESC")
    sensors = []
    for name, priority, label, unit, decimals, cumulative in curs.fetchall():
        name = name.decode("ascii") if isinstance(name, bytes) else name
        sensors.append({"name": name, "label": label or name, "unit": unit or "", "priority": priority or 0,
                        # Negative in the database (rounded to tens...): written as whole numbers
                        "decimals": 2 if decimals is None else max(0, min(int(decimals), 6)),
                        "cumulative": bool(cumulative)})
    # Settings of migrations 005 (directions, averaged as vectors) and 008 (groups of the home page)
    directions = {decoded(row[0]) for row in
                  optional_rows(curs, "SELECT name FROM sensors WHERE graph_kind = %s", (chart.DIRECTION,))}
    groups = {decoded(row[0]): row[1] for row in
              optional_rows(curs, "SELECT name, home_group FROM sensors WHERE home_group IS NOT NULL")}
    for sensor in sensors:
        sensor["direction"] = sensor["name"] in directions
        sensor["cumulative"] = sensor["cumulative"] and not sensor["direction"]  # a direction: averaged as vectors
        sensor["group"] = groups.get(sensor["name"])
    return sensors


def decoded(value):
    return value.decode("utf-8") if isinstance(value, bytes) else value


def read_spans(curs, names):
    """{name: (first epoch, last epoch, usual seconds between two measures)} of the sensors with measures.

    The first and last of all the sensors in one query (the (sensor, epochtimestamp) index read once per sensor,
    "index for group-by"); the usual time from the last INTERVAL_MEASURES measures of each one."""
    curs.execute("SELECT sensor, MIN(epochtimestamp), MAX(epochtimestamp) FROM raw_measures GROUP BY sensor")
    spans = {}
    for sensor, first, last in curs.fetchall():
        name = decoded(sensor)
        if name in names and first is not None:
            spans[name] = (int(first), int(last))
    result = {}
    for name, (first, last) in spans.items():
        curs.execute("SELECT epochtimestamp FROM raw_measures WHERE sensor = %s"
                     " ORDER BY epochtimestamp DESC LIMIT " + str(INTERVAL_MEASURES), (name,))
        epochs = [int(row[0]) for row in curs.fetchall()]
        gaps = sorted(newer - older for newer, older in zip(epochs, epochs[1:]))
        # The median gap (duplicates of the remote sync give 0): at least a minute, the collector's period
        interval = max(gaps[len(gaps) // 2], MINUTE) if gaps else MINUTE
        result[name] = (first, last, interval)
    return result


def estimated_rows(start, end, step, spans):
    """Lines of an export of [start, end) of sensors of read_spans() `spans` [(first, last, interval)]: one per bucket
    at most, one per measure of the most frequent sensor when it is measured less often than the buckets (every 15
    min: a line per 15 min, even "to the minute"); none before the first measure nor after the last one."""
    if not spans:
        return 0
    start = max(start, min(first for first, _, _ in spans))
    end = min(end, max(last for _, last, _ in spans) + step)
    finest = max(step, min(interval for _, _, interval in spans))
    return max(0, -(-(end - start) // finest))


def local_midnight(text, days_after=0):
    """Epoch of the local midnight starting the date "YYYY-MM-DD" (`days_after` days later), None if invalid."""
    match = DATE_PATTERN.fullmatch(text or "")
    if not match:
        return None
    try:
        day = datetime.date(*(int(part) for part in match.groups())) + datetime.timedelta(days=days_after)
        return int(time.mktime(day.timetuple()))
    except (ValueError, OverflowError):
        return None


def time_zone_mismatch(curs):
    """None when MariaDB's local times are the web server's, else what differs. The lines' dates and times are
    written by MariaDB (FROM_UNIXTIME(): its session's time zone), the days cut with the web server's UTC offsets
    (chunks()): both must be the station's, MariaDB on the same host with time_zone SYSTEM (the NAS, the Pis). A
    MariaDB in UTC (e.g. a Docker container) would date the lines 1 or 2 hours off. Noon of 1 January and 1 July:
    winter and summer times."""
    year = time.localtime().tm_year
    noons = [int(time.mktime((year, month, 1, 12, 0, 0, 0, 0, -1))) for month in (1, 7)]
    curs.execute("SELECT FROM_UNIXTIME(%s), FROM_UNIXTIME(%s)", tuple(noons))
    theirs = [str(value) for value in curs.fetchone()]
    ours = [time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(noon)) for noon in noons]
    return None if theirs == ours else "MariaDB %s, web server %s" % (theirs, ours)


def local_date(epoch):
    """"YYYY-MM-DD" of the local day of `epoch`."""
    return time.strftime("%Y-%m-%d", time.localtime(epoch))


def chunks(start, end, step):
    """[(from, to, UTC offset)] reading [start, end) (local midnights) in CHUNK_DAYS days, each from a local
    midnight. Offset None: daily buckets of a chunk where the clocks change, see bucket_sql()."""
    result = []
    first_day = datetime.date(*time.localtime(start)[:3])
    chunk_start, index = start, 1
    while chunk_start < end:
        chunk_end = min(int(time.mktime((first_day + datetime.timedelta(days=index * CHUNK_DAYS[step]))
                                        .timetuple())), end)
        offset = 0
        if step == DAY:
            ranges = chart.utc_offset_ranges(chunk_start, chunk_end)
            offset = ranges[0][2] if len(ranges) == 1 else None
        result.append((chunk_start, chunk_end, offset))
        chunk_start, index = chunk_end, index + 1
    return result


def value_columns(sensor, step, minmax):
    """Columns of a sensor: its average (the measure itself to the minute), and with `minmax` its minimum and
    maximum. Neither to the minute (a measure), nor for directions (the minimum and maximum of angles mean nothing),
    nor for running totals (one value: the total at the end of the period)."""
    return 3 if minmax and step != MINUTE and not sensor["direction"] and not sensor["cumulative"] else 1


def bucket_sql(sensor, step, minmax, offset, with_key=True):
    """Query of the buckets of a sensor in [%s, %s) (its name, then the period: the parameters), as one text: a line
    per bucket, in time order, "key;label;values" ("label;values" without key), the values with decimal points.

    Buckets shorter than a day: from multiples of `step` since the epoch (whole local hours where the UTC offset is
    a whole number of hours), their key their number. Local days: the UTC offset added before the division (integer
    arithmetic: converting each measure with FROM_UNIXTIME() made the query 2.4 times slower on the NAS), or, for a
    chunk where the clocks change (`offset` None), each measure converted; their key is their date. Labels and
    values are written by MariaDB, once per bucket. Grouping also merges the duplicates of the remote sync."""
    decimals = sensor["decimals"]
    average = str(decimals if step == MINUTE else decimals + 1)  # to the minute: the measure itself
    if sensor["direction"]:
        # The direction of the mean of the unit vectors (as chart.py), in [0, 360) once rounded
        values = ["MOD(ROUND(MOD(DEGREES(ATAN2(AVG(SIN(RADIANS(measure))), AVG(COS(RADIANS(measure))))) + 360, 360), "
                  + average + "), 360)"]
    elif sensor["cumulative"]:
        # A running total (the rain since midnight): its value at the end of the bucket, the largest; a local day's
        # is the day's total (the WeatherLink cloud's record of midnight is the new day's: 0). The average of a
        # total means nothing (the rain of an afternoon: a third of it for the day)
        values = ["ROUND(MAX(measure), " + str(decimals) + ")"]
    else:
        values = ["ROUND(AVG(measure), " + average + ")"]
        if value_columns(sensor, step, minmax) == 3:
            values += ["ROUND(MIN(measure), " + str(decimals) + ")", "ROUND(MAX(measure), " + str(decimals) + ")"]
    if step == DAY:
        group = ("TO_DAYS(FROM_UNIXTIME(epochtimestamp))" if offset is None
                 else "(epochtimestamp + " + str(int(offset)) + ") DIV " + str(DAY))
        label = key = "DATE(FROM_UNIXTIME(MIN(epochtimestamp)))"
    else:
        group = "epochtimestamp DIV " + str(step)
        # '%%': pymysql formats the query with '%' (the parameters)
        label = ("DATE_FORMAT(FROM_UNIXTIME(MIN(epochtimestamp) DIV " + str(step) + " * " + str(step) + "),"
                 " '%%Y-%%m-%%d %%H:%%i')")
        key = "MIN(epochtimestamp) DIV " + str(step)
    # IFNULL: CONCAT_WS() skips the NULL values (of NULL measures), which would shift the next columns
    fields = ([key] if with_key else []) + [label] + ["IFNULL(" + value + ", '')" for value in values]
    return ("SELECT   GROUP_CONCAT(line ORDER BY first SEPARATOR '\\n')"
            " FROM    (SELECT   MIN(epochtimestamp) AS first, CONCAT_WS(';', " + ", ".join(fields) + ") AS line"
            "          FROM     raw_measures"
            "          WHERE    sensor = %s AND epochtimestamp >= %s AND epochtimestamp < %s"
            "          GROUP BY " + group + ") AS buckets")


def chunk_lines(curs, sensors, step, minmax, chunk_start, chunk_end, offset):
    """Lines of [chunk_start, chunk_end) in time order: label and values separated by ";", decimal points; a sensor
    without measure in a bucket leaves its columns empty."""
    if len(sensors) == 1:  # the lines as MariaDB wrote them
        curs.execute(bucket_sql(sensors[0], step, minmax, offset, with_key=False),
                     (sensors[0]["name"], chunk_start, chunk_end))
        text = decoded((curs.fetchone() or (None,))[0])
        return text.split("\n") if text else []
    rows = {}
    empty = [";" * (value_columns(sensor, step, minmax) - 1) for sensor in sensors]
    for index, sensor in enumerate(sensors):
        curs.execute(bucket_sql(sensor, step, minmax, offset), (sensor["name"], chunk_start, chunk_end))
        text = decoded((curs.fetchone() or (None,))[0])
        if not text:
            continue
        for record in text.split("\n"):
            key, label, values = record.split(";", 2)
            row = rows.get(key)
            if row is None:
                row = rows[key] = [label] + empty
            row[index + 1] = values
    # Keys: bucket numbers (as many digits in a chunk), or dates "YYYY-MM-DD": in time order by length, then as texts
    return [";".join(rows[key]) for key in sorted(rows, key=lambda key: (len(key), key))]


# CSV files of the export page: (separator, decimal mark). A spreadsheet reads a CSV file with those of the
# computer's regional settings (Excel on a Mac set to English (Switzerland): "," and "."), not of its language
CSV_FORMATS = {"csv-semicolon": (";", ","), "csv-comma": (",", ".")}


def dialect(texts, file_format=None):
    """(separator, decimal mark) of a CSV file: the chosen one of CSV_FORMATS, else those of the page's language:
    ";" with a decimal comma where it is one (format.decimal of the catalogue, e.g. French, German), else "," and a
    decimal point."""
    if file_format in CSV_FORMATS:
        return CSV_FORMATS[file_format]
    decimal = texts("format.decimal")
    return (";", ",") if decimal == "," else (",", ".")


def localised(lines, separator, decimal):
    """Lines of chunk_lines() with the separator and decimal mark of the export (their labels hold neither)."""
    text = "\r\n".join(lines)
    if decimal == ",":
        return text.replace(".", ",")
    return text.replace(";", separator) if separator != ";" else text


def cell(text):
    """A cell of the header: quoted when needed (CSV), never read as a formula by a spreadsheet."""
    text = str(text)
    if text.startswith(FORMULA_START):
        text = "'" + text
    if any(character in text for character in ';,"\r\n'):
        text = '"' + text.replace('"', '""') + '"'
    return text


def header(sensors, step, minmax, texts, separator):
    """First line of a CSV file: columns() quoted (cell())."""
    return separator.join(cell(column) for column in columns(sensors, step, minmax, texts))


def columns(sensors, step, minmax, texts):
    """Names of the columns: the date, then each sensor's, with their unit."""
    names = [texts("export.date_column")]
    for sensor in sensors:
        name = sensor["label"] + (" (" + sensor["unit"] + ")" if sensor["unit"] else "")
        if value_columns(sensor, step, minmax) == 3:
            names += [texts("export.column_average", sensor=name), texts("export.column_min", sensor=name),
                        texts("export.column_max", sensor=name)]
        elif sensor["cumulative"] and step != MINUTE:  # the total at the end of the period, not an average
            names.append(texts("export.column_total", sensor=name))
        else:
            names.append(name)
    return names


def file_name(texts, sensors, first_day, last_day, extension="csv"):
    """Name of the file: "weather_2026-11-01_2026-11-30.csv", with the sensor's name when there is one."""
    prefix = re.sub(r"[^A-Za-z0-9_-]", "", texts("export.file_name")) or "weather"
    if len(sensors) == 1:
        prefix += "_" + re.sub(r"[^A-Za-z0-9_-]", "", sensors[0]["name"])
    return "%s_%s_%s.%s" % (prefix, first_day, last_day, extension)
