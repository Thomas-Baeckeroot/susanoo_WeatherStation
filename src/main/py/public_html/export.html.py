#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Export page: the visitor chooses sensors, a period and the values (every measure, or averages over 10 minutes, an
hour or a day, with their minimum and maximum), then downloads them as an Excel or CSV file (export.csv.py):
    export.html[?sensor=temp_ext][&from=2026-11-01][&to=2026-11-30][&step=3600][&minmax=1][&format=csv-comma]
(the graph page's link gives its sensor and period; default: all the sensors, the last 30 days, every measure, an
Excel file).
A form, which works without JavaScript too; html/export.js (written into the page, as html/export.css) adds the
shortcuts of the period and the size of the file, refused beyond what Excel opens (as export.csv.py).
Texts in the visitor's or the site's language (i18n.py).
"""

import datetime
from html import escape as escape_html
import logging
import os
import time
import urllib.parse

import csv_export
import db_module
import i18n

logging.basicConfig(
    filename=db_module.get_home() + "/susanoo-web.log",
    level=logging.INFO,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("export.html")

# Files written into the page, next to this script (its real directory: the web root holds a link to it)
PAGES_FOLDER = os.path.dirname(os.path.realpath(__file__))
DEFAULT_DAYS = 30
# Last measure older than this: the sensor's period is written with its end ("from ... to ...")
RECENT_SECONDS = 2 * 86400
# Shortcuts of the period: the last days up to today ("all": from the first measure of the sensors chosen)
PRESETS = (("7", "graph.spans.604800"), ("30", "graph.spans.2592000"), ("365", "graph.spans.31536000"),
           ("all", "export.all_period"))
UNGROUPED = "_sensors"
# Files (format of export.csv.py), the first one by default: Excel's opens the same whatever the computer's regional
# settings, a CSV file only with its separators (csv_export.CSV_FORMATS)
FORMATS = (("xlsx", "export.format_xlsx"), ("csv-semicolon", "export.format_csv_semicolon"),
           ("csv-comma", "export.format_csv_comma"))


def page_file(name):
    """Text of a file of the page (html/export.css...), "" if missing (the page still works, plainer)."""
    try:
        with open(os.path.join(PAGES_FOLDER, name), encoding="utf-8") as source:
            return source.read()
    except OSError:
        log.warning("%s missing", name)
        return ""


def group_label(key, texts):
    """Name of a group of the home page (sensors.home_group): the catalogue's text of its key, else the key."""
    if key == UNGROUPED:
        return texts("groups.sensors")
    named = texts.get("groups." + key)
    return named if isinstance(named, str) else key


def sensor_html(sensor, span, checked, now, texts):
    first, last, interval = span
    period = (texts("export.since", date=texts.local("date_year", first)) if now - last < RECENT_SECONDS else
              texts("export.between", first=texts.local("date_year", first), last=texts.local("date_year", last)))
    name = sensor["label"] + (" (" + sensor["unit"] + ")" if sensor["unit"] else "")
    return ('<label class="sensor"><input type="checkbox" name="sensor" value="' + escape_html(sensor["name"]) + '"' +
            (" checked" if checked else "") + ' data-interval="' + str(interval) + '" data-first="' +
            csv_export.local_date(first) + '" data-last="' + csv_export.local_date(last) + '"' +
            # One column even with the min and max (csv_export.value_columns()): for the size of the file
            (' data-single="1"' if sensor["direction"] or sensor["cumulative"] else "") + '> ' +
            escape_html(name) + ' <span class="since">' + escape_html(period) + '</span></label>')


def sensors_html(sensors, spans, chosen, now, texts):
    """The sensors with measures, in the groups of the home page ordered by their highest priority."""
    grouped = {}
    for sensor in sensors:  # by priority
        if sensor["name"] in spans:
            grouped.setdefault(sensor["group"] or UNGROUPED, []).append(sensor)
    parts = []
    for key, members in sorted(grouped.items(), key=lambda item: -max(s["priority"] for s in item[1])):
        parts.append('<div class="group"><h2>' + escape_html(group_label(key, texts)) + '</h2>' +
                     "".join(sensor_html(s, spans[s["name"]], not chosen or s["name"] in chosen, now, texts)
                             for s in members) + '</div>')
    return "".join(parts)


def form_html(sensors, spans, parameters, now, texts):
    chosen = set()
    for value in parameters.get("sensor", []):
        chosen.update(name for name in value.split(",") if name in spans)
    today = csv_export.local_date(now)
    default_from = csv_export.local_date(int(time.mktime((datetime.date.today() -
                                                          datetime.timedelta(days=DEFAULT_DAYS - 1)).timetuple())))
    first_day = parameters.get("from", [""])[0]
    last_day = parameters.get("to", [""])[0]
    first_day = first_day if csv_export.local_midnight(first_day) is not None else default_from
    last_day = last_day if csv_export.local_midnight(last_day) is not None else today
    earliest = csv_export.local_date(min(first for first, _, _ in spans.values())) if spans else today
    # Within the days the date inputs accept (min, max: "YYYY-MM-DD", compared as text), else the browser refuses to
    # send the form: the graph page's link may give days before the first measure, or after the station's today (a
    # visitor in another time zone), and the default 30 days start before the first measure of a new station
    last_day = min(max(last_day, earliest), today)
    first_day = min(max(first_day, earliest), last_day)
    step = parameters.get("step", [""])[0]
    step = step if step in [str(s) for s in csv_export.STEPS] else str(csv_export.MINUTE)
    minmax = parameters.get("minmax", [""])[0] in ("1", "on", "true")
    file_format = parameters.get("format", [""])[0]
    file_format = file_format if file_format in dict(FORMATS) else FORMATS[0][0]
    dates = ' min="' + earliest + '" max="' + today + '" required'
    return ('<form id="export" action="export.csv" method="get">\n'
            '<fieldset><legend>' + escape_html(texts("export.sensors")) + '</legend>'
            '<div class="row js-only"><button type="button" data-check="all">' + escape_html(texts("export.all")) +
            '</button><button type="button" data-check="none">' + escape_html(texts("export.none")) + '</button></div>'
            '<div class="groups">' + sensors_html(sensors, spans, chosen, now, texts) + '</div></fieldset>\n'
            '<fieldset><legend>' + escape_html(texts("export.period")) + '</legend><div class="row">'
            '<label>' + escape_html(texts("export.from")) + ' <input type="date" name="from" value="' +
            escape_html(first_day) + '"' + dates + '></label>'
            '<label>' + escape_html(texts("export.to")) + ' <input type="date" name="to" value="' +
            escape_html(last_day) + '"' + dates + '></label>'
            '<span class="row js-only">' +
            "".join('<button type="button" data-days="' + days + '">' + escape_html(texts(text)) + '</button>'
                    for days, text in PRESETS) + '</span></div></fieldset>\n'
            '<fieldset><legend>' + escape_html(texts("export.values")) + '</legend><div class="row">'
            '<select name="step" aria-label="' + escape_html(texts("export.values")) + '">' +
            "".join('<option value="' + str(s) + '"' + (" selected" if str(s) == step else "") + '>' +
                    escape_html(texts("export.steps." + str(s))) + '</option>' for s in csv_export.STEPS) +
            '</select><label><input type="checkbox" name="minmax" value="1"' + (" checked" if minmax else "") + '> ' +
            escape_html(texts("export.minmax")) + '</label></div></fieldset>\n'
            '<fieldset><legend>' + escape_html(texts("export.format")) + '</legend><div class="row">'
            '<select name="format" aria-label="' + escape_html(texts("export.format")) + '">' +
            "".join('<option value="' + value + '"' + (" selected" if value == file_format else "") + '>' +
                    escape_html(texts(text)) + '</option>' for value, text in FORMATS) +
            '</select></div></fieldset>\n'
            '<p id="estimate" class="estimate" aria-live="polite"></p>\n'
            '<button type="submit" class="download">⬇ ' + escape_html(texts("export.download")) + '</button>\n'
            '</form>\n'
            '<p class="note">' + escape_html(texts("export.note")) + '</p>\n')


def main():
    now = int(time.time())
    texts = i18n.for_request(db_module.get_config)
    parameters = urllib.parse.parse_qs(os.environ.get("QUERY_STRING", ""))
    try:
        conn = db_module.get_conn()
        try:
            curs = conn.cursor()
            curs.execute("SET SESSION max_statement_time = %s", (csv_export.MAX_STATEMENT_SECONDS,))
            sensors = csv_export.read_sensors(curs)
            spans = csv_export.read_spans(curs, {sensor["name"] for sensor in sensors})
        finally:
            conn.close()
        body = form_html(sensors, spans, parameters, now, texts)
    except Exception:
        # The error itself only in the log: it may name the database account and host
        log.exception("Export page failed")
        body = '<div class="error">' + escape_html(texts("home.database_error")) + '</div>\n'
    # For html/export.js: the texts of its messages, the language of its numbers
    script_texts = {key: texts("export." + key) for key in
                    ("estimate", "slow", "too_many_rows", "no_sensor", "bad_period", "size_kb", "size_mb")}
    page = {"language": texts.code, "maxRows": csv_export.MAX_ROWS, "today": csv_export.local_date(now),
            "texts": script_texts}
    title = texts("export.title")
    print("Content-Type: text/html; charset=utf-8")
    print("Cache-Control: no-cache")
    print()
    print('<!DOCTYPE html>\n<html lang="' + escape_html(texts.code) + '">\n<head>\n<meta charset="utf-8">\n'
          '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
          '<title>' + escape_html(title + " – " + texts.title) + '</title>\n'
          '<link rel="icon" type="image/svg+xml" href="html/favicon.svg">\n'
          '<style>\n' + page_file("html/export.css") + '</style>\n'
          '<noscript><style>.js-only{display:none}</style></noscript>\n</head>\n<body>\n<div class="page">\n'
          '<header><a class="home" href="index.html">← ' + escape_html(texts("graph.home")) + '</a></header>\n'
          '<div class="card">\n<h1>' + escape_html(title) + '</h1>\n'
          '<p class="intro">' + escape_html(texts("export.intro")) + '</p>\n' + body +
          '</div>\n</div>\n'
          '<script>\nwindow.susanooExport = ' + i18n.script_json(page) + ';\n</script>\n'
          '<script>\n' + page_file("html/export.js") + '\n</script>\n</body>\n</html>')


if __name__ == "__main__":
    main()
