#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Health of the station, for the page html/health.html, in JSON:
    {"status": "passed" | "warning" | "failed",
     "checks": [{"group": "database" | "measures" | "pictures" | "system", "name", "status", "detail"}],
     "page": {"language", "title", "texts": {"format": ..., "health": ...}}}
A check's status: "passed", "warning", "failed", or "info" (a value without a verdict, e.g. the load); the station's
status is the worst of them. Names and details in the visitor's or the site's language (i18n.py).
All the checks in one process, each a short read: the latest measure of each sensor read by the collector (one
index-only query), the newest picture of each camera, the disk of the pictures, the processor's temperature, its load
and the time since the system started. Errors in the log only: anyone can read this page.
"""

import calendar
import json
import logging
import os
import re
import time

import db_module
import i18n

logging.basicConfig(
    filename=db_module.get_home() + "/susanoo-web.log",
    level=logging.INFO,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("health.json")

# A sensor's latest measure, or a camera's newest picture, older than this: failed (the home page writes the time of
# such values, index.html.py's STALE_SECONDS)
STALE_SECONDS = 3600
# Used space of the disk of the pictures: bin/remove-oldest-captures.sh keeps it under 80 % (the oldest pictures
# removed every night); beyond, something else fills it, or the cleanup does not run
DISK_WARNING_PERCENT = 85
DISK_FAILED_PERCENT = 95
# Processor: a Raspberry Pi slows itself down from 80 °C (a 3 B+ softly from 60 °C)
CPU_WARNING_CELSIUS = 70
CPU_FAILED_CELSIUS = 80
THERMAL_ZONE = "/sys/class/thermal/thermal_zone0/temp"
UPTIME = "/proc/uptime"
# In the web root (the server's working directory): a link to the repository's captures/ (create_server_pages.sh)
CAPTURES = "captures"
# A picture's name holds its time, in UTC when marked "Z": tilleul_2026-12-06Z14-45-08.jpg
PICTURE_TIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})(.)(\d{2})-(\d{2})-(\d{2})\.jpg$")
ORDER = {"info": 0, "passed": 0, "warning": 1, "failed": 2}


def check(group, name, status, detail):
    return {"group": group, "name": name, "status": status, "detail": detail}


def age_text(seconds, texts):
    """'45 s', '12 min', '3 h 05', '2 days': how long ago, in the page's language."""
    seconds = max(int(seconds), 0)
    if seconds < 60:
        return texts("health.age_seconds", n=seconds)
    if seconds < 3600:
        return texts("health.age_minutes", n=seconds // 60)
    if seconds < 2 * 86400:
        return texts("health.age_hours", n=seconds // 3600, mm="%02d" % (seconds % 3600 // 60))
    return texts("health.age_days", n=seconds // 86400)


def local_time(epoch, now, texts):
    """'15:40' today, else e.g. '5 Dec 15:40' (as the home page)."""
    if time.strftime("%Y%m%d", time.localtime(epoch)) == time.strftime("%Y%m%d", time.localtime(now)):
        return texts.local("time", epoch)
    return texts("home.date_time", date=texts.local("date", epoch), time=texts.local("time", epoch))


def freshness(group, name, epoch, now, texts, never):
    """A latest measure or picture: passed when more recent than STALE_SECONDS."""
    if epoch is None:
        return check(group, name, "failed", texts(never))
    return check(group, name, "passed" if now - epoch <= STALE_SECONDS else "failed",
                 texts("health.latest", age=age_text(now - epoch, texts), time=local_time(epoch, now, texts)))


def picture_epoch(name):
    """Time of a picture from its name, None if it has none."""
    found = PICTURE_TIME.search(name)
    if not found:
        return None
    year, month, day, separator, hour, minute, second = found.groups()
    fields = (int(year), int(month), int(day), int(hour), int(minute), int(second))
    try:
        if separator == "Z":
            return calendar.timegm(fields + (0, 0, 0))
        return int(time.mktime(fields + (0, 0, -1)))
    except (OverflowError, ValueError):
        return None


def folders(path):
    """Sub-folders, newest name first; Synology's @eaDir and hidden ones left out."""
    return sorted((name for name in os.listdir(path)
                   if name[:1] not in ("@", ".") and os.path.isdir(os.path.join(path, name))), reverse=True)


def newest_picture(camera_folder):
    """Time of the newest picture of a camera (captures/<camera>/<year>/<MM-DD>/), None without one."""
    for year in folders(camera_folder):
        for day in folders(os.path.join(camera_folder, year)):
            times = [epoch for epoch in map(picture_epoch, os.listdir(os.path.join(camera_folder, year, day)))
                     if epoch is not None]
            if times:
                return max(times)
    return None


def station_checks(curs, now, texts):
    """The latest measure of each sensor read by the collector, the newest picture of each camera."""
    # The derived table reads the (sensor, epochtimestamp) index once per sensor ("index for group-by")
    curs.execute("SELECT sensor, MAX(epochtimestamp) FROM raw_measures GROUP BY sensor")
    latest = {sensor.decode("ascii"): epoch for sensor, epoch in curs.fetchall()}
    curs.execute(
        "SELECT  name, sensor_label, unit, sensor_type, filepath_data "
        "FROM    sensors"
        "    LEFT JOIN captures ON sensors.name = captures.sensor_name "
        "ORDER BY priority DESC")
    checks = []
    for name, label, unit, sensor_type, path in curs.fetchall():
        name = name.decode("ascii")
        if sensor_type == "ignored":  # not read: an example of a new station, a sensor removed
            continue
        if unit == "picture":
            # Its folder: the first part of its pictures' paths (a camera of a remote may have another name here)
            folder = os.path.join(CAPTURES, (path or "").split("/")[0] or name)
            try:
                epoch = newest_picture(folder)
            except OSError as error:
                log.warning("Pictures of %s unreadable: %s", name, error)
                epoch = None
            checks.append(freshness("pictures", label or name, epoch, now, texts, "health.no_picture"))
        else:
            checks.append(freshness("measures", label or name, latest.get(name), now, texts, "health.no_measure"))
    return checks


def disk_check(texts):
    """Used space of the disk of the pictures, as 'df' counts it (the space reserved for root left out)."""
    path = CAPTURES if os.path.exists(CAPTURES) else "."
    disk = os.statvfs(path)
    used, available = disk.f_blocks - disk.f_bfree, disk.f_bavail
    percent = int(round(100.0 * used / (used + available))) if used + available else 0
    status = "failed" if percent >= DISK_FAILED_PERCENT else "warning" if percent >= DISK_WARNING_PERCENT else "passed"
    return check("system", texts("health.disk"), status,
                 texts("health.disk_detail", percent=percent,
                       free="%.1f" % (available * disk.f_frsize / 1e9)))


def system_checks(now, texts):
    """The disk of the pictures, the processor's temperature and load, the time since the system started."""
    checks = []
    try:
        checks.append(disk_check(texts))
    except OSError as error:
        log.warning("Disk space unreadable: %s", error)
        checks.append(check("system", texts("health.disk"), "info", texts("health.unavailable")))
    try:
        with open(THERMAL_ZONE) as source:
            celsius = int(source.read().strip()) / 1000.0
        status = ("failed" if celsius >= CPU_FAILED_CELSIUS else
                  "warning" if celsius >= CPU_WARNING_CELSIUS else "passed")
        checks.append(check("system", texts("health.cpu_temperature"), status, "%.1f °C" % celsius))
    except (OSError, ValueError):  # e.g. a NAS without this sensor
        checks.append(check("system", texts("health.cpu_temperature"), "info", texts("health.unavailable")))
    try:
        loads = os.getloadavg()
        checks.append(check("system", texts("health.load"), "info",
                            texts("health.load_detail", loads=" / ".join("%.2f" % load for load in loads),
                                  cores=os.cpu_count() or 1)))
    except OSError:
        pass
    try:
        with open(UPTIME) as source:
            seconds = float(source.read().split()[0])
        checks.append(check("system", texts("health.started"), "info",
                            texts("health.latest", age=age_text(seconds, texts),
                                  time=local_time(now - seconds, now, texts))))
    except (OSError, ValueError, IndexError):
        pass
    return checks


def health(now, texts):
    try:
        conn = db_module.get_conn()
        try:
            station = station_checks(conn.cursor(), now, texts)
        finally:
            conn.close()
        checks = [check("database", texts("health.database"), "passed", texts("health.database_passed"))] + station
    except Exception:
        # Details in the log only: the error text may hold the DB account, its host...
        log.exception("Database unreadable")
        checks = [check("database", texts("health.database"), "failed", texts("health.database_failed"))]
    checks += system_checks(now, texts)
    status = max((c["status"] for c in checks), key=ORDER.get)
    return {"status": "passed" if status == "info" else status, "checks": checks}


def main():
    texts = i18n.for_request(db_module.get_config)
    document = health(db_module.epoch_now(), texts)
    document["page"] = texts.for_page("health")
    print("Content-Type: application/json; charset=utf-8")
    print("Cache-Control: no-cache")
    print()
    print(json.dumps(document, ensure_ascii=False, separators=(",", ":")))


if __name__ == '__main__':
    main()
