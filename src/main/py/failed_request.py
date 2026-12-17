#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""What could not be written in the database, kept to be written later: one line per request in request_file.

- Measures (append_measures()): a line "MEASURES <json>", stored again later through measures_store.store(), which
  neither duplicates a measure stored meanwhile (e.g. an insert that had in fact succeeded) nor loses one.
- Any other SQL request (append()): replayed as it is. An insert of the collector of the older format
  ("INSERT INTO raw_measures(epochtimestamp, measure, sensor) VALUES (...),...") is read as measures, stored the same.
fix_previously_failed_requests() takes the first line at each run of the collector; failing again, it is logged as an
ERROR and kept, at the end of the file: never dropped.

Kept compatible with Python 3.7 (system python3 of the Raspberry Pis).
"""
import contextlib
import fcntl
import json
import logging
import os
import re

import measures_store
import utils

# Logging configured by the collector (periodical_sensor_reading.py), which imports this module
log = logging.getLogger("failed_request.py")

# In the repository folder, whatever its name
request_file = os.path.join(utils.get_repository(), "failed_request.sql")

MEASURES_PREFIX = "MEASURES "
# An insert of measures written by the collector before append_measures() existed
LEGACY_INSERT = re.compile(r"\s*INSERT INTO raw_measures\s*\(epochtimestamp, measure, sensor\)\s*VALUES\s*(.+?);?\s*",
                           re.IGNORECASE | re.DOTALL)
LEGACY_ROW = r"\(\s*(-?\d+)\s*,\s*(-?[0-9.]+(?:[eE][-+]?\d+)?|None|NULL)\s*,\s*'([A-Za-z0-9_-]+)'\s*\)"
# The same without groups: the whole list of values must be rows, else the request is replayed as it is
LEGACY_ROW_UNGROUPED = r"\(\s*-?\d+\s*,\s*(?:-?[0-9.]+(?:[eE][-+]?\d+)?|None|NULL)\s*,\s*'[A-Za-z0-9_-]+'\s*\)"
LEGACY_ROWS = re.compile(r"{0}(?:\s*,\s*{0})*".format(LEGACY_ROW_UNGROUPED))


@contextlib.contextmanager
def request_file_lock():
    """Held while reading / rewriting request_file (a few ms, never during an SQL request).
    Collector runs overlap (e.g. one still in a long picture sync while the next minutes' runs go on): without
    it, two runs could extract the same first request (replayed twice), or the rewrite of one run drop a request
    appended by another meanwhile (that measure lost)."""
    with open(request_file + ".lock", "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        yield  # released when the file is closed


def append(request):
    if len(request) == 0:
        log.error("Dropping an empty line that should not have been there!")
        return
    with request_file_lock(), open(request_file, "a") as fappend:
        fappend.write(request + "\n")
    log.debug("Appending request to failed_request.sql: " + request)
    return


def append_measures(rows, origin):
    """Keeps measures [(epochtimestamp, measure, sensor)] that could not be stored, to store them later; `origin` names
    their source (as for measures_store.store())."""
    rows = [[int(epoch), measure, sensor if isinstance(sensor, str) else sensor.decode("ascii")]
            for (epoch, measure, sensor) in rows]
    append(MEASURES_PREFIX + json.dumps({"origin": origin, "rows": rows}))
    log.error("{0}: {1} measure(s) kept in {2} to be stored later".format(origin, len(rows), request_file))


def measures_of(request):
    """(rows, origin) of a kept request that holds measures, None for any other SQL request."""
    if request.startswith(MEASURES_PREFIX):
        kept = json.loads(request[len(MEASURES_PREFIX):])
        return [tuple(row) for row in kept["rows"]], kept["origin"]
    legacy = LEGACY_INSERT.fullmatch(request)
    if legacy and LEGACY_ROWS.fullmatch(legacy.group(1)):
        rows = [(int(epoch), None if measure in ("None", "NULL") else float(measure), sensor)
                for (epoch, measure, sensor) in re.findall(LEGACY_ROW, legacy.group(1))]
        return rows, "collector (older insert)"
    return None


def extract_first():
    with request_file_lock():
        try:
            with open(request_file, 'r') as fin:
                data = fin.read().splitlines(True)
        except FileNotFoundError:
            log.warning("File '" + str(request_file) + "' was not found => no request to extract, returning None.")
            return None
        if len(data) == 0:
            log.debug("No request in file '" + str(request_file) + "', remaining empty and returning None.")
            return None
        with open(request_file, 'w') as fout:
            fout.writelines(data[1:])
        return data[0].rstrip()


def fix_previously_failed_requests(conn):
    request = extract_first()
    if not request:
        return
    log.debug("Tentatively re-executing request: " + request)
    try:
        measures = measures_of(request)
        curs = conn.cursor()
        if measures is None:
            curs.execute(request)
        else:
            rows, origin = measures
            stored = measures_store.store(curs, rows, "replay of " + origin)
            log.info("Kept measures stored: {0}".format(stored))
        curs.close()
        conn.commit()
        log.info("Previously failed request executed with success.")
    except Exception as err:
        log.error("Previously failed request failed again ({0}), kept for later: {1}".format(err, request))
        try:
            conn.rollback()
        except Exception:
            pass
        append(request)
    return
