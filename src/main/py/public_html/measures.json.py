#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Measures of one sensor for the graph page html/graph.html, reduced to one bucket per pixel column:
    measures.json?sensor=temp_ext[&end=<epoch>][&span=<s> | &start=<epoch>][&points=<n>]
Default: the 24 hours up to now, the sensor of highest priority. Answers in JSON:
    {"sensor": {..., "min_range", "bands": [[from, to, colour], ...], "kind", "floor", "ceiling"},
     "sensors": [{...}], "start", "end", "step", "sample", "first", "last": [epoch, value],
     "buckets": [[start of bucket, average, min, max, count]]}
"min_range", "bands", "kind", "floor" and "ceiling" (see chart.graph_settings()): null, [] and null when not
set. Kind "direction": buckets [start of bucket, mean direction, same, same, count, steadiness from 0 to 1]
(chart.direction_bucket()).
or {"error": "..."} (always with HTTP 200: CGI scripts of http.server cannot set the status).
Both with the page's texts in the visitor's or the site's language (i18n.py): "page": {"language", "title", "texts":
{"format": ..., "graph": ...}}, for html/graph.js.
"""

import contextlib
import fcntl
import json
import logging
import os
import time
import urllib.parse

import chart
import db_module
import i18n

logging.basicConfig(
    filename=db_module.get_home() + "/susanoo-web.log",
    level=logging.INFO,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("measures.json")

DEFAULT_PERIOD = 86400
MAX_PERIOD = 20 * 366 * 86400
DEFAULT_POINTS = 800
# Longest query, and longest time to read all the chunks of a period (s): a long period on a cold cache must
# not keep the database busy after the visitor left
MAX_STATEMENT_SECONDS = 30
MAX_READ_SECONDS = 30
# Periods read in chunks (longer than chart.CHUNK_SECONDS) keep the disks busy for seconds, and anyone on the
# internet can ask for them: at most this many at once (the index page shares the disks). Further requests get
# an answer at once instead of piling up.
LONG_READS_AT_ONCE = 2


def int_parameter(parameters, name, default, low, high):
    try:
        return min(max(int(float(parameters.get(name, [default])[0])), low), high)
    except (ValueError, OverflowError):  # OverflowError: 'inf', '1e999'
        return default


@contextlib.contextmanager
def long_read_slot(needed):
    """Yields True while holding one of the LONG_READS_AT_ONCE slots (when `needed`), False when all are taken.

    The slots are locked files (flock): released when closed, or by the OS if the process dies. Without a
    folder or files for them that the web user can write (e.g. left by another user), reads are not limited
    rather than refused."""
    if not needed:
        yield True
        return
    folder = os.path.join(db_module.get_home(), ".cache", "measures-json-slots")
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


def rounded(value, decimals):
    return None if value is None else round(value, decimals)


def answer(document):
    print("Content-Type: application/json; charset=utf-8")
    print("Cache-Control: no-cache")
    print()
    print(json.dumps(document, ensure_ascii=False, separators=(",", ":")))


def measures(parameters, texts):
    now = int(time.time())
    end = int_parameter(parameters, "end", now + 60, 0, 2 ** 31 - 1)
    span = int_parameter(parameters, "span", DEFAULT_PERIOD, 60, MAX_PERIOD)
    start = int_parameter(parameters, "start", end - span, max(0, end - MAX_PERIOD), end - 60)
    points = int_parameter(parameters, "points", DEFAULT_POINTS, 10, 3000)
    step = chart.bucket_step(start, end, points)
    wanted = parameters.get("sensor", [""])[0]

    conn = db_module.get_conn()
    try:
        curs = conn.cursor()
        curs.execute("SET SESSION max_statement_time = %s", (MAX_STATEMENT_SECONDS,))
        curs.execute("SELECT name, sensor_label, unit, decimals, cumulative FROM sensors"
                     " WHERE priority > 10 AND (unit IS NULL OR unit <> 'picture') ORDER BY priority DESC")
        # A label may be NULL (e.g. a remote's sensor before its label is filled): its name is shown instead
        sensors = [{"name": name.decode("ascii"), "label": label or name.decode("ascii"), "unit": unit or "",
                    "decimals": 2 if decimals is None else int(decimals), "cumulative": bool(cumulative)}
                   for name, label, unit, decimals, cumulative in curs.fetchall()]
        sensor = next((s for s in sensors if s["name"] == wanted), None) if wanted else \
            (sensors[0] if sensors else None)
        if sensor is None:
            return {"error": texts("errors.unknown_sensor", name=wanted), "sensors": sensors}
        name = sensor["name"]
        settings = chart.graph_settings(curs, name)
        sensor = dict(sensor, min_range=settings.min_range, bands=[list(band) for band in settings.bands],
                      kind=settings.kind, floor=settings.floor, ceiling=settings.ceiling)
        curs.execute("SELECT MIN(epochtimestamp) FROM raw_measures WHERE sensor = %s", (name,))
        first = curs.fetchone()[0]
        curs.execute("SELECT epochtimestamp, measure FROM raw_measures WHERE sensor = %s"
                     " ORDER BY epochtimestamp DESC LIMIT 1", (name,))
        last = curs.fetchone()
        sql_started = time.monotonic()
        with long_read_slot(end - start > chart.CHUNK_SECONDS) as allowed:
            if not allowed:
                log.warning("%s %d s: busy, %d long reads already running", name, end - start, LONG_READS_AT_ONCE)
                return {"error": texts("errors.busy"), "sensors": sensors}
            buckets = chart.fetch_buckets(curs, name, start, end, step, deadline=sql_started + MAX_READ_SECONDS,
                                          kind=settings.kind)
        sql_seconds = time.monotonic() - sql_started
    finally:
        conn.close()

    decimals = sensor["decimals"] + 1
    log.info("%s %d s / %d s: %d buckets, SQL in %.2f s", name, end - start, step, len(buckets), sql_seconds)
    return {
        "sensor": sensor,
        "sensors": sensors,
        "start": start,
        "end": end,
        "step": step,
        "sample": chart.sampling(step),
        "now": now,
        "first": first,
        "last": [last[0], rounded(last[1], decimals)] if last else None,
        "buckets": [[epoch, rounded(average, decimals), rounded(low, decimals), rounded(high, decimals), count]
                    + [round(steadiness, 2) for steadiness in extra]
                    for epoch, average, low, high, count, *extra in buckets],
    }


def main():
    parameters = urllib.parse.parse_qs(os.environ.get("QUERY_STRING", ""))
    texts = i18n.for_request(db_module.get_config)
    try:
        document = measures(parameters, texts)
    except Exception as error:
        log.exception("measures.json failed for %r", parameters)
        # MariaDB error 1969: max_statement_time exceeded (pymysql: the code is the first argument)
        timeout = isinstance(error, chart.QueryTimeout) or (getattr(error, "args", None) or (None,))[0] == 1969
        # Details in the log only: the error text may hold the DB account, a path... and anyone can read this
        document = {"error": texts("errors.too_long") if timeout else texts("errors.server")}
    document["page"] = texts.for_page("format", "graph")
    answer(document)


if __name__ == '__main__':
    main()
