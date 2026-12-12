# -*- coding: utf-8 -*-
"""
Measures of one sensor over a time range, reduced in SQL to one bucket (average, min, max) per pixel column,
and their rendering as SVG. Shared by graph.svg.py (images) and measures.json.py (data of html/graph.html).

Kept compatible with Python 3.7 (system python3 of the Raspberry Pis) and free of third-party modules.
"""

import collections
import contextlib
import datetime
import fcntl
import logging
import math
import os
import re
import time

import i18n

# Bucket durations, from the measuring period (a minute), that keep buckets on round clock times (all divide a
# day), then whole days. Nothing between 3 h and 1 day: such buckets alternate day and night, and their
# averages would zigzag
NICE_STEPS = (60, 120, 180, 300, 600, 900, 1200, 1800, 3600, 7200, 10800, 86400)
# A line is broken between two buckets further apart than this (and 3 buckets): a sensor or a sync outage
GAP_SECONDS = 600
# Or 3 measures, for a sensor measured less often than its buckets (see measure_interval()), its usual time
# between measures counted from MIN_GAPS gaps and up to MAX_MEASURE_INTERVAL: a few buckets far apart are
# outages, not a slow sensor
MIN_GAPS = 3
MAX_MEASURE_INTERVAL = 3600
# Longer periods are read in chunks: past about a month, MariaDB reads every index entry of the sensor
# ('ref' access) instead of the time range, e.g. 9 s instead of 4.7 s for a year on a Pi 4
CHUNK_SECONDS = 30 * 86400
# Periods read in chunks keep the disks busy for seconds, and anyone on the internet can ask for them (graphs of
# measures.json, files of export.csv): at most this many at once (the index page shares the disks). Further
# requests get an answer at once instead of piling up.
LONG_READS_AT_ONCE = 2
# Buckets of a day or more only use one measure per SAMPLE_SECONDS (about 10 times fewer rows to read):
# enough for daily average, min and max. Measures are taken at any second of their minute; the WeatherLink
# cloud's records are at whole multiples of their interval (5 or 15 min): every other one is kept
SAMPLE_SECONDS = 600

# Series colours: same palette as html/graph.js
LINE_COLOUR = "#1f5fa8"
FILL_COLOUR = "#1f5fa8"
GRID_COLOUR = "#d8dde6"
TEXT_COLOUR = "#4a5262"
# Colours of the background bands, from the database: written into the SVG (and the page's HTML), so only CSS
# colour syntax gets through
COLOUR_PATTERN = re.compile(r"^(#[0-9A-Fa-f]{3,8}|[A-Za-z]{1,30}|(rgb|hsl)a?\([0-9.,% ]{1,40}\))$")
# MariaDB errors of a database without migration 004, 005 or 006 (graph settings): unknown column, unknown table
MISSING_SCHEMA_ERRORS = (1054, 1146)
# Columns of the sensors read by graph_settings(), by migration, newest first: a database without the newest
# ones (e.g. a station updated by 'git pull' only) reads the older ones, None for the others
SETTINGS_COLUMNS = (
    ("006", "s.graph_min_range, s.graph_kind, s.graph_floor, s.graph_ceiling"),
    ("005", "s.graph_min_range, s.graph_kind, NULL, NULL"),
    ("004", "s.graph_min_range, NULL, NULL, NULL"),
)
# Kind of graph (sensors.graph_kind, migration 005) of directions in degrees, clockwise from the north (e.g.
# where the wind comes from): averaged as unit vectors, drawn as dots on a compass scale. None: a line
DIRECTION = "direction"
KINDS = (DIRECTION,)

GraphSettings = collections.namedtuple("GraphSettings", "min_range bands kind floor ceiling")
NO_SETTINGS = GraphSettings(None, (), None, None, None)

log = logging.getLogger("chart")


@contextlib.contextmanager
def long_read_slot(home, needed):
    """Yields True while holding one of the LONG_READS_AT_ONCE slots (when `needed`), False when all are taken.

    The slots are locked files (flock) in the web user's `home`: released when closed, or by the OS if the process
    dies. Without a folder or files for them that the web user can write (e.g. left by another user), reads are
    not limited rather than refused."""
    if not needed:
        yield True
        return
    folder = os.path.join(home, ".cache", "measures-json-slots")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        log.warning("No folder %s: long reads not limited", folder)
        yield True
        return
    for slot in range(LONG_READS_AT_ONCE):
        try:
            lock_file = open(os.path.join(folder, "%d.lock" % slot), "w")
        except OSError as error:
            log.warning("Long reads not limited: %s", error)
            yield True
            return
        with lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            yield True
            return
    yield False


def bucket_step(start, end, points):
    """Duration (s) of a bucket so that [start, end) is drawn with at most about `points` buckets."""
    wanted = (end - start) / float(max(points, 1))
    for step in NICE_STEPS:
        if step >= wanted:
            return step
    return int(math.ceil(wanted / 86400.0)) * 86400


def gap_threshold(step):
    return max(3 * step, GAP_SECONDS)


def sampling(step):
    """Seconds between the measures used for buckets of `step` seconds: None when all are used."""
    return SAMPLE_SECONDS if step >= 86400 else None


class QueryTimeout(Exception):
    """The measures of a period could not be read before the deadline given to fetch_buckets()."""


def fetch_buckets(curs, sensor, start, end, step, deadline=None, kind=None):
    """[(bucket start, average, min, max, count)] of the measures of `sensor` in [start, end), in time order.
    `kind` DIRECTION: [(bucket start, mean direction, same, same, count, steadiness)], see direction_bucket().

    Buckets shorter than a day are aligned on multiples of `step` since the epoch. Buckets of whole days are
    local days, from their local midnight: see LOCAL DAYS below. Empty buckets are absent. Grouping also merges
    the duplicate rows that the remote sync may insert. See CHUNK_SECONDS and sampling().
    `deadline` (a time.monotonic() value): raises QueryTimeout instead of starting a chunk after it. The
    session's max_statement_time only limits each query, and a period of years is hundreds of chunks."""
    sample = sampling(step)
    days = step // 86400 if step % 86400 == 0 else 0
    direction = kind == DIRECTION
    # LOCAL DAYS: the local time of the web server, which runs on the database's host (the station's time
    # zone), summer time included. A night's minimum at 00:30 then belongs to that day, not to the previous one
    # as with UTC days (from 01:00 or 02:00 in France). The UTC offset is added before the division: integer
    # arithmetic only (converting each measure with FROM_UNIXTIME() made a year 25 % slower), with one offset
    # per query: the periods are split where the clocks change.
    # Directions: the mean of their unit vectors (north, east components), the average of degrees being
    # meaningless around the north. Their min and max too: not read
    values = ("AVG(COS(RADIANS(measure))), AVG(SIN(RADIANS(measure))), NULL" if direction
              else "AVG(measure), MIN(measure), MAX(measure)")
    sql = ("SELECT   (epochtimestamp + %s) DIV %s AS bucket, " + values + ","
           "         COUNT(measure)"
           " FROM    raw_measures"
           " WHERE   sensor = %s AND epochtimestamp >= %s AND epochtimestamp < %s"
           # '%%': pymysql formats the query with '%' (the parameters)
           + (" AND epochtimestamp %% " + str(sample) + " < 60" if sample else "") +
           " GROUP BY bucket"
           " ORDER BY bucket")
    # Chunks are whole buckets (UTC ones): only a local day may be split between two queries, merged below
    chunk = max(step, CHUNK_SECONDS // step * step)
    buckets = []
    chunk_start = start
    while chunk_start < end:
        if deadline is not None and time.monotonic() > deadline:
            raise QueryTimeout("%d s of %d s read before the deadline" % (chunk_start - start, end - start))
        chunk_end = min(chunk_start // step * step + chunk, end)
        for part_start, part_end, offset in (utc_offset_ranges(chunk_start, chunk_end) if days
                                             else [(chunk_start, chunk_end, 0)]):
            curs.execute(sql, (offset, step, sensor, part_start, part_end))
            for bucket, average, low, high, count in curs.fetchall():
                if not count:
                    continue
                first = local_midnight(int(bucket) * days) if days else int(bucket) * step
                row = (first, float(average), float(low), None if high is None else float(high), int(count))
                if buckets and buckets[-1][0] == first:
                    row = (merge_vectors if direction else merge_buckets)(buckets.pop(), row)
                buckets.append(row)
        chunk_start = chunk_end
    return [direction_bucket(row) for row in buckets] if direction else buckets


def utc_offset_ranges(start, end):
    """[(from, to, UTC offset in seconds)] covering [start, end), split where the local UTC offset changes."""
    def offset_at(epoch):
        return time.localtime(epoch).tm_gmtoff

    ranges = []
    range_start, offset = start, offset_at(start)
    probe = start  # offset_at(probe) == offset
    while probe < end - 1:
        following = min(probe + 86400, end - 1)  # clocks change at most once a day
        if offset_at(following) == offset:
            probe = following
            continue
        low, high = probe, following  # first second of the new offset: in (low, high]
        while high - low > 1:
            middle = (low + high) // 2
            if offset_at(middle) == offset:
                low = middle
            else:
                high = middle
        ranges.append((range_start, high, offset))
        range_start, offset, probe = high, offset_at(high), high
    ranges.append((range_start, end, offset))
    return ranges


def local_midnight(day):
    """Epoch of the local midnight starting `day`, counted in days since 1970-01-01 (local dates)."""
    date = datetime.date(1970, 1, 1) + datetime.timedelta(days=day)
    return int(time.mktime(date.timetuple()))


def merge_buckets(first, second):
    """One bucket from two parts of it (e.g. a local day read by two queries)."""
    count = first[4] + second[4]
    return (first[0], (first[1] * first[4] + second[1] * second[4]) / count,
            min(first[2], second[2]), max(first[3], second[3]), count)


def merge_vectors(first, second):
    """merge_buckets() of directions still as (start, north, east, None, count): their mean vector."""
    count = first[4] + second[4]
    return (first[0], (first[1] * first[4] + second[1] * second[4]) / count,
            (first[2] * first[4] + second[2] * second[4]) / count, None, count)


def direction_bucket(row):
    """(start, mean direction, same, same, count, steadiness) of a bucket of directions read as the mean of
    their unit vectors (start, north, east, None, count). The direction is that vector's, in [0, 360); its
    length is the steadiness: 1 when all the directions are the same, near 0 when they spread all around (the
    direction then means little). min = max = the direction: the min and max of angles mean nothing, and code
    reading a scale from them stays right."""
    first, north, east, _, count = row
    steadiness = min(math.hypot(north, east), 1.0)
    angle = math.degrees(math.atan2(east, north)) % 360.0 if steadiness > 1e-9 else 0.0
    angle = 0.0 if angle >= 360.0 else angle  # -1e-15 % 360 == 360.0
    return first, angle, angle, angle, count, steadiness


def graph_settings(curs, sensor):
    """GraphSettings(min_range, bands, kind, floor, ceiling) of the graphs of `sensor`, from bin/db_migrations/004
    to 006: min_range, the smallest height of the value scale (None: fitted to the values); bands, the colours
    drawn behind the curve, [(from value or None, to value or None, colour)], from the lowest; kind, None (a line)
    or DIRECTION; floor and ceiling, the values at the bottom and top of the scale (None: fitted to the values),
    see value_range().

    Without these migrations (e.g. a station updated by 'git pull' only), graphs are drawn as before: the settings
    of the missing ones are None; without 004, NO_SETTINGS."""
    rows = error = None
    for migration, columns in SETTINGS_COLUMNS:
        try:
            curs.execute("SELECT    " + columns + ", b.from_value, b.to_value, b.colour"
                         " FROM     sensors s LEFT JOIN graph_colour_bands b ON b.scale = s.graph_colour_scale"
                         " WHERE    s.name = %s"
                         " ORDER BY b.from_value, b.id", (sensor,))
            rows = curs.fetchall()
            break
        except Exception as caught:
            if (getattr(caught, "args", None) or (None,))[0] not in MISSING_SCHEMA_ERRORS:
                raise
            error = caught
    if error is not None:
        log.warning("Graph settings: %s? %s", "migrations after %s not applied" % migration if rows is not None
                    else "migration 004 not applied", error)
    if rows is None:
        return NO_SETTINGS
    first = rows[0] if rows else (None,) * 4
    min_range, kind, floor, ceiling = number_or_none(first[0]), first[1], number_or_none(first[2]), \
        number_or_none(first[3])
    if kind is not None and kind not in KINDS:
        log.warning("Unknown graph kind %r of %s: drawn as a line", kind, sensor)
        kind = None
    if floor is not None and ceiling is not None and floor >= ceiling:
        log.warning("Graph floor %r not below its ceiling %r for %s: both ignored", floor, ceiling, sensor)
        floor = ceiling = None
    bands = []
    for _, _, _, _, lower, upper, colour in rows:
        lower, upper = number_or_none(lower), number_or_none(upper)
        if colour is None:  # LEFT JOIN: no colour scale
            continue
        if not COLOUR_PATTERN.match(colour) or (lower is not None and upper is not None and lower >= upper):
            log.warning("Colour band (%r, %r, %r) of %s ignored", lower, upper, colour, sensor)
            continue
        bands.append((lower, upper, colour))
    return GraphSettings(min_range if min_range and min_range > 0 else None, bands, kind, floor, ceiling)


def number_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def bucket_time(bucket, step, start, end):
    """Time at which a bucket is drawn: its middle, kept inside [start, end] (partial first / last bucket)."""
    return min(max(bucket[0] + step / 2.0, start), end)


def measure_interval(buckets):
    """Usual time between two buckets: the lower median one, at most MAX_MEASURE_INTERVAL; 0 with fewer than
    MIN_GAPS gaps (too few for a usual one: an outage could be it). Above the bucket duration for a sensor
    measured less often than its buckets, e.g. a station read from the cloud every 15 min, in buckets of 2 min."""
    gaps = sorted(second[0] - first[0] for first, second in zip(buckets, buckets[1:]))
    return min(gaps[(len(gaps) - 1) // 2], MAX_MEASURE_INTERVAL) if len(gaps) >= MIN_GAPS else 0


def segments(buckets, step):
    """Splits buckets into runs without gaps, each drawn as one line. A gap: see gap_threshold(), counted in
    measures for a sensor measured less often than its buckets (else its line would be all dots)."""
    runs = []
    previous = None
    threshold = gap_threshold(max(step, measure_interval(buckets)))
    for bucket in buckets:
        if previous is None or bucket[0] - previous[0] > threshold:
            runs.append([])
        runs[-1].append(bucket)
        previous = bucket
    return runs


def nice_ticks(low, high, count=5):
    """About `count` round values covering [low, high]: (ticks, step)."""
    if high <= low:
        low, high = low - 0.5, high + 0.5
    raw = (high - low) / float(max(count, 1))
    magnitude = 10 ** math.floor(math.log10(raw))
    step = magnitude * 10
    for factor in (1, 2, 2.5, 5, 10):
        if factor * magnitude >= raw:
            step = factor * magnitude
            break
    first = int(math.floor(low / step + 1e-9))
    last = int(math.ceil(high / step - 1e-9))
    return [round(k * step, 10) for k in range(first, last + 1)], step


def value_range(buckets, min_range=None, floor=None, ceiling=None):
    """(low, high) of the values of the buckets, from `floor` and to `ceiling` when set (or beyond, to a value
    beyond them), widened to at least `min_range`: upwards from a floor, downwards from a ceiling, else around the
    middle (with both, the scale is fixed). A flat line gets a visible scale, e.g. 0 to 1 for no rain (floor 0)."""
    low = min(bucket[2] for bucket in buckets)
    high = max(bucket[3] for bucket in buckets)
    if floor is not None:
        low = min(low, floor)
    if ceiling is not None:
        high = max(high, ceiling)
    if min_range and high - low < min_range:
        low, high = widened(low, high, min_range, floor, ceiling)
    if high - low < 1e-9:
        low, high = widened(low, high, 2 * max(abs(low) * 0.01, 0.5), floor, ceiling)
    return low, high


def widened(low, high, height, floor, ceiling):
    """[low, high] made `height` high: upwards from a floor, downwards from a ceiling, else around its middle."""
    if floor is not None and ceiling is not None:
        return low, high
    if floor is not None:
        return low, low + height
    if ceiling is not None:
        return high - height, high
    middle = (low + high) / 2.0
    return middle - height / 2.0, middle + height / 2.0


def band_rects(bands, left, width, y, low, high):
    """The colour bands crossing the values [low, high], drawn by y(value) over [left, left + width]."""
    parts = []
    for lower, upper, colour in bands:
        bottom = low if lower is None else max(lower, low)
        top = high if upper is None else min(upper, high)
        if top > bottom:
            parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s"/>'
                         % (left, y(top), width, y(bottom) - y(top), escape(colour)))
    return parts


def step_decimals(step):
    """Decimals that write every multiple of `step` exactly: 5 -> 0, 2.5 -> 1, 0.25 -> 2."""
    text = ("%.10f" % step).rstrip("0")
    return len(text) - text.index(".") - 1


def format_number(value, step):
    text = "%.*f" % (step_decimals(step), value)
    return text[1:] if text.startswith("-") and float(text) == 0 else text


def escape(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def svg_document(width, height, body, title=None):
    title_element = "<title>%s</title>" % escape(title) if title else ""
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d"'
            ' font-family="sans-serif">%s%s</svg>' % (width, height, width, height, title_element, body))


def no_data_svg(width, height, title=None, text=None):
    """An SVG without a graph: the text (e.g. "No measure in this period") on a large one, "—" on a thumbnail."""
    font_size = max(8, min(14, height // 3))
    body = ('<text x="%d" y="%d" text-anchor="middle" dominant-baseline="middle" font-size="%d" fill="%s">'
            '%s</text>' % (width // 2, height // 2, font_size, TEXT_COLOUR,
                           escape(text) if text and width >= 200 else "—"))
    return svg_document(width, height, body, title)


def dot_opacity(bucket):
    """Opacity of the dot of a bucket of directions: paler as they spread out (steadiness, direction_bucket())."""
    return 0.25 + 0.75 * bucket[5]


def sparkline_svg(buckets, start, end, step, width, height, title=None, min_range=None, bands=(), kind=None,
                  floor=None, ceiling=None):
    """Thumbnail of the index page: the average line over a light area, the last value marked, no text.
    min_range, bands, kind, floor and ceiling: see graph_settings(). Over colour bands, the line has no area: it would dull
    them. Directions: dots on a scale from north (bottom) to north (top), dashed lines at E, S and W."""
    if not buckets:
        return no_data_svg(width, height, title)
    if kind == DIRECTION:
        return direction_sparkline_svg(buckets, start, end, step, width, height, title)
    low, high = value_range(buckets, min_range, floor, ceiling)
    pad = 2.0
    span = float(end - start)

    def x(bucket):
        return (bucket_time(bucket, step, start, end) - start) * width / span

    def y(value):
        return pad + (high - value) * (height - 2 * pad) / (high - low)

    # Values at the top and bottom edges, beyond [low, high] by the padding
    edge = pad * (high - low) / (height - 2 * pad)
    parts = band_rects(bands, 0, width, y, low - edge, high + edge)
    if low < 0 < high:
        parts.append('<line x1="0" x2="%d" y1="%.1f" y2="%.1f" stroke="%s" stroke-width="0.8"'
                     ' stroke-dasharray="2,2"/>' % (width, y(0), y(0), GRID_COLOUR))
    for run in segments(buckets, step):
        points = " ".join("%.1f,%.1f" % (x(bucket), y(bucket[1])) for bucket in run)
        if len(run) > 1 and not bands:
            parts.append('<polygon points="%.1f,%d %s %.1f,%d" fill="%s" fill-opacity="0.18"/>'
                         % (x(run[0]), height, points, x(run[-1]), height, FILL_COLOUR))
        parts.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="1.3"'
                     ' stroke-linejoin="round"/>' % (points, LINE_COLOUR))
    last = buckets[-1]
    parts.append('<circle cx="%.1f" cy="%.1f" r="1.8" fill="%s"/>' % (x(last), y(last[1]), LINE_COLOUR))
    return svg_document(width, height, "".join(parts), title)


def direction_sparkline_svg(buckets, start, end, step, width, height, title=None):
    pad = 2.0
    span = float(end - start)

    def x(bucket):
        return (bucket_time(bucket, step, start, end) - start) * width / span

    def y(value):
        return pad + (360.0 - value) * (height - 2 * pad) / 360.0

    parts = ['<line x1="0" x2="%d" y1="%.1f" y2="%.1f" stroke="%s" stroke-width="0.8" stroke-dasharray="2,2"/>'
             % (width, y(value), y(value), GRID_COLOUR) for value in (90, 180, 270)]
    for bucket in buckets[:-1]:
        parts.append('<circle cx="%.1f" cy="%.1f" r="1.2" fill="%s" fill-opacity="%.2f"/>'
                     % (x(bucket), y(bucket[1]), LINE_COLOUR, dot_opacity(bucket)))
    last = buckets[-1]
    parts.append('<circle cx="%.1f" cy="%.1f" r="1.8" fill="%s"/>' % (x(last), y(last[1]), LINE_COLOUR))
    return svg_document(width, height, "".join(parts), title)


def time_ticks(start, end, max_ticks, texts=None):
    """[(epoch, label)] on round local times (hours, then midnights) inside [start, end), written in the language
    of `texts` (i18n.Texts, English by default)."""
    texts = texts or i18n.Texts()
    hour_choices = (1, 2, 3, 6, 12, 24)
    hours = next((h for h in hour_choices if (end - start) / (h * 3600.0) <= max_ticks), None)
    ticks = []
    if hours is not None:
        # Local hours fall on whole UTC hours (time zones of the stations: CET / CEST)
        epoch = start - start % 3600 + 3600
        while epoch < end:
            local = time.localtime(epoch)
            if local.tm_min == 0 and local.tm_hour % hours == 0:
                ticks.append((epoch, texts.local("date" if local.tm_hour == 0 else "hour", epoch)))
            epoch += 3600
        return ticks
    days = int(math.ceil((end - start) / 86400.0 / max_ticks))
    epoch = start - start % 3600 + 3600
    while epoch < end:
        local = time.localtime(epoch)
        if local.tm_hour == 0 and local.tm_min == 0 and local.tm_yday % days == 0:
            ticks.append((epoch, texts.local("date", epoch)))
            epoch += 86400 - 7200  # next local midnight is ~1 day later (DST: 23 or 25 h)
        epoch += 3600
    return ticks


def compass_ticks(plot_height):
    """Values of the scale of directions: every 45° when there is room for their labels (9 labels of 11 px, 20 px
    each), else every 90°."""
    return list(range(0, 361, 45 if plot_height >= 9 * 20 else 90))


def chart_svg(buckets, start, end, step, width, height, unit="", title=None, min_range=None, bands=(), kind=None,
              floor=None, ceiling=None, texts=None):
    """Graph with axes: min-max band, average line, value and time scales (local time), ending on round values.
    min_range, bands, kind, floor and ceiling: see graph_settings(). Directions: one dot per bucket (see dot_opacity()) on a
    compass scale, without band nor unit. Texts in the language of `texts` (i18n.Texts, English by default)."""
    texts = texts or i18n.Texts()
    if not buckets:
        return no_data_svg(width, height, title, texts("graph.no_data"))
    direction = kind == DIRECTION
    left, right, top, bottom = 46, 10, 8, 20
    plot_width, plot_height = width - left - right, height - top - bottom
    if direction:
        y_ticks, bands, unit = compass_ticks(plot_height), (), ""
    else:
        y_ticks, y_step = nice_ticks(*value_range(buckets, min_range, floor, ceiling),
                                     count=max(2, plot_height // 40))
    low, high = y_ticks[0], y_ticks[-1]
    span = float(end - start)

    def x_of(epoch):
        return left + (epoch - start) * plot_width / span

    def x(bucket):
        return x_of(bucket_time(bucket, step, start, end))

    def y(value):
        return top + (high - value) * plot_height / (high - low)

    parts = ['<rect x="%d" y="%d" width="%d" height="%d" fill="#fff"/>' % (left, top, plot_width, plot_height)]
    parts.extend(band_rects(bands, left, plot_width, y, low, high))
    for value in y_ticks:
        parts.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="%s" stroke-width="1"/>'
                     % (left, left + plot_width, y(value), y(value), GRID_COLOUR))
        parts.append('<text x="%d" y="%.1f" text-anchor="end" dominant-baseline="middle" font-size="11"'
                     ' fill="%s">%s</text>' % (left - 4, y(value), TEXT_COLOUR,
                                              escape(texts.compass_point(value)) if direction
                                              else format_number(value, y_step)))
    for epoch, label in time_ticks(start, end, max(2, plot_width // 60), texts):
        parts.append('<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" stroke="%s" stroke-width="1"/>'
                     % (x_of(epoch), x_of(epoch), top, top + plot_height, GRID_COLOUR))
        parts.append('<text x="%.1f" y="%d" text-anchor="middle" font-size="11" fill="%s">%s</text>'
                     % (x_of(epoch), height - 5, TEXT_COLOUR, escape(label)))
    if unit:
        # Bottom left corner, the only place free of value and time labels
        parts.append('<text x="4" y="%d" font-size="11" fill="%s">%s</text>' % (height - 5, TEXT_COLOUR, escape(unit)))
    if direction:
        for bucket in buckets:
            parts.append('<circle cx="%.1f" cy="%.1f" r="2.2" fill="%s" fill-opacity="%.2f"/>'
                         % (x(bucket), y(bucket[1]), LINE_COLOUR, dot_opacity(bucket)))
        return svg_document(width, height, "".join(parts), title)
    for run in segments(buckets, step):
        band = " ".join("%.1f,%.1f" % (x(b), y(b[3])) for b in run) + " " + \
               " ".join("%.1f,%.1f" % (x(b), y(b[2])) for b in reversed(run))
        parts.append('<polygon points="%s" fill="%s" fill-opacity="0.2"/>' % (band, FILL_COLOUR))
        parts.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="1.5" stroke-linejoin="round"/>'
                     % (" ".join("%.1f,%.1f" % (x(b), y(b[1])) for b in run), LINE_COLOUR))
    return svg_document(width, height, "".join(parts), title)
