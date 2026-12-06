#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import cgi
import chart
import db_module
from html import escape as escape_html  # not "import html": this script builds its page in a variable "html"
import locale
import logging
import os
import re
import sys
import time
import traceback
import urllib.parse

# from sensors_functions import iso_timestamp

HOME = db_module.get_home()
logging.basicConfig(
    filename=HOME + "/susanoo-web.log",  # = "/home/web/susanoo-web.log"
    level=logging.DEBUG,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("index.html.py")

METEO_FOLDER = "/home/pi/meteo/"
CAPTURES_FOLDER = METEO_FOLDER + "captures/"
# The graph page needs its links in the web root (bin/create_server_pages.sh, re-run after a 'git pull' that adds
# pages): until then, thumbnails link to the large SVG graph. Paths relative to the server's working directory
GRAPH_PAGE_AVAILABLE = os.path.exists("html/graph.html") and os.path.exists("measures.json")

log.info("Start generating index.html")

form = cgi.FieldStorage()
locale.getdefaultlocale()
print("Content-type: text/html; charset=utf-8\n")

html = """<?xml version="1.0" encoding="UTF-8" ?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="fr" lang="fr" dir="ltr">
<head>
    <title>Centrale météo St Benoît</title>
    <link rel="icon" type="image/svg+xml" href="html/favicon.svg">
    <style>
        /* Spinner shown behind images until they are loaded */
        img.loading {
            background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='9' fill='none' stroke='%23eee' stroke-width='3' stroke-dasharray='42 15'%3E%3CanimateTransform attributeName='transform' type='rotate' from='0 12 12' to='360 12 12' dur='1s' repeatCount='indefinite'/%3E%3C/circle%3E%3C/svg%3E");
            background-repeat: no-repeat;
            background-position: center;
            background-size: 1.5em 1.5em;
        }
    </style>
</head>
<body style="background-color: lightsteelblue;">"""

two_day_ago = str(db_module.epoch_now() - 172800)

try:
    # Connect or Create DB File
    conn = db_module.get_conn()
    curs = conn.cursor()
    # Last value of each sensor: the derived table uses the (sensor, epochtimestamp) index once
    # ("index for group-by"); a correlated MAX() subquery per row took ~45 s on the NAS
    curs.execute(
        "SELECT  raw.sensor, raw.epochtimestamp, raw.measure "
        "FROM    ( SELECT  sensor, MAX(epochtimestamp) AS last_epoch"
        "          FROM    raw_measures"
        "          WHERE   epochtimestamp > %s"
        "          GROUP BY sensor ) AS last"
        "  JOIN  raw_measures AS raw"
        "    ON  raw.sensor = last.sensor AND raw.epochtimestamp = last.last_epoch",
        (int(two_day_ago),))
    values = curs.fetchall()
    last_values = {}
    for value in values:
        (sensor, max_epoch, measure) = value
        last_values[sensor.decode("utf-8")] = (max_epoch, measure)
    # TODO Upper request should be included as LEFT JOIN in below request
    # but when doing so, response took much more time...

    curs.execute(
        "SELECT  name, priority, sensor_label, unit, filepath_data "
        "FROM    sensors"
        "    LEFT JOIN captures ON sensors.name = captures.sensor_name "
        "ORDER BY priority DESC;")
    # SELECT name, priority, sensor_label, unit, epochtimestamp, measure
    # FROM   sensors
    #     LEFT JOIN raw_measures ON sensors.name = raw_measures.sensor
    #     AND epochtimestamp = ( SELECT  MAX(epochtimestamp)  FROM    raw_measures  WHERE   sensor = sensors.name );
    sensors = curs.fetchall()
    # Sensors of directions (migration 005): their value is written as a compass point. Without that migration,
    # values are written as before
    try:
        curs.execute("SELECT name FROM sensors WHERE graph_kind = %s", (chart.DIRECTION,))
        directions = {row[0].decode("ascii") for row in curs.fetchall()}
    except Exception as error:
        if (getattr(error, "args", None) or (None,))[0] not in chart.MISSING_SCHEMA_ERRORS:
            raise
        log.warning("No graph kinds, migration 005 not applied? %s", error)
        directions = set()
    oldest_date = -1
    sensor_list =\
        "<table style=\"border: .15em solid black; border-collapse: collapse; background-color: white;\">\n" \
        "<tr style=\"border: .1em solid black; background-color: silver;\">\n" \
        "\t<th style=\"text-align: center;padding-right: 4em;\">Capteur</th>\n" \
        "\t<th style=\"text-align: center;\">valeur</th>\n" \
        "\t<td style=\"text-align: center;\">date</td>\n" \
        "\t<td></td>\n</tr>"
    camera_row = "<tr><td colspan=\"4\"><table style=\"width: 100%;text-align: center;\"><tr>"
    for sensor in sensors:
        (sensor_name, priority, sensor_label, unit, filepath_data) = sensor
        sensor_name = sensor_name.decode('ascii')

        if unit == "picture" and not filepath_data:
            # No picture recorded yet (e.g. a new camera, or a remote one before its first copy)
            camera_row = camera_row + "<td>" + escape_html(sensor_label or sensor_name) + "<br/>Pas encore de photo</td>"
        elif unit == "picture":  # Below 10, sensors are not displayed in top list (ie: pictures from camera)
            # Camera folder = first path component; sensor names are VARBINARY(8) and may be truncated
            camera = filepath_data.split("/")[0]
            result = urllib.parse.urlencode({"s": camera}, quote_via=urllib.parse.quote_plus)
            # The labels and paths may come from a remote station's database: escaped, and a name without date
            # must not break the whole page
            taken = re.search(r"(\d{4}-\d{2}-\d{2}.\d{2}-\d{2})", filepath_data)
            camera_row = \
                camera_row + \
                "<td><a href=\"/html/capture.html?" + result + \
                "\"><img class=\"loading\" fetchpriority=\"high\" src=\"captures/" + \
                escape_html(urllib.parse.quote(filepath_data)) + \
                "\" width=\"360em\" height=\"270em\" style=\"background-color: lightgray\" /></a><br/>" + \
                escape_html(sensor_label or "") + "<br/>" + (taken.group(1) if taken else "") + "</td>"

        elif priority > 10:
            if priority > 70:
                style_row = ""
                style_value = "font-weight: bold;"
            elif priority < 35:
                style_row = "color: Silver;"
                style_value = ""
            else:
                style_row = ""
                style_value = ""

            sensor_list = sensor_list + "<tr style=\"border: .069em solid lightgray;" + style_row + "\">"
            sensor_list = sensor_list + "\n\t<td style=\"padding-left: 1em;padding-right: 1em;\">" + \
                escape_html(sensor_label or "")
            if sensor_name in last_values:
                (epochdate, value) = last_values[sensor_name]
                if oldest_date < epochdate:
                    oldest_date = epochdate
                # locale.getdefaultlocale()
                date_str = time.strftime('%-d/%m/%Y<br/>%H:%M:%S', time.localtime(epochdate))
                sensor_list =\
                    sensor_list + \
                    "</td>\n\t<td style=\"text-align: center;" + \
                    style_value + "\">" + (chart.format_direction(value) if sensor_name in directions and value is not None else
                                            str(value) + " " + escape_html(unit or "")) + "</td>\n" + \
                    "\t<td style=\"text-align: center;font-size: x-small;\">" + \
                    date_str + \
                    "</td>\n\t<td style=\"text-align: center;\">" + \
                    ("<a href=\"html/graph.html?sensor=" + sensor_name + "\">" if GRAPH_PAGE_AVAILABLE else
                     "<a href=\"graph.svg?sensor=" + sensor_name + "&maxepoch=" + str(oldest_date) + "&width=980\">") + \
                    "<img class=\"loading\" data-src=\"graph.svg?sensor=" + sensor_name + "&maxepoch=" + str(oldest_date) + \
                    "&width=100\" style=\"width:6.25em;height:2.5em; background-color: whitesmoke\" />" + \
                    "</a><td></tr>\n"
            else:
                sensor_list = sensor_list + "</td>\n" \
                              + "<td style=\"text-align: center;padding-left: 1em;padding-right: 2em;" \
                              + style_value + "\">-</td>\n<td style=" \
                              + "\"padding-left: 1em;padding-right: 2em;font-size: x-small;text-align: center;\">-" \
                              + "</td>\n<td style=\"padding-left: 1em;padding-right: 2em;\"><td></tr>\n"

        # end of 'for sensor in sensors:'

    if oldest_date != -1:
        date_str = time.strftime('%A %-d %B - %H:%M', time.localtime(oldest_date))
        date_readings = "Dernier relevé le " + date_str
    else:
        date_readings = "Erreur de lecture de date!"

    sensor_list = \
        sensor_list + \
        "<tr style=\"border: .15em solid black;\">\n\t<td style=\"padding: 1em;\">" + \
        "<form action=\"index.html\" id=\"refresh-form\">" + \
        "<input type=\"submit\" id=\"refresh-button\" style=\"padding: 1.2em; width: 13em;\" value=\"Rafraîchir\" />" + \
        "</form></td>\n\t<td style=\"padding: 1em;\" colspan=\"3\">" + date_readings + "</td></tr>" + camera_row + \
        "</tr></table></td></tr></table>"

    html = html + "<h3>Dernières valeurs:</h3>" + sensor_list

except Exception as err:
    html = html + "<br/>Exception: {0}<br/>".format(err)
    print("Exception: {0}".format(err), file=sys.stderr)
    traceback.print_exc(file=sys.stderr)

# Graphs are slow to generate and would take all the browser's connections: load them after the photos
html = html + """<script>
(function () {
    // Grey out the refresh button while the new page is generated, so the click is visibly acknowledged
    var refreshForm = document.getElementById("refresh-form");
    if (refreshForm) {
        refreshForm.addEventListener("submit", function () {
            var button = document.getElementById("refresh-button");
            setTimeout(function () {  // after the submission has started
                button.disabled = true;
                button.value = "Rafraîchissement…";
            }, 0);
            setTimeout(function () {
                button.disabled = false;
                button.value = "Rafraîchir";
            }, 30000);
        });
    }
})();
(function () {
    function loaded(img) { img.classList.remove("loading"); }
    document.querySelectorAll("img.loading").forEach(function (img) {
        if (img.getAttribute("src") && img.complete) {
            loaded(img);
        } else {
            img.addEventListener("load", function () { loaded(img); });
            img.addEventListener("error", function () { loaded(img); });
        }
    });

    var photos = Array.prototype.filter.call(document.images, function (img) { return !img.dataset.src; });
    var pending = photos.filter(function (img) { return !img.complete; }).length;
    var started = false;
    function loadGraphs() {
        if (started) { return; }
        started = true;
        document.querySelectorAll("img[data-src]").forEach(function (img) { img.src = img.dataset.src; });
    }
    function photoDone() { if (--pending <= 0) { loadGraphs(); } }
    photos.forEach(function (img) {
        if (!img.complete) {
            img.addEventListener("load", photoDone);
            img.addEventListener("error", photoDone);
        }
    });
    if (pending === 0) { loadGraphs(); }
    setTimeout(loadGraphs, 5000);
})();
</script>"""
html = html + "</body></html>"
print(html)
log.info("Terminated generating index.html")
