#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import contextlib
import failed_request
import fcntl
import hc_sr04
import public_html.db_module as db_module
import logging
import measures_store
import os
import pathlib
import picture_sync
import pymysql
import sensors_functions as func
import subprocess
import utils
import weatherlink

from time import sleep

logging.basicConfig(
    filename=utils.get_home() + "/susanoo-data.log",  # = /home/pi/susanoo-data.log
    level=logging.DEBUG,
    format='%(asctime)s %(levelname)-8.8s%(name)-14s (%(process)5d) %(message)s')
log = logging.getLogger("periodical_sensor_read…")
CONSOLIDATE_VAL = False


def is_multiple(value, multiple):
    margin = 30  # 30 s is used as default (script should be launched once per minute)
    if (int(value / margin) % (multiple / margin)) == 0:
        return True
    else:
        return False


def consolidate_from_raw(curs, sensor, period):
    #    consolidate_from_raw(curs, "CPU_temp", 900)
    raw_table = "raw_measures_" + sensor
    consolidated_table = "consolidated" + str(period) + "_measures_" + sensor
    log.info("consolidate_from_raw:\n\traw_table = " + raw_table + "\n\tconsolidated_table = " + consolidated_table)

    sql_req = "SELECT MAX(epochtimestamp) FROM " + raw_table + ";"
    curs.execute(sql_req)
    max_epoch_from_raw = curs.fetchall()[0][0]

    sql_req = "SELECT MAX(maxepochtime) FROM " + consolidated_table + ";"
    curs.execute(sql_req)
    max_epoch_from_consolidated = curs.fetchall()[0][0]

    sql_req = "SELECT MIN(epochtimestamp) FROM " + raw_table + ";"
    curs.execute(sql_req)
    min_epoch_from_raw = curs.fetchall()[0][0]

    sql_req = "SELECT MIN(maxepochtime) FROM " + consolidated_table + ";"
    curs.execute(sql_req)
    min_epoch_from_consolidated = curs.fetchall()[0][0]

    # TODO Consolidation from raw values table must be done soon...


SYNC_LOCKS_FOLDER = utils.get_home() + "/.susanoo-sync-locks"
# The pictures of the cameras, local or copied from a remote: in the repository folder, whatever its name
CAPTURES_FOLDER = utils.get_repository() + "/captures"
SYNC_BATCH_SIZE = 3000  # rows copied per remote sensor and per run: catches up a long outage in small steps
SENSOR_PARAMETERS = ("sensor_label", "decimals", "cumulative", "unit", "consolidated")
# Copy of the newest picture alone (a few MB): also covers a remote that stays connected but stops sending
LAST_PICTURE_TIMEOUT_SECONDS = 300


@contextlib.contextmanager
def remote_sync_lock(remote_server, sensor_name, unit):
    """Yields True when this run may synchronise this remote sensor, False while an earlier run is busy with it.

    Held only while the sensor is synchronised. One lock per camera: a long rsync (pictures catching up after
    weeks of outage) only makes the next runs skip that camera. One lock shared by all the value sensors of a
    remote: their queries never run at the same time on it (on a slow Pi, two concurrent ~90 s scans each went
    over the 2 min read timeout, so neither sensor was synchronised any more)."""
    lock_name = remote_server + ("_pictures_" + sensor_name if unit == "picture" else "_values")
    os.makedirs(SYNC_LOCKS_FOLDER, exist_ok=True)
    with open(os.path.join(SYNC_LOCKS_FOLDER, lock_name + ".lock"), "w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
        yield acquired  # released when the file is closed, or by the OS if the process dies


def read_local(sensor_name, function, *args):
    """The value read by function(*args), None (logged as an error) if it fails: one failing sensor (a module or a
    library missing, a bus error...) must not lose the values of the others."""
    try:
        return function(*args)
    except Exception as err:
        log.exception("Sensor '{0}': reading failed ({1})".format(sensor_name, err))
        return None


def copy_values_from_server(sensor_dest, remote_server_src, conn_local_dest):
    (sensor_name, sensor_label_dest, decimals_dest, cumulative_dest, unit_dest,
     consolidated_dest, sensor_type_dest, filepath_last, filepath_data) = sensor_dest
    sensor_name = sensor_name.decode('ascii')
    try:
        conn_remote_src = db_module.get_conn(host=remote_server_src)
        log.debug("\tSuccessfully connected to remote DB at '{0}'".format(remote_server_src))
    except Exception as err:
        log.exception("\tException '{0}' when getting DB connection to '{1}'".format(err, remote_server_src))
        return
    try:
        curs_src = conn_remote_src.cursor()
        # Never wait for a lock held on the remote (backup, migration...): next run will retry.
        # max_statement_time (MariaDB >= 10.1): the remote aborts a query itself before the 300 s read_timeout
        # of get_conn(). Otherwise, as MariaDB only notices a gone client when it sends rows, a long scan would go
        # on after the timeout, while the lock of remote_sync_lock() is released and the next run starts the same
        # scan alongside it. Generous on purpose: without the sync index of migration 002, the scan of a Pi takes
        # minutes (75-90 s seen on grangette, growing with its history), and a lower limit would stop that
        # sensor's synchronisation for good where it used to work, only slowly.
        curs_src.execute("SET SESSION lock_wait_timeout = 10, innodb_lock_wait_timeout = 10,"
                         " max_statement_time = 280")

        # Sensor parameters: the local (dest) values win, as they are the ones displayed here and are curated on
        # the master (e.g. 'Température CPU (centrale)' on the NAS for a Pi's 'temp. CPU', telling the CPUs of
        # the two Pis apart). A remote value only fills a local one that is missing; never a NULL, nor the text
        # 'None' that a Pi has in 'consolidated'.
        curs_src.execute("SELECT " + ", ".join(SENSOR_PARAMETERS) + " FROM sensors WHERE name = %s",
                         (sensor_name,))
        params_src = curs_src.fetchone() or ()  # no row on the remote: its values are still copied below
        params_dest = (sensor_label_dest, decimals_dest, cumulative_dest, unit_dest, consolidated_dest)
        curs_dest = conn_local_dest.cursor()
        for column, value_src, value_dest in zip(SENSOR_PARAMETERS, params_src, params_dest):
            if value_dest in (None, "") and value_src not in (None, "", "None"):
                log.warning("\tSetting missing {0} of '{1}' from '{2}': '{3}'"
                            .format(column, sensor_name, remote_server_src, value_src))
                curs_dest.execute("UPDATE sensors SET " + column + " = %s WHERE name = %s", (value_src, sensor_name))
            elif value_src != value_dest:
                log.debug("\t{0} differs on '{1}': '{2}', kept '{3}'"
                          .format(column, remote_server_src, value_src, value_dest))

        # The measures not synchronised yet: stored here first, then marked on the remote. A failure in between
        # copies them again next run, where measures_store finds them already stored (logged): never lost
        read, stored = measures_store.copy_new_measures(conn_remote_src, conn_local_dest, sensor_name,
                                                        "copy from " + remote_server_src, SYNC_BATCH_SIZE)
        log.info("\t=> {0} measure(s) of '{1}' read from '{2}': {3} stored, {4} already stored, {5} kept apart"
                 " (another value at their second)".format(read, sensor_name, remote_server_src, stored.inserted,
                                                           stored.identical, stored.conflicting))
    except Exception as err:
        log.exception("\tError '{0}' while copying '{1}' from '{2}'".format(err, sensor_name, remote_server_src))
        for conn in (conn_remote_src, conn_local_dest):
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        conn_remote_src.close()  # releases any remote lock even after an error


def create_folders_if_required(destination_file):
    pathlib.Path(os.path.dirname(destination_file)).mkdir(mode=0o755, parents=True, exist_ok=True)
    return


def rsync_pictures_from_server(local_sensor, remote_server_src, conn_local_dest):
    (sensor_name, sensor_label_dest, decimals_dest, cumulative_dest, unit_dest,
     consolidated_dest, sensor_type_dest, filepath_last_local, filepath_data_local) = local_sensor
    sensor_name = sensor_name.decode('ascii')
    log.info("\tpicture sensor '" + sensor_name + "'")
    try:
        conn_remote_src = db_module.get_conn(host=remote_server_src)  # Connect to REMOTE PostgreSQL DB
    except Exception as err:
        log.error("\tException '{0}' when connecting to DB.".format(err))
        return
    try:
        curs_src = conn_remote_src.cursor()
        curs_src.execute("SELECT filepath_last, filepath_data FROM captures WHERE sensor_name = %s", (sensor_name,))
        row = curs_src.fetchone()
    finally:
        conn_remote_src.close()  # not kept open during the copies below, which may take long
    if row is None:
        log.warning("\tNo picture recorded for '{0}' on '{1}': nothing to copy".format(sensor_name, remote_server_src))
        return
    (filepath_last_src, filepath_data_src) = row
    captures_root = CAPTURES_FOLDER
    # From the remote's database: only paths inside the folder of this camera (never '../../.ssh/...', nor another
    # camera's folder), also once symlinks are resolved: checked against the camera folder itself, which may be a
    # link made on this master (e.g. to another volume). filepath_data is shown on the index page.
    if picture_sync.relative_path(sensor_name) is None \
            or picture_sync.picture_of_camera(filepath_last_src, sensor_name) is None \
            or picture_sync.picture_of_camera(filepath_data_src, sensor_name) is None \
            or not picture_sync.inside(captures_root + "/" + sensor_name, filepath_last_src[len(sensor_name) + 1:]):
        log.error("\tRefused picture paths ('{0}', '{1}') of '{2}' on '{3}'".format(
            filepath_last_src, filepath_data_src, sensor_name, remote_server_src))
        return
    # The local paths are None for a camera without any picture here yet (no captures row): no '+'
    log.debug("\t(..._last_src  , ..._data_src  ) = (\t%r,\t%r)", filepath_last_src, filepath_data_src)
    log.debug("\t(..._last_local, ..._data_local) = (\t%r,\t%r)", filepath_last_local, filepath_data_local)

    if filepath_last_src == filepath_last_local:
        log.info(f"\t=> No new picture detected for '{sensor_name}'. rsync not required.")
        return
    # else:  # filepath_last_src != filepath_last_local:
    log.info(f"\tNew picture has been detected. Starting copying from '{remote_server_src}' to local...")
    # rsync over ssh, authenticated by the ssh key of this (master) station's user, as a dedicated account of the
    # remote that can only read its captures folder: see picture_sync.py and bin/create_capture_sync_account.sh.
    # Two runs never copy the same camera at once: see remote_sync_lock()
    settings = picture_sync.remote_settings(utils.get_config(), remote_server_src)

    log.info("\tCopying the newest picture...")
    destination_file = captures_root + "/" + filepath_last_src
    create_folders_if_required(destination_file)
    command = picture_sync.last_picture_command(settings, remote_server_src, filepath_last_src, destination_file)
    def update_local_captures():
        log.info("\tUpdating local db with values from remote...")
        curs_dest = conn_local_dest.cursor()
        # Parameters: the paths come from the remote's DB. A camera new here has no row yet: inserted, else its
        # pictures would be copied at every run but never shown. Checked with a SELECT: the count of rows of
        # an UPDATE leaves out the rows it matched without changing them
        curs_dest.execute("SELECT COUNT(*) FROM captures WHERE sensor_name = %s", (sensor_name,))
        if curs_dest.fetchone()[0]:
            curs_dest.execute("UPDATE captures SET filepath_last = %s, filepath_data = %s WHERE sensor_name = %s",
                              (filepath_last_src, filepath_data_src, sensor_name))
        else:
            curs_dest.execute("INSERT INTO captures (sensor_name, filepath_last, filepath_data) VALUES (%s, %s, %s)",
                              (sensor_name, filepath_last_src, filepath_data_src))
        conn_local_dest.commit()
        log.info("\tLocal db updated with ('" + filepath_last_src + "', '" + filepath_data_src + "').")

    try:
        cp_return_code = subprocess.call(command, timeout=LAST_PICTURE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        # Killed (e.g. weak WiFi, the picture needs more than LAST_PICTURE_TIMEOUT_SECONDS): the copy of the folder
        # below, which only gives up after 60 s without any transfer, still copies the pictures, this one
        # included. Returning here instead would retry the same copy at every run, and never synchronise that
        # camera any more.
        log.error("\tNewest picture not copied within {0} s, command was: {1}".format(LAST_PICTURE_TIMEOUT_SECONDS,
                                                                                     command))
        cp_return_code = None
    log.info("\tCopy of the newest picture terminated with return code " + str(cp_return_code))
    if cp_return_code == 0:
        update_local_captures()
    elif cp_return_code is not None:
        log.info("\tAn error occured, command was: " + str(command))
        # For more details, add verbosity to command with option '-v'; rsync's exit codes: 'man rsync'

    log.info("\tStarting rsync process...")  # if remote remained offline, previous pictures may miss...
    rsync_return_code = subprocess.call(picture_sync.camera_folder_command(
        settings, remote_server_src, sensor_name, captures_root + "/" + sensor_name))
    if rsync_return_code != 0:
        log.error("\trsync returned code '" + str(rsync_return_code) + "' different from success '0'...")
    else:
        log.info("\tLocal and remote folder are successfully synchronised.")
        if cp_return_code != 0:  # the newest picture came with rsync: next runs need not copy it again
            update_local_captures()
        # TODO set new values 'folder_synchronised' in table 'captures'
    return


def main():  # Expected to be called once per minute
    main_call_epoch = utils.epoch_now()
    log.info("Starting ‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾")
    temp = 15  # default value for later calculation of speed of sound
    first_remote = True
    local_camera_name = None
    weatherlink_sensors = []  # read together after the loop: one API call per station

    conn = None
    db_available = False
    try:
        conn = db_module.get_conn()
        db_available = True
        log.info("✓ Database connection successful")
    except Exception as e:
        log.warning(f"✗ Database connection failed: {str(e)}")
        log.info("→ Continuing in fallback mode")
        db_available = False
        # TODO Add a notification sending on critical errors!

    # name   | priority |        sensor_label         | decimals | cumulative | unit | consolidated | sensor_type
    read_sensors_query = \
        "SELECT  name, sensor_label, decimals, cumulative, unit," \
        "        consolidated, sensor_type, filepath_last, filepath_data " \
        "FROM    sensors " \
        "    LEFT JOIN captures ON sensors.name = captures.sensor_name; "

    sensors = []
    curs = None
    if db_available and conn:
        try:
            curs = conn.cursor()
            curs.execute(read_sensors_query)
            log.info("DB query successfully executed.")
            sensors = curs.fetchall()
        except (pymysql.err.OperationalError, pymysql.err.DatabaseError) as e:
            log.error(f"✗ Database Query FAILED: {str(e)}")
        except Exception as e:
            log.error(f"✗ Unexpected error during DB query: {str(e)}")

    else:
        log.warning("Unable to connect to DB to get list of sensors! (no DB)")

    values = []
    # Temperatures first: the speed of sound of a distance sensor comes from them. The query gives no order (by name,
    # 'WaterRes' would come before 'temp_ext')
    for sensor in sorted(sensors, key=lambda row: row[6] != "temperature"):
        (sensor_name, sensor_label, decimals, cumulative, unit,
         consolidated, sensor_type, filepath_last, filepath_data) = sensor
        sensor_name = sensor_name.decode('ascii')

        measure = None
        # Below ifs to be replaced by function blocks and dictionary as described
        # at https://stackoverflow.com/questions/11479816/what-is-the-python-equivalent-for-a-case-switch-statement
        if sensor_type == "ignored":
            log.info("Sensor '" + sensor_name + "' -> -ignoring-")
            # measure = None  # kept as None

        elif sensor_type == "CPU_temp":
            measure = read_local(sensor_name, func.value_cpu_temp)
            # start_cpu_fan = __import__("start_cpu_fan")
            # if measure > 40:
            #     start_cpu_fan.start_cpu_fan()
            # if measure < 20:
            #     start_cpu_fan.stop_cpu_fan()

        elif sensor_type == "temperature":
            measure = read_local(sensor_name, func.value_ext_temperature)
            if measure is not None:
                temp = measure  # for the speed of sound of a distance sensor below

        elif sensor_type == "pressure":
            measure = read_local(sensor_name, func.value_sealevelpressure)

        elif sensor_type == "luminosity":
            measure = read_local(sensor_name, func.value_luminosity)

        elif sensor_type == "distance":
            # The speed of sound from the temperature, read first (15 °C without a temperature sensor)
            measure = read_local(sensor_name, hc_sr04.measure_distance, temp)

        elif sensor_type == "camera":
            local_camera_name = sensor_name

        elif sensor_type.startswith("remote:"):
            # Value of current sensor is hosted by another remote DB.
            # Values that are not "synchronised" here will be copied now.
            if first_remote:
                first_remote = False
                sleep(5)  # give time for very last value of remote sensors to be updated
            remote_server = sensor_type[7:]
            with remote_sync_lock(remote_server, sensor_name, unit) as acquired:
                if not acquired:
                    log.warning("Remote sensor '{0}': another run is synchronising {1} from '{2}', skipped this time"
                                .format(sensor_name, "it" if unit == "picture" else "values", remote_server))
                    continue
                log.info("Remote sensor '{0}' -> reading values from '{1}'...".format(sensor_name, remote_server))
                try:
                    if unit == "picture":
                        rsync_pictures_from_server(sensor, remote_server, conn)
                    else:
                        copy_values_from_server(sensor, remote_server, conn)
                except Exception as err:
                    # An unreachable or failing remote must not abort the run: the other sensors, the local
                    # values and the replay of failed requests below must still be done
                    log.exception("Remote sensor '{0}': error '{1}' while synchronising from '{2}'"
                                  .format(sensor_name, err, remote_server))
                    try:
                        conn.rollback()
                    except Exception:
                        pass

        elif sensor_type.startswith(weatherlink.TYPE_PREFIX):
            # Measure of a Davis station read from the WeatherLink cloud: stored with its record's time below
            weatherlink_sensors.append((sensor_name, decimals, sensor_type))

        else:
            log.info("Sensor '" + sensor_name + "' -> ERROR! Unable to interpret '" + str(sensor_type)
                     + "' as a sensor type! Skipped...")
            # measure = None  # kept as None

        if measure is not None:
            log.info(f"\t=> Sensor '{sensor_name}' -> {measure}")
            values.append((utils.epoch_now(), func.round_value_decimals(measure, decimals), sensor_name))
        elif not sensor_type.startswith(("remote:", weatherlink.TYPE_PREFIX)):
            log.info(f"\t=> Sensor '{sensor_name}' -> No value")

    # end of for-loop on each sensor

    # The remote syncs may have lasted hours (rsync of pictures catching up after an outage): past the server's
    # wait_timeout (8 h by default), the local connection is closed and the inserts, the picture update and the
    # replay below would fail: open a new one (pymysql's ping(reconnect=True) is deprecated).
    if conn is not None:
        try:
            conn.ping(reconnect=False)
        except Exception as err:
            log.warning("Local database connection lost during the remote syncs ({0}): reconnecting".format(err))
            try:
                conn = db_module.get_conn()
                curs = conn.cursor()
            except Exception as err:
                log.warning("Local database connection not restored: {0}".format(err))

    # Add values to database: never lost, kept for later when they cannot be stored now (database unreachable...)
    if values:
        log.info("Measures of this run: {0}".format(values))
        try:
            measures_store.store(curs, values, "collector")
            conn.commit()
        except Exception as err:
            log.exception("Error '{0}' while storing the measures of this run".format(err))
            try:
                conn.rollback()
            except Exception:
                pass
            failed_request.append_measures(values, "collector")
    else:
        log.debug("values = {0}".format(values))
        log.warning("No values to insert into DB!")

    if local_camera_name is not None:
        is_camera_mult = is_multiple(main_call_epoch, 900)  # is True every 900 s / 15 min
        if is_camera_mult:
            log.info("Once every 15 minutes: Capture picture")
            picture_name = func.take_picture(local_camera_name)
            sql_update = \
                "UPDATE captures         " + \
                "SET    filepath_last = '" + picture_name + "' "
            data_limit = 512000  # 500 kiB. Below this value, image is considered without data (mostly black)
            destination_file = CAPTURES_FOLDER + "/" + picture_name
            if pathlib.Path(destination_file).stat().st_size > data_limit:
                sql_update = sql_update + " , filepath_data = '" + picture_name + "' "
            sql_update = sql_update + \
                         "WHERE  sensor_name = '" + local_camera_name + "';"
            # try:
            # log.info(sql_update)  # for debugging...
            result = curs.execute(sql_update)
            # except Exception as err:
            if result == 0:
                sql_insert = \
                    "INSERT INTO captures (sensor_name, filepath_last, filepath_data) " + \
                    "VALUES ('" + local_camera_name + "', '" + picture_name + "', '" + picture_name + "')"
                # log.info(sql_insert)  # for debugging...
                curs.execute(sql_insert)

            log.info("\tUpdated value for camera " + local_camera_name + "; committing...")
            conn.commit()

    failed_request.fix_previously_failed_requests(conn)

    # Stations read from the WeatherLink cloud, last: a slow or unreachable internet (DNS, timeouts) never delays
    # this minute's local measures. Commits its own rows; a failure never stops this run.
    if weatherlink_sensors and conn is not None:
        try:
            weatherlink.collect(conn, weatherlink_sensors, utils.get_config(), utils.epoch_now(), SYNC_LOCKS_FOLDER,
                                keep=failed_request.append_measures)
        except Exception as err:
            log.exception("WeatherLink: error '{0}'".format(err))
            try:
                conn.rollback()
            except Exception:
                pass

    if CONSOLIDATE_VAL:
        for sensor in sensors:
            (sensor_name, decimals, consolidated, sensor_type) = sensor
            period = int(consolidated)
            sql_req = "SELECT MAX(epochtimestamp) FROM raw_measures WHERE sensor = '" + sensor_name + "';"
            curs.execute(sql_req)
            max_epoch_from_raw = curs.fetchall()[0][0]

            sql_req = "SELECT MAX(maxepochtime) FROM consolidated_measures WHERE sensor = '" + sensor_name + "';"
            curs.execute(sql_req)
            max_epoch_from_consolidated = curs.fetchall()[0][0]

            if (max_epoch_from_consolidated is None) or (max_epoch_from_consolidated + period) < max_epoch_from_raw:
                consolidate_from_raw(curs, sensor, period)

    if curs:
        log.debug("Closing DB cursor...")
        curs.close()
    else:
        log.error("No DB cursor to close!")

    if conn:
        log.debug("closing db...")
        conn.close()
    else:
        log.error("No DB connection to close!")

    is_daily_run = is_multiple(main_call_epoch, 86400)  # 60x60x24 s = 1 day
    if is_daily_run:
        log.info("Midnight run: trigger the pictures sorting...")
        # launch_daily_jobs(main_call_epoch)
    else:
        log.debug("(not midnight run)")

    log.info("Terminates ______________________________________________\n")


if __name__ == "__main__":
    main()
