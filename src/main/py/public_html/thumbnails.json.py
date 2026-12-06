#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
24 h thumbnails of several sensors at once, for the home page (one process and one connection instead of one
graph.svg request per sensor: the CPU of a Raspberry Pi is spared):
    thumbnails.json?sensors=temp_ext,pressure[&end=<epoch>][&width=<px>][&height=<px>]
Answers in JSON {"end", "width", "height", "svg": {sensor: "<svg ...>"}}: the same SVG as graph.svg's thumbnails
(chart.sparkline_svg(): colour bands, scale ends, directions), the 24 hours up to `end` (default: now). Unknown
sensors are left out; a sensor that could not be read before the deadline too (the page then shows none).
"""

import json
import logging
import os
import re
import time
import urllib.parse

import chart
import db_module

logging.basicConfig(
    filename=db_module.get_home() + "/susanoo-web.log",
    level=logging.INFO,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("thumbnails.json")

SPAN_SECONDS = 86400
MAX_SENSORS = 60
# Sensor names: VARBINARY(8) on the Raspberry Pis, a few more characters on the master; nothing else is queried
SENSOR_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
# Longest query (s), and time of the whole request: the queries are cut at it (the session's max_statement_time
# lowered as it gets near), the remaining sensors left out (the page shows the others)
MAX_STATEMENT_SECONDS = 20
DEADLINE_SECONDS = 25


def int_parameter(parameters, name, default, low, high):
    try:
        return min(max(int(float(parameters.get(name, [default])[0])), low), high)
    except (ValueError, OverflowError):  # OverflowError: 'inf', '1e999'
        return default


def sensor_names(parameters):
    """The valid, distinct names of the 'sensors' parameter (comma separated), in their order."""
    names = []
    for value in parameters.get("sensors", []):
        for name in value.split(","):
            if SENSOR_NAME.match(name) and name not in names:
                names.append(name)
    return names[:MAX_SENSORS]


def thumbnails(curs, names, end, width, height, deadline):
    """({sensor: SVG} of the known sensors among `names`, number of known sensors). A sensor that cannot be read is
    left out, not the others; those after the deadline too. The session's max_statement_time is
    MAX_STATEMENT_SECONDS at first. Without <title>: the page's tile shows its own (the time of the measure)."""
    if not names:
        return {}, 0
    curs.execute("SELECT name FROM sensors WHERE name IN (" + ", ".join(["%s"] * len(names)) + ")", tuple(names))
    known = {row[0].decode("ascii") for row in curs.fetchall()}
    start = end - SPAN_SECONDS
    step = chart.bucket_step(start, end, width)  # one bucket per pixel column at most
    svgs = {}
    statement_seconds = MAX_STATEMENT_SECONDS
    for name in names:
        if name not in known:
            continue
        remaining = deadline - time.monotonic()
        if remaining < 1:
            log.warning("Deadline reached: %s and the next sensors left out", name)
            break
        try:
            if remaining < statement_seconds - 1:  # no query ends much after the deadline (one SET per second)
                statement_seconds = remaining
                curs.execute("SET SESSION max_statement_time = %s", (round(statement_seconds, 1),))
            settings = chart.graph_settings(curs, name)
            buckets = chart.fetch_buckets(curs, name, start, end, step, deadline=deadline, kind=settings.kind)
        except Exception:  # e.g. a query cut by max_statement_time: the other sensors still get theirs
            log.exception("Thumbnail of %s left out", name)
            continue
        svgs[name] = chart.sparkline_svg(buckets, start, end, step, width, height, **settings._asdict())
    return svgs, len(known)


def main():
    started = time.monotonic()
    parameters = urllib.parse.parse_qs(os.environ.get("QUERY_STRING", ""))
    names = sensor_names(parameters)
    width = int_parameter(parameters, "width", 100, 40, 600)
    height = int_parameter(parameters, "height", 40, 16, 200)
    end = int_parameter(parameters, "end", int(time.time()), 0, 2 ** 31 - 1) + 1
    failed = False
    svgs, known = {}, 0
    try:
        conn = db_module.get_conn()
        try:
            curs = conn.cursor()
            curs.execute("SET SESSION max_statement_time = %s", (MAX_STATEMENT_SECONDS,))
            svgs, known = thumbnails(curs, names, end, width, height, started + DEADLINE_SECONDS)
        finally:
            conn.close()
    except Exception:
        log.exception("Thumbnails of %s failed", names)
        failed = True
    # The URL holds the end of the period, as graph.svg's: cached a while. An error (e.g. the database restarting)
    # or a sensor left out is never cached: the next load of the page must try again (not for an unknown sensor)
    print("Content-Type: application/json; charset=utf-8")
    print("Cache-Control: no-store" if failed or len(svgs) < known else "Cache-Control: max-age=300")
    print()
    print(json.dumps({"end": end - 1, "width": width, "height": height, "svg": svgs}, ensure_ascii=False,
                     separators=(",", ":")))
    log.info("%d of %d sensors, %dx%d, in %.2f s", len(svgs), len(names), width, height, time.monotonic() - started)


if __name__ == '__main__':
    main()
