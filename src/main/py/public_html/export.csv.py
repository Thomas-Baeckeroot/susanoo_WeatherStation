#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Measures of chosen sensors as a CSV or Excel file, downloaded from the export page (export.html.py):
    export.csv?sensor=temp_ext&sensor=pressure[&from=2026-11-01][&to=2026-11-30][&step=60|600|3600|86400][&minmax=1]
        [&format=xlsx|csv-semicolon|csv-comma]
One line per minute (default: every measure), 10 minutes, hour or local day of [from, to] (local dates, both
included; without "to": up to today, without "from": from the first measure of the sensors, so that a link kept as
a bookmark downloads all their measures, always up to date), one column per sensor (three with minmax: average,
minimum, maximum), see csv_export.py. "xlsx": an Excel file (xlsx.py), read the same whatever the computer's
regional settings. Else a CSV file, UTF-8 with a BOM (else Excel reads it as ANSI): "csv-semicolon", ";" between the
columns and a decimal comma, "csv-comma", "," and a decimal point (csv_export.CSV_FORMATS: a spreadsheet expects the
separators of the computer's regional settings), else those of the page's language (visitor's or site's, i18n.py).

Written as it is read (a year of minutes is ~12 MB): the browser shows the download at once, and a visitor who
cancels it stops the reading (the next write fails), as a download without progress for 1 to 2 minutes (paused).
Each export reads holding one of the slots of the graphs' long reads (chart.long_read_slot(): the NAS's disks are
the index page's too), not while the visitor receives the lines; at most csv_export.MAX_ROWS lines (what Excel
opens). An error before the first line: a page with the message (CGI scripts of http.server cannot set the HTTP
status); after it: a last line telling it (starting with "#" in a CSV file).
"""

import errno
from html import escape as escape_html
import logging
import os
import socket
import struct
import sys
import time
import urllib.parse

import chart
import csv_export
import db_module
import i18n
import xlsx

logging.basicConfig(
    filename=db_module.get_home() + "/susanoo-web.log",
    level=logging.INFO,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("export.csv")

# The NAS's CPU is the index page's too: this process (its merging of the sensors' columns) gives way to them
NICENESS = 10
# Longest wait (s) of a write for room in the visitor's connection. A download without progress (paused, or a visitor
# gone without closing the connection) is given up after once or twice this: a write that sent a part of its bytes
# returns it after this wait, the next one fails after it. Else its export would keep a long-read slot, this process
# and its database connection until the visitor reads again (server3.py makes the connection blocking, without time
# limit, for the CGI scripts). A visitor who reads, however slowly, frees room within seconds
STALL_SECONDS = 60
# The visitor is gone: download cancelled, connection lost or timed out, no progress for STALL_SECONDS
VISITOR_GONE = (BrokenPipeError, ConnectionResetError, TimeoutError, BlockingIOError)
# Bytes kept before they are sent: zipfile writes the Excel file in small parts
BUFFER_BYTES = 65536
# Longest wait (s) for a long-read slot before each chunk (taken by graphs of years or other exports for seconds)
SLOT_WAIT_SECONDS = 60
SLOT_POLL_SECONDS = 1


class ExportError(Exception):
    """A request that cannot be answered with a file: its message is shown to the visitor."""


def parse_request(parameters, texts, now):
    """(sensor names, first day, last day, step, minmax, format) of the request; ExportError if invalid. Days
    "YYYY-MM-DD": the last one today without "to", the first one None without "from" (the first measure: see
    main()). Format: "xlsx", one of csv_export.CSV_FORMATS, else "" (a CSV file in the page's language)."""
    names = []
    for value in parameters.get("sensor", []):
        for name in value.split(","):
            if name and name not in names:
                names.append(name)
    if not names:
        raise ExportError(texts("export.no_sensor"))
    first_day = parameters.get("from", [None])[0]
    last_day = parameters.get("to", [csv_export.local_date(now)])[0]
    period(first_day or last_day, last_day, texts, now)  # checked before reading the database
    try:
        step = int(parameters.get("step", [csv_export.MINUTE])[0])
    except ValueError:
        step = None
    step = step if step in csv_export.STEPS else csv_export.MINUTE
    minmax = parameters.get("minmax", [""])[0] in ("1", "on", "true")
    file_format = parameters.get("format", [""])[0]
    return names, first_day, last_day, step, minmax, file_format


def period(first_day, last_day, texts, now):
    """(start, end) epochs of the local days [first_day, last_day]; ExportError if invalid."""
    start = csv_export.local_midnight(first_day)
    end = csv_export.local_midnight(last_day, days_after=1)
    if start is None or end is None or not 0 <= start < end or end > now + 2 * csv_export.DAY:
        raise ExportError(texts("export.bad_period"))
    return start, end


def limit_stalls(out):
    """A write to the visitor's connection (the socket behind `out`) waits at most STALL_SECONDS for room: it then
    returns the part sent, or nothing (see send()). SO_SNDTIMEO, set through a copy of the file descriptor: an
    option of the socket itself. Nothing for a stream that is not a socket (the tests')."""
    try:
        connection = socket.socket(fileno=os.dup(out.fileno()))
    except (AttributeError, ValueError, OSError):
        return
    with connection:
        # struct timeval: two longs, or two 64-bit integers on a 32-bit system with 64-bit times
        for layout in ("ll", "qq"):
            try:
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack(layout, STALL_SECONDS, 0))
                return
            except OSError:
                pass
    log.warning("Downloads without time limit: SO_SNDTIMEO refused")


def send(out, data):
    """Writes all of `data` (bytes) to `out`; BlockingIOError once a write could send nothing in STALL_SECONDS. In
    the server, `out` has no buffer (PYTHONUNBUFFERED, set by its start script): a write may send only a part."""
    view = memoryview(data)
    while view:
        count = out.write(view)
        if count is None:
            raise BlockingIOError(errno.EAGAIN, "No progress for %d s" % STALL_SECONDS)
        view = view[count:]
    out.flush()


class Download:
    """The file sent to the visitor: bytes kept until BUFFER_BYTES or flush(), then sent whole (send()) and counted.
    Once the visitor is gone, nothing more is sent (the end of an unfinished file, when closed for nobody)."""

    def __init__(self, out):
        self.out = out
        self.parts = []
        self.waiting = self.sent = 0
        self.gone = False

    def write(self, data):
        if not self.gone:
            self.parts.append(bytes(data))
            self.waiting += len(data)
            if self.waiting >= BUFFER_BYTES:
                self.flush()
        return len(data)

    def flush(self):
        if self.gone or not self.parts:
            return
        data = b"".join(self.parts)
        self.parts, self.waiting = [], 0
        try:
            send(self.out, data)
        except VISITOR_GONE:
            self.gone = True
            raise
        self.sent += len(data)


class CsvFile:
    """A CSV file written to a Download, as xlsx.Book: its first line `header` (csv_export.header()), rows(),
    note(), close()."""

    def __init__(self, download, header, separator, decimal):
        self.download, self.separator, self.decimal = download, separator, decimal
        # The BOM: Excel reads the file as UTF-8 (else as ANSI: accents garbled)
        download.write(("\ufeff" + header + "\r\n").encode("utf-8"))

    def rows(self, lines):
        self.download.write((csv_export.localised(lines, self.separator, self.decimal) + "\r\n").encode("utf-8"))

    def note(self, message):
        """A last line starting with "#": why the file stops there."""
        self.download.write(("# " + message + "\r\n").encode("utf-8"))

    def close(self):
        pass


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


def export(book, download, curs, sensors, start, end, step, minmax, texts):
    """Writes the lines of the file (after its header) to `book` (CsvFile, xlsx.Book), sent chunk by chunk.
    Returns their number."""
    lines = 0
    for chunk_start, chunk_end, offset in csv_export.chunks(start, end, step):
        chunk = read_chunk(curs, sensors, step, minmax, chunk_start, chunk_end, offset, texts)
        if not chunk:
            continue
        if lines + len(chunk) > csv_export.MAX_ROWS:  # more than estimated (a sensor measured more often lately)
            if lines < csv_export.MAX_ROWS:  # up to the limit, then the last line telling why
                book.rows(chunk[:csv_export.MAX_ROWS - lines])
                download.flush()
            raise ExportError(texts("export.truncated", max=csv_export.MAX_ROWS))
        lines += len(chunk)
        book.rows(chunk)
        download.flush()
    return lines


def read_chunk(curs, sensors, step, minmax, chunk_start, chunk_end, offset, texts):
    """Lines of a chunk (csv_export.chunk_lines()), read holding one of the long-read slots: only while reading,
    not while the visitor receives them (a visitor reading a few bytes a minute would keep it for hours). Waits
    SLOT_WAIT_SECONDS at most for one, then ExportError."""
    deadline = time.monotonic() + SLOT_WAIT_SECONDS
    while True:
        with chart.long_read_slot(db_module.get_home(), True) as allowed:
            if allowed:
                return csv_export.chunk_lines(curs, sensors, step, minmax, chunk_start, chunk_end, offset)
        if time.monotonic() > deadline:
            raise ExportError(texts("errors.busy"))
        time.sleep(SLOT_POLL_SECONDS)


def main():
    started = time.monotonic()
    now = int(time.time())
    texts = i18n.for_request(db_module.get_config)
    parameters = urllib.parse.parse_qs(os.environ.get("QUERY_STRING", ""))
    out = getattr(sys.stdout, "buffer", None) or sys.stdout
    limit_stalls(out)
    download = Download(out)
    written = False  # the file's headers are sent: an error can only be told in the file
    book = None
    try:
        names, first_day, last_day, step, minmax, file_format = parse_request(parameters, texts, now)
        conn = db_module.get_conn()
        try:
            curs = conn.cursor()
            curs.execute("SET SESSION max_statement_time = %s", (csv_export.MAX_STATEMENT_SECONDS,))
            curs.execute("SET SESSION group_concat_max_len = %s", (csv_export.GROUP_CONCAT_BYTES,))
            mismatch = csv_export.time_zone_mismatch(curs)
            if mismatch:  # lines dated hours off: refused (details in the log, the visitor told of a server error)
                log.error("Exports refused: MariaDB's time zone is not the web server's (%s)", mismatch)
                raise ExportError(texts("errors.server"))
            known = {sensor["name"]: sensor for sensor in csv_export.read_sensors(curs)}
            unknown = [name for name in names if name not in known]
            if unknown:
                raise ExportError(texts("errors.unknown_sensor", name=", ".join(unknown)))
            sensors = [known[name] for name in names]
            spans = csv_export.read_spans(curs, set(names))
            if first_day is None:  # from the first measure of the sensors (none: the last day only, empty)
                firsts = [csv_export.local_date(first) for first, _, _ in spans.values()]
                first_day = min(firsts + [last_day])
            start, end = period(first_day, last_day, texts, now)
            rows = csv_export.estimated_rows(start, end, step, list(spans.values()))
            if rows > csv_export.MAX_ROWS:
                raise ExportError(texts("export.too_many_rows", rows=rows, max=csv_export.MAX_ROWS))
            # Every export reads holding a long-read slot (read_chunk()): even a month of all the sensors to the minute
            # keeps the NAS busy for seconds. All taken: refused at once, with a page rather than a file that waits
            with chart.long_read_slot(db_module.get_home(), True) as allowed:
                if not allowed:
                    log.warning("%s %d s: busy, long reads already running", names, end - start)
                    raise ExportError(texts("errors.busy"))
            # All built before the first byte is sent: an error until then gets a page, not a file holding one
            excel = file_format == "xlsx"
            separator, decimal = csv_export.dialect(texts, file_format)
            columns = csv_export.columns(sensors, step, minmax, texts)
            header = csv_export.header(sensors, step, minmax, texts, separator)
            name = csv_export.file_name(texts, sensors, first_day, last_day, "xlsx" if excel else "csv")
            head = ("Content-Type: " + (xlsx.CONTENT_TYPE if excel else "text/csv; charset=utf-8") + "\r\n"
                    "Content-Disposition: attachment; filename=\"" + name + "\"\r\n"
                    "Cache-Control: no-store\r\n"
                    "X-Content-Type-Options: nosniff\r\n\r\n").encode("ascii")
            written = True
            download.write(head)
            book = (xlsx.Book(download, name.split("_")[0], columns, step == csv_export.DAY) if excel
                    else CsvFile(download, header, separator, decimal))
            download.flush()
            lines = export(book, download, curs, sensors, start, end, step, minmax, texts)
            book.close()
            download.flush()
        finally:
            conn.close()
        log.info("%s %s to %s by %d s%s%s: %d lines, %d bytes in %.1f s", ",".join(names), first_day, last_day,
                 step, " with min and max" if minmax else "", " (xlsx)" if excel else "", lines, download.sent,
                 time.monotonic() - started)
    except VISITOR_GONE as error:
        # The visitor cancelled the download, lost the connection or let it stall: nothing to tell, nobody to tell it to
        log.info("Export of %r left by the client after %.1f s: %r", parameters, time.monotonic() - started, error)
        if book is not None:
            book.close()  # its end written for nobody (download.gone), not when the objects are deleted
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
                # A file cut at the lines Excel opens says so; any other error: the reading could not go on
                line = message if isinstance(error, ExportError) else texts("export.interrupted") + " (" + message + ")"
                if book is not None:
                    book.note(line)
                    book.close()
                download.flush()
            else:
                error_page(texts, message)
        except VISITOR_GONE:
            pass


if __name__ == '__main__':
    os.nice(NICENESS)
    main()
