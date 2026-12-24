#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Home page: the latest value of each sensor as a tile with its 24 h thumbnail, in groups (sensors.home_group,
migration 008), and the latest picture of each camera.

Kept light for the Raspberry Pis: one process, a few indexed queries, CSS and JavaScript written into the page
(html/home.css, html/home.js: no link to create in the web root, no extra request). The pictures load first; the
thumbnails then come in one request (thumbnails.json) for the tiles shown, drawn by the server as graph.svg's.
Each visitor may reorder, fold or hide groups, tiles and photos, choose the size of each photo, move tiles and photos
to other groups and create their own groups (e.g. "Favourites"): kept in their browser (localStorage), never sent
to the server. Order, folding and hiding are CSS rules written before the first paint (BOOT_SCRIPT); moves and
groups are done by html/home.js at the end of the page, the blocks hidden until then.
Texts in the visitor's language (cookie, chosen in the customisation), else the site's (i18n.py).
"""

import calendar
from html import escape as escape_html  # not "import html": a common name for the page's text
import logging
import os
import re
import sys
import time
import traceback
import urllib.parse

import chart
import db_module
import i18n

HOME = db_module.get_home()
logging.basicConfig(
    filename=HOME + "/susanoo-web.log",  # = "/home/web/susanoo-web.log"
    level=logging.DEBUG,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("index.html.py")

# Files written into the page, next to this script (its real directory: the web root holds a link to it)
PAGES_FOLDER = os.path.dirname(os.path.realpath(__file__))
# Values older than this are listed with their time; sensors without a value since RECENT_SECONDS: "—"
STALE_SECONDS = 3600
RECENT_SECONDS = 2 * 86400
# Priorities (sensors.priority): above MAJOR in bold, below MINOR in grey (a group whose sensors are all below
# it is folded until the visitor opens it); HIDDEN or less: recorded, not listed (e.g. cameras)
MAJOR, MINOR, HIDDEN = 70, 35, 10
# Groups (sensors.home_group) named in the page's language (groups.<key> of the catalogues); other keys are shown as
# they are
GROUP_KEYS = ("outdoor", "sun", "wind", "rain", "technical")
UNGROUPED = "_sensors"  # key of the group of the sensors without one ("_": never a key of the database)
PHOTOS = "_photos"
# A picture's name holds its time, in UTC when marked "Z": tilleul_2026-12-06Z14-45-08.jpg
PICTURE_TIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})(.)(\d{2})-(\d{2})")

# Saved choices of the visitor, as CSS rules, before the page is drawn (see html/home.js, which uses it after)
BOOT_SCRIPT = r"""(function () {
    var KEY = "susanoo.home.v1";
    function load() {
        // The saved choices; a field of the wrong shape (another version, a manual edit) is ignored, not the page
        var prefs;
        try {
            prefs = JSON.parse(localStorage.getItem(KEY));
        } catch (error) {
            prefs = null;
        }
        if (!prefs || typeof prefs !== "object" || Array.isArray(prefs)) {
            return {};
        }
        ["blocks", "hidden", "groups"].forEach(function (name) {
            if (!Array.isArray(prefs[name])) {
                delete prefs[name];
            }
        });
        ["tiles", "folded", "moved", "photoSizes"].forEach(function (name) {
            if (!prefs[name] || typeof prefs[name] !== "object" || Array.isArray(prefs[name])) {
                delete prefs[name];
            }
        });
        Object.keys(prefs.tiles || {}).forEach(function (block) {
            if (!Array.isArray(prefs.tiles[block])) {
                delete prefs.tiles[block];
            }
        });
        return prefs;
    }
    function quote(value) {
        return '"' + String(value).replace(/[\\"]/g, "\\$&").replace(/[\r\n]/g, " ") + '"';
    }
    function css(prefs) {
        var rules = [];
        (prefs.blocks || []).forEach(function (key, index) {
            rules.push(".block[data-block=" + quote(key) + "]{order:" + index + "}");
        });
        var tiles = prefs.tiles || {};
        Object.keys(tiles).forEach(function (block) {  // tiles and photos
            (tiles[block] || []).forEach(function (name, index) {
                rules.push("[data-sensor=" + quote(name) + "]{order:" + index + "}");
            });
        });
        (prefs.hidden || []).forEach(function (name) {  // tiles and photos
            var item = "[data-sensor=" + quote(name) + "]";
            rules.push(item + "{display:none}", ".editing " + item + "{display:block;opacity:.45}");
        });
        // Size of the photos: of all (default medium, html/home.css), then of each one; each grows to fill its row,
        // up to its size's largest width
        var sizes = {small: "1 1 10em;max-width:14em", medium: "1 1 22em;max-width:30em",
                     large: "1 1 34em;max-width:48em", full: "1 1 100%;max-width:none"};
        if (sizes[prefs.photoSize]) {
            rules.push(".photo{flex:" + sizes[prefs.photoSize] + "}");
        }
        var photoSizes = prefs.photoSizes || {};
        Object.keys(photoSizes).forEach(function (name) {
            if (sizes[photoSizes[name]]) {
                rules.push(".photo[data-sensor=" + quote(name) + "]{flex:" + sizes[photoSizes[name]] + "}");
            }
        });
        var folded = prefs.folded || {};
        Object.keys(folded).forEach(function (key) {
            var block = ".block[data-block=" + quote(key) + "]";
            rules.push(block + " .content{display:" + (folded[key] ? "none" : "block") + "}",
                       block + ' h2 .toggle::before{content:"' + (folded[key] ? "▸" : "▾") + ' "}');
        });
        return rules.join("\n");
    }
    var prefs = load();
    var style = document.createElement("style");
    style.textContent = css(prefs);
    document.head.appendChild(style);
    if (Object.keys(prefs.moved || {}).length || (prefs.groups || []).length) {
        // Tiles moved or groups of the visitor: put in place by html/home.js, at the end of the page
        var root = document.documentElement;
        root.classList.add("arranging");
        setTimeout(function () {
            root.classList.remove("arranging");
        }, 1000);
    }
    window.susanooHome = {KEY: KEY, load: load, css: css, style: style};
})();"""


def page_file(name):
    """Text of a file of the page (html/home.css...), "" if missing (the page still works, plainer)."""
    try:
        with open(os.path.join(PAGES_FOLDER, name), encoding="utf-8") as source:
            return source.read()
    except OSError:
        log.warning("%s missing", name)
        return ""


def optional_rows(curs, sql, params=()):
    """Rows of a query on a column of a migration, [] on a database without it (e.g. a station updated by 'git
    pull' only): the page is then shown as without that setting."""
    try:
        curs.execute(sql, params)
        return curs.fetchall()
    except Exception as error:
        if (getattr(error, "args", None) or (None,))[0] not in chart.MISSING_SCHEMA_ERRORS:
            raise
        log.warning("Home page without a setting, migration not applied? %s", error)
        return []


def format_value(value, decimals, unit, direction, texts):
    """HTML of a value with the sensor's decimals and unit, a direction as a compass point."""
    if value is None:
        return "—"
    if direction:
        return escape_html(texts.direction(value))
    try:
        if decimals is not None:
            text = "%.*f" % (max(0, min(int(decimals), 6)), value)
        else:  # no setting: up to 6 decimals, without trailing zeros nor exponent
            text = ("%.6f" % value).rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        text = escape_html(str(value))
    return text + ('<span class="unit"> ' + escape_html(unit) + '</span>' if unit else "")


def local_time(epoch, now, texts):
    """'15:40' today, else e.g. '5/12 15:40' (patterns of the catalogue: the server's locale may be another)."""
    if time.strftime("%Y%m%d", time.localtime(epoch)) == time.strftime("%Y%m%d", time.localtime(now)):
        return texts.local("time", epoch)
    return texts("home.date_time", date=texts.local("date", epoch), time=texts.local("time", epoch))


def picture_time(path, now, texts):
    """Local time of a picture from its name, "" if it has none."""
    found = PICTURE_TIME.search(path or "")
    if not found:
        return ""
    year, month, day, separator, hour, minute = found.groups()
    fields = (int(year), int(month), int(day), int(hour), int(minute), 0)
    try:
        if separator == "Z":
            return local_time(calendar.timegm(fields + (0, 0, 0)), now, texts)
        return local_time(time.mktime(fields + (0, 0, -1)), now, texts)
    except (OverflowError, ValueError):
        return ""


def tile_html(sensor, last, directions, end, now, texts):
    name, priority = sensor["name"], sensor["priority"]
    classes = ["tile", "major" if priority > MAJOR else "minor" if priority < MINOR else ""]
    when, title, value_html = "", "", "—"
    if last is None:
        classes.append("empty")
        when = texts("home.no_recent_value")
    else:
        epoch, value = last
        value_html = format_value(value, sensor["decimals"], sensor["unit"], name in directions, texts)
        title = texts("home.measured_at", date=texts.local("date_year", epoch), time=texts.local("time_seconds", epoch))
        if now - epoch > STALE_SECONDS:
            when = local_time(epoch, now, texts)
    href = ("html/graph.html?sensor=" + urllib.parse.quote(name) if GRAPH_PAGE_AVAILABLE else
            "graph.svg?sensor=" + urllib.parse.quote(name) + "&maxepoch=" + str(end) + "&width=980")
    return ('<div class="' + " ".join(c for c in classes if c) + '" data-sensor="' + escape_html(name) + '">'
            '<a class="tile-link" href="' + escape_html(href) + '"' +
            (' title="' + escape_html(title) + '"' if title else "") + '>'
            '<span class="label">' + escape_html(sensor["label"]) + '</span>'
            '<span class="value">' + value_html + '</span>' +
            ('<span class="when">' + escape_html(when) + '</span>' if when else "") +
            ('<span class="spark"></span>' if last is not None else "") +
            '</a></div>')


def photo_html(camera, now, texts):
    label, path = camera["label"], camera["path"]
    if not path:
        # No picture recorded yet (e.g. a new camera, or a remote one before its first copy)
        return ('<figure class="photo" data-sensor="' + escape_html(camera["name"]) + '">'
                '<div class="none">' + escape_html(texts("home.no_photo_yet")) + '</div><figcaption>' +
                escape_html(label) + '</figcaption></figure>')
    # Camera folder = first path component (sensor names are VARBINARY(8) and may be truncated). The labels and
    # paths may come from a remote station's database: escaped
    folder = path.split("/")[0]
    taken = picture_time(path, now, texts)
    return ('<figure class="photo" data-sensor="' + escape_html(camera["name"]) + '"><a href="html/capture.html?' +
            escape_html(urllib.parse.urlencode({"s": folder}, quote_via=urllib.parse.quote_plus)) + '">'
            # lazy: not loaded while hidden or in a folded group (the visitor's choices); at once when shown
            '<img class="loading" fetchpriority="high" loading="lazy" src="captures/' +
            escape_html(urllib.parse.quote(path)) +
            '" width="4" height="3" alt="' + escape_html(label) + '"></a>'
            '<figcaption>' + escape_html(label) + (" · " + escape_html(taken) if taken else "") +
            '</figcaption></figure>')


def block_html(key, label, content, folded, count=None):
    return ('<section class="block' + (" collapsed" if folded else "") + '" data-block="' + escape_html(key) +
            '"' + (' data-folded="1"' if folded else "") + '>'
            '<h2><button type="button" class="toggle" aria-expanded="' + ("false" if folded else "true") + '">' +
            escape_html(label) + '</button>' +
            ('<span class="count">' + str(count) + '</span>' if count is not None else "") +
            '</h2><div class="content">' + content + '</div></section>')


def read_station(curs, now):
    """(sensors listed, cameras, {name: (epoch, value)}, directions, {name: group}) from the database."""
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
        (int(now - RECENT_SECONDS),))
    last_values = {sensor.decode("utf-8"): (epoch, measure) for sensor, epoch, measure in curs.fetchall()}
    curs.execute(
        "SELECT  name, priority, sensor_label, unit, decimals, filepath_data "
        "FROM    sensors"
        "    LEFT JOIN captures ON sensors.name = captures.sensor_name "
        "ORDER BY priority DESC")
    sensors, cameras = [], []
    for name, priority, label, unit, decimals, path in curs.fetchall():
        name = name.decode("ascii")
        if unit == "picture":
            cameras.append({"name": name, "label": label or name, "path": path})
        elif (priority or 0) > HIDDEN:
            sensors.append({"name": name, "priority": priority, "label": label or name, "unit": unit or "",
                            "decimals": decimals})
    # Settings of migrations 005 (graph kind: directions written as compass points) and 008 (groups)
    directions = {row[0].decode("ascii") for row in
                  optional_rows(curs, "SELECT name FROM sensors WHERE graph_kind = %s", (chart.DIRECTION,))}
    groups = {row[0].decode("ascii"): row[1] for row in
              optional_rows(curs, "SELECT name, home_group FROM sensors WHERE home_group IS NOT NULL")}
    return sensors, cameras, last_values, directions, groups


def blocks_html(sensors, cameras, last_values, directions, groups, end, now, texts):
    """The groups of tiles, by the highest priority of their sensors, and the photos after the first one."""
    grouped = {}
    for sensor in sensors:  # by priority
        grouped.setdefault(groups.get(sensor["name"]) or UNGROUPED, []).append(sensor)
    blocks = []
    for key, members in sorted(grouped.items(), key=lambda item: -max(s["priority"] for s in item[1])):
        label = texts("groups.sensors") if key == UNGROUPED else texts("groups." + key) if key in GROUP_KEYS else key
        tiles = "".join(tile_html(s, last_values.get(s["name"]), directions, end, now, texts) for s in members)
        # A key of the database starting as the page's own ones ("_photos", a visitor's "u:..."): kept apart
        block_key = "db" + key if key != UNGROUPED and key.startswith(("_", "u:")) else key
        blocks.append(block_html(block_key, label, '<div class="tiles">' + tiles + '</div>',
                                 max(s["priority"] for s in members) < MINOR, len(members)))
    if cameras:
        photos = block_html(PHOTOS, texts("groups.photos"), '<div class="photos">' +
                            "".join(photo_html(camera, now, texts) for camera in cameras) + '</div>', False)
        blocks.insert(min(1, len(blocks)), photos)
    return "".join(blocks)


def main():
    now = db_module.epoch_now()
    log.info("Start generating index.html")
    texts = i18n.for_request(db_module.get_config)
    body, latest, error = "", None, None
    try:
        conn = db_module.get_conn()
        try:
            sensors, cameras, last_values, directions, groups = read_station(conn.cursor(), now)
        finally:
            conn.close()
        latest = max((epoch for epoch, _ in last_values.values()), default=None)
        body = blocks_html(sensors, cameras, last_values, directions, groups, latest or now, now, texts)
    except Exception as err:
        error = err
        print("Exception: {0}".format(err), file=sys.stderr)
        traceback.print_exc(file=sys.stderr)

    if latest is not None:
        updated = ('<div class="updated' + (" stale" if now - latest > STALE_SECONDS else "") + '">' +
                   escape_html(texts("home.last_reading", date=texts.local("date", latest),
                                     time=texts.local("time", latest))) + '</div>')
    else:
        updated = '<div class="updated stale">' + escape_html(texts("home.no_recent_reading")) + '</div>'
    # Thumbnails in one request (thumbnails.json), or one graph.svg each until its link is in the web root
    thumbnails = "json" if os.path.exists("thumbnails.json") else "svg"
    # For html/home.js: the texts of the customisation, the languages the visitor may choose
    page_texts = {"customise": texts.get("customise"), "language": texts.code, "site_language": texts.site_code,
                  "languages": i18n.languages(), "cookie": i18n.COOKIE}
    title = escape_html(texts.title)
    print("Content-type: text/html; charset=utf-8\n")
    print('<!DOCTYPE html>\n<html lang="' + escape_html(texts.code) + '">\n<head>\n<meta charset="utf-8">\n'
          '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
          '<title>' + title + '</title>\n'
          '<link rel="icon" type="image/svg+xml" href="html/favicon.svg">\n'
          '<style>\n' + page_file("html/home.css") + '</style>\n'
          '<script>\n' + BOOT_SCRIPT + '\n</script>\n'
          # Without JavaScript the groups cannot be opened: all shown
          '<noscript><style>.block.collapsed .content{display:block}</style></noscript>\n</head>\n'
          '<body data-thumbnails="' + thumbnails + '" data-end="' + str(latest or now) + '">\n'
          '<div class="page">\n'
          '<header class="top"><h1>' + title + '</h1>' + updated +
          '<div class="actions"><a class="button" id="refresh" href="index.html">↻ ' +
          escape_html(texts("home.refresh")) + '</a>' +
          ('<a class="button" href="export.html">⬇ ' + escape_html(texts("home.export")) + '</a>'
           if EXPORT_PAGE_AVAILABLE else "") +
          '<button type="button" id="customise" hidden>' + escape_html(texts("home.customise")) +
          '</button></div></header>\n'
          '<div class="edit-bar" id="edit-bar"></div>\n' +
          # The error itself only in the log: it may name the database account and host
          ('<div class="error">' + escape_html(texts("home.database_error")) + '</div>\n' if error else "") +
          '<main id="blocks">' + body + '</main>\n'
          '<footer class="source"><a href="' + SOURCE_CODE + '">' + escape_html(texts("home.source_code")) + '</a>' +
          (' · <a href="html/health.html">' + escape_html(texts("health.title")) + '</a>'
           if HEALTH_PAGE_AVAILABLE else "") +
          '</footer>\n</div>\n'
          '<script>\nwindow.susanooTexts = ' + i18n.script_json(page_texts) + ';\n</script>\n'
          '<script>\n' + page_file("html/home.js") + '\n</script>\n</body>\n</html>')
    log.info("Terminated generating index.html")


# The graph page needs its links in the web root (bin/create_server_pages.sh, re-run after a 'git pull' that adds
# pages): until then, tiles link to the large SVG graph. Paths relative to the server's working directory
GRAPH_PAGE_AVAILABLE = os.path.exists("html/graph.html") and os.path.exists("measures.json")
# Likewise the export page: no link until it is there
EXPORT_PAGE_AVAILABLE = os.path.exists("export.html") and os.path.exists("export.csv")
# Likewise the health page (database, latest measures and pictures, disk, processor)
HEALTH_PAGE_AVAILABLE = os.path.exists("html/health.html") and os.path.exists("health.json")
# This software's repository, linked at the bottom of the page for the visitors who wonder how it is made
SOURCE_CODE = "https://github.com/Thomas-Baeckeroot/susanoo_WeatherStation"

if __name__ == "__main__":
    main()
