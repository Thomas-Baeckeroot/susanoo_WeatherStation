#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stores measures in raw_measures without ever losing one, and without storing a measure twice.

A measure is (epochtimestamp, measure, sensor): the value of a sensor at a second. The collector's own measures, the
copies of a remote station's measures (copy_new_measures()), the WeatherLink records and the replays of the failed
inserts (failed_request.py) all go through store(), which first reads the values already stored at the same seconds
(one range per sensor, read from the index (sensor, epochtimestamp, measure)):
- the same value already stored: not stored again, nothing is lost (e.g. the master copying again measures whose
  marking failed on the remote, an insert replayed when it had in fact succeeded);
- another value already stored at that second (e.g. two runs of the collector in the same second, each reading the
  sensor): not stored in raw_measures (one measure per sensor and second), but kept in CONFLICTS_FILE with the value
  stored, so that nothing is lost;
each logged as an ERROR, one line per batch with the count and a few examples: each reveals something to improve.

The inserts add ON DUPLICATE KEY UPDATE with no change: with the unique key of raw_measures on (sensor,
epochtimestamp) (migration 010), a measure stored meanwhile by another session does not make the whole batch fail;
it is then checked as above, by a locking read that sees it. Any other error (database unreachable, a sensor missing
from sensors and refused by the foreign key) is raised: the caller keeps the measures for later
(failed_request.append_measures()), or leaves them unsynchronised on the remote.

Kept compatible with Python 3.7 (system python3 of the Raspberry Pis).
"""

import collections
import logging
import os
import time

import utils

log = logging.getLogger("measures_store")

# The measures not stored because their second already had another value: kept for a later look, never read here
CONFLICTS_FILE = os.path.join(utils.get_repository(), "conflicting_measures.tsv")
CONFLICTS_HEADER = "logged_at\torigin\tsensor\tepochtimestamp\tlocal_time\tstored\tnew\n"
# Examples of each kind of duplicate in the log line of a batch
EXAMPLES = 3

SELECT_STORED = ("SELECT epochtimestamp, measure FROM raw_measures"
                 " WHERE sensor = %s AND epochtimestamp BETWEEN %s AND %s")
INSERT = ("INSERT INTO raw_measures (epochtimestamp, measure, sensor) VALUES (%s, %s, %s)"
          " ON DUPLICATE KEY UPDATE sensor = sensor")

Stored = collections.namedtuple("Stored", "inserted identical conflicting")


def local_time(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


def stored_values(curs, rows, locking=False):
    """{(sensor, epoch): [values already stored]} for the seconds of `rows` [(epoch, measure, sensor)]. `locking`: the
    values committed by now, also by the sessions that committed after this transaction's first read, whatever the
    isolation of the connection (READ COMMITTED from db_module.get_conn(); under REPEATABLE READ, a plain read shows
    the snapshot of that first read again)."""
    seconds = {}
    for epoch, measure, sensor in rows:
        seconds.setdefault(sensor, set()).add(epoch)
    stored = {}
    for sensor, epochs in seconds.items():
        curs.execute(SELECT_STORED + (" LOCK IN SHARE MODE" if locking else ""), (sensor, min(epochs), max(epochs)))
        for epoch, measure in curs.fetchall():
            if epoch in epochs:
                stored.setdefault((sensor, epoch), []).append(measure)
    return stored


def keep_conflicts(conflicting, origin, path):
    """Appends the measures not stored (epoch, measure, sensor, values stored) to the file `path`."""
    logged_at = local_time(time.time())
    lines = "".join("\t".join((logged_at, origin, sensor, str(epoch), local_time(epoch),
                               " / ".join(str(value) for value in values), str(measure))) + "\n"
                    for (epoch, measure, sensor, values) in conflicting)
    header = CONFLICTS_HEADER if not os.path.exists(path) else ""
    with open(path, "a", encoding="utf-8") as out:
        out.write(header + lines)  # one write: lines of runs appending at the same time are not mixed


def store(curs, rows, origin, conflicts_file=None):
    """Stores `rows` [(epochtimestamp, measure, sensor)] with the cursor `curs`, the caller committing; `origin` names
    their source in the log ("collector", "copy from 192.168.1.169"...). Returns Stored(inserted, identical,
    conflicting). Raises the errors of the database: then nothing must be committed, the caller keeps the measures."""
    path = conflicts_file or CONFLICTS_FILE
    rows = [(int(epoch), measure, sensor if isinstance(sensor, str) else sensor.decode("ascii"))
            for (epoch, measure, sensor) in rows]
    if not rows:
        return Stored(0, 0, 0)
    known = stored_values(curs, rows)
    new, identical, conflicting = [], [], []
    for epoch, measure, sensor in rows:
        values = known.get((sensor, epoch))
        if values is None:
            new.append((epoch, measure, sensor))
            known[(sensor, epoch)] = [measure]  # a second measure of that second in the batch is compared with it
        elif measure in values:
            identical.append((epoch, measure, sensor))
        else:
            conflicting.append((epoch, measure, sensor, list(values)))
    if conflicting:
        keep_conflicts(conflicting, origin, path)  # before the insert: if this fails, nothing is committed
    inserted = 0
    stored_meanwhile = 0
    if new:
        curs.executemany(INSERT, new)
        inserted = curs.rowcount  # each duplicate key left unchanged counts 0
        if inserted < len(new):
            # Only with a unique key: another session stored some of these seconds since stored_values()
            stored_now = stored_values(curs, new, locking=True)
            raced = [(epoch, measure, sensor, stored_now.get((sensor, epoch), [])) for (epoch, measure, sensor) in new
                     if measure not in stored_now.get((sensor, epoch), [])]
            stored_meanwhile = len(new) - inserted - len(raced)
            if raced:
                keep_conflicts(raced, origin, path)
                conflicting += raced
            log.error("{0}: {1} measure(s) stored meanwhile by another session ({2} with another value: kept in {3})"
                      .format(origin, len(new) - inserted, len(raced), path))
    if identical:
        log.error("{0}: {1} measure(s) already stored with the same value, not stored again (e.g. {2})".format(
            origin, len(identical), ", ".join("{0} {1} = {2}".format(sensor, local_time(epoch), measure)
                                              for (epoch, measure, sensor) in identical[:EXAMPLES])))
    if conflicting:
        log.error("{0}: {1} measure(s) of a second already stored with another value, kept in {2} instead (e.g. {3})"
                  .format(origin, len(conflicting), path, ", ".join(
                      "{0} {1}: stored {2}, new {3}".format(sensor, local_time(epoch),
                                                            " / ".join(str(value) for value in values), measure)
                      for (epoch, measure, sensor, values) in conflicting[:EXAMPLES])))
    return Stored(inserted, len(identical) + stored_meanwhile, len(conflicting))


def copy_new_measures(conn_src, conn_dest, sensor, origin, batch_size):
    """Copies a batch of the measures of `sensor` that the remote station (conn_src) has not marked synchronised yet
    into the local database (conn_dest), through store(). Committed locally first, then marked synchronised on the
    remote: if that marking fails, the next run copies them again and store() finds them already stored (an ERROR in
    the log, no duplicate) rather than losing them. Returns (measures read, Stored). Raises the errors of either
    database: then the measures stay unsynchronised on the remote, copied by a next run."""
    curs_src = conn_src.cursor()
    curs_src.execute("SELECT epochtimestamp, measure FROM raw_measures"
                     " WHERE sensor = %s AND synchronised = FALSE ORDER BY epochtimestamp LIMIT %s",
                     (sensor, batch_size))
    rows = curs_src.fetchall()
    stored = store(conn_dest.cursor(), [(epoch, measure, sensor) for (epoch, measure) in rows], origin)
    conn_dest.commit()
    if rows:
        epochs = sorted(set(epoch for (epoch, measure) in rows))
        curs_src.execute("UPDATE raw_measures SET synchronised = TRUE"
                         " WHERE sensor = %s AND epochtimestamp IN (" + ", ".join(["%s"] * len(epochs)) + ")",
                         [sensor] + epochs)
    conn_src.commit()
    return len(rows), stored
