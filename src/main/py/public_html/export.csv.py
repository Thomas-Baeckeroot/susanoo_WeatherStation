#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Measures of chosen sensors as a CSV file, downloaded from the export page (export.html.py):
    export.csv?sensor=temp_ext&sensor=pressure&from=2026-11-01&to=2026-11-30[&step=60|600|3600|86400][&minmax=1]
One line per minute (default: every measure), 10 minutes, hour or local day of [from, to] (local dates, both
included), one column per sensor (three with minmax: average, minimum, maximum), see csv_export.py. Written for the
spreadsheets of the page's language (visitor's or site's, i18n.py): UTF-8 with a BOM (else Excel reads it as
ANSI), ";" between the columns and a decimal comma where the decimal mark is a comma (French, German...), else ","
and a decimal point.

Written as it is read (a year of minutes is ~12 MB): the browser shows the download at once, and a visitor who
cancels it stops the reading (the next write fails). Each export takes one of the slots of the graphs' long reads
(chart.long_read_slot(): the NAS's disks are the index page's too); at most csv_export.MAX_ROWS lines (what Excel
opens). An error
before the first line: a page with the message (CGI scripts of http.server cannot set the HTTP status); after it:
a last line starting with "#".
"""

from html import escape as escape_html
import logging
import os
import sys
import time
import urllib.parse

import chart
import csv_export
import db_module
import i18n

logging.basicConfig(
    filename=db_module.get_home() + "/susanoo-web.log",
    level=logging.INFO,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("export.csv")

# Longest query (s): one sensor over a chunk of days (a week of minutes: below a second on the NAS)
MAX_STATEMENT_SECONDS = 30
# The NAS's CPU is the index page's too: this process (its merging of the sensors' columns) gives way to them
NICENESS = 10


class ExportError(Exception):
    """A request that cannot be answered with a file: its message is shown to the visitor."""


def parse_request(parameters, texts, now):
    """(sensor names, first day, last day, start, end, step, minmax) of the request; ExportError if invalid."""
    names = []
    for value in parameters.get("sensor", []):
        for name in value.split(","):
            if name and name not in names:
                names.append(name)
    if not names:
        raise ExportError(texts("export.no_sensor"))
    first_day = parameters.get("from", [""])[0]
    last_day = parameters.get("to", [""])[0]
    start = csv_export.local_midnight(first_day)
    end = csv_export.local_midnight(last_day, days_after=1)
    if start is None or end is None or not 0 <= start < end or end > now + 2 * csv_export.DAY:
        raise ExportError(texts("export.bad_period"))
    try:
        step = int(parameters.get("step", [csv_export.MINUTE])[0])
    except ValueError:
        step = None
    step = step if step in csv_export.STEPS else csv_export.MINUTE
    minmax = parameters.get("minmax", [""])[0] in ("1", "on", "true")
    return names, first_day, last_day, start, end, step, minmax


def error_page(texts, message):
    """A page with the message (instead of a file) and a link back to the choices, kept by the browser."""
    out = sys.stdout
    out.write("Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n\r\n")
    out.write('<!DOCTYPE html>\n<html lang="' + escape_html(texts.code) + '">\n<head>\n<meta charset="utf-8">\n'
              '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
              '<title>' + escape_html(texts("export.title")) + '</title>\n</head>\n'
              '<body style="font-family: system-ui, sans-serif; margin: 2em; background: lightsteelblue">\n'
              '<p>' + escape_html(message) + '</p>\n'
              '<p><a href="export.html" onclick="history.back(); return false;">← ' +
              escape_html(texts("export.back")) + '</a></p>\n</body>\n</html>\n')
    out.flush()


def export(out, curs, sensors, start, end, step, minmax, texts):
    """Writes the lines of the file (after its header) to the binary stream `out`. Returns (lines, bytes)."""
    separator, decimal = csv_export.dialect(texts)
    lines = size = 0
    for chunk_start, chunk_end, offset in csv_export.chunks(start, end, step):
        chunk = csv_export.chunk_lines(curs, sensors, step, minmax, chunk_start, chunk_end, offset)
        if not chunk:
            continue
        lines += len(chunk)
        if lines > csv_export.MAX_ROWS:  # more than estimated (e.g. a sensor measured more often lately)
            raise ExportError(texts("export.too_many_rows", rows=lines, max=csv_export.MAX_ROWS))
        data = (csv_export.localised(chunk, separator, decimal) + "\r\n").encode("utf-8")
        out.write(data)
        out.flush()
        size += len(data)
    return lines, size


def main():
    started = time.monotonic()
    now = int(time.time())
    texts = i18n.for_request(db_module.get_config)
    parameters = urllib.parse.parse_qs(os.environ.get("QUERY_STRING", ""))
    out = getattr(sys.stdout, "buffer", None) or sys.stdout
    written = False  # the file's headers are sent: an error can only be told in the file
    try:
        names, first_day, last_day, start, end, step, minmax = parse_request(parameters, texts, now)
        conn = db_module.get_conn()
        try:
            curs = conn.cursor()
            curs.execute("SET SESSION max_statement_time = %s", (MAX_STATEMENT_SECONDS,))
            curs.execute("SET SESSION group_concat_max_len = %s", (csv_export.GROUP_CONCAT_BYTES,))
            known = {sensor["name"]: sensor for sensor in csv_export.read_sensors(curs)}
            unknown = [name for name in names if name not in known]
            if unknown:
                raise ExportError(texts("errors.unknown_sensor", name=", ".join(unknown)))
            sensors = [known[name] for name in names]
            spans = csv_export.read_spans(curs, set(names))
            rows = csv_export.estimated_rows(start, end, step, list(spans.values()))
            if rows > csv_export.MAX_ROWS:
                raise ExportError(texts("export.too_many_rows", rows=rows, max=csv_export.MAX_ROWS))
            # Every export: even a month of all the sensors to the minute keeps the NAS busy for seconds
            with chart.long_read_slot(db_module.get_home(), True) as allowed:
                if not allowed:
                    log.warning("%s %d s: busy, long reads already running", names, end - start)
                    raise ExportError(texts("errors.busy"))
                separator, _ = csv_export.dialect(texts)
                out.write(("Content-Type: text/csv; charset=utf-8\r\n"
                           "Content-Disposition: attachment; filename=\"" +
                           csv_export.file_name(texts, sensors, first_day, last_day) + "\"\r\n"
                           "Cache-Control: no-store\r\n"
                           "X-Content-Type-Options: nosniff\r\n\r\n").encode("ascii"))
                # The BOM: Excel reads the file as UTF-8 (else as ANSI: accents garbled)
                out.write(("\ufeff" + csv_export.header(sensors, step, minmax, texts, separator) + "\r\n")
                          .encode("utf-8"))
                out.flush()
                written = True
                lines, size = export(out, curs, sensors, start, end, step, minmax, texts)
        finally:
            conn.close()
        log.info("%s %s to %s by %d s%s: %d lines, %d bytes in %.1f s", ",".join(names), first_day, last_day, step,
                 " with min and max" if minmax else "", lines, size, time.monotonic() - started)
    except (BrokenPipeError, ConnectionResetError) as error:
        # The visitor cancelled the download (or lost the connection): nothing to tell, nobody to tell it to
        log.info("Export of %r left by the client after %.1f s: %r", parameters, time.monotonic() - started, error)
    except Exception as error:
        if isinstance(error, ExportError):
            log.info("Export of %r refused: %s", parameters, error)
            message = str(error)
        else:
            log.exception("Export of %r failed", parameters)
            # MariaDB error 1969: max_statement_time exceeded (pymysql: the code is the first argument)
            timeout = (getattr(error, "args", None) or (None,))[0] == 1969
            # Details in the log only: the error text may hold the DB account, a path... and anyone can read this
            message = texts("errors.too_long") if timeout else texts("errors.server")
        try:
            if written:
                out.write(("# " + texts("export.interrupted") + " (" + message + ")\r\n").encode("utf-8"))
                out.flush()
            else:
                error_page(texts, message)
        except (BrokenPipeError, ConnectionResetError):
            pass


if __name__ == '__main__':
    os.nice(NICENESS)
    main()
