#!/usr/bin/env bash
# Restores the station's database from a dump of bin/backup.sh (mysqldump_<database>_<date>.sql.gz, or .sql), e.g. on
# a new microSD card once install.sh is done. Run as the data-collector user, from any folder:
#   bin/restore.sh ~/mysqldump_meteo_2026-12-24.sql.gz
# - The dump goes into the database of the config ([DATABASE] Name), whatever the database it was made from (e.g.
#   'meteo' of an older station, 'weather_station' of a new one): its tables replace this database's ones.
# - No measure is lost: the measures already in this database (e.g. those of the new installation) are set aside
#   first (table restore_kept_<date>), then added back unless the dump has a measure of their sensor at the same
#   second; those of sensors that the dump does not have are written to ~/restore_unknown_sensors_<date>.tsv. The
#   collector may keep running: a measure it takes meanwhile is stored a minute later (failed_request.sql).
# - Then the migrations that the dump lacks (bin/db_migrate.sh).
# A big dump takes from minutes to an hour (a Raspberry Pi's microSD card).
# Environment: MYSQL, the MariaDB client (default mysql, else mariadb); SUSANOO_CONFIG (see bin/db_config.sh).

DUMP="$1"
if [ -z "${DUMP}" ] || [ "$#" -ne 1 ]; then
    echo "Usage: $0 <dump of bin/backup.sh, e.g. ~/mysqldump_weather_station_2026-12-24.sql.gz>" >&2
    exit 2
fi
if [ ! -r "${DUMP}" ]; then
    echo "Cannot read '${DUMP}'" >&2
    exit 1
fi
MYSQL="${MYSQL:-mysql}"
if ! command -v "${MYSQL}" > /dev/null; then
    if [ -x /usr/local/mariadb10/bin/mysql ]; then
        MYSQL=/usr/local/mariadb10/bin/mysql
    elif command -v mariadb > /dev/null; then
        MYSQL=mariadb
    fi
fi

. "$(dirname "$0")/db_config.sh"

sql() {
    "${MYSQL}" --defaults-extra-file="${DB_CREDENTIALS}" --batch --skip-column-names "${DBNAME}" "$@"
}

read_dump() {
    case "${DUMP}" in
        *.gz) gzip -dc "${DUMP}" ;;
        *) cat "${DUMP}" ;;
    esac
}

# A dump of mysqldump (its first line), not another file given by mistake
if ! read_dump 2> /dev/null | head -n 5 | grep -q -e "^-- MySQL dump" -e "^-- MariaDB dump"; then
    echo "'${DUMP}' is not a dump of mysqldump (bin/backup.sh): nothing changed" >&2
    exit 1
fi

KEPT="restore_kept_$(date +%Y%m%d_%H%M%S)"
KEPT_NOTE=""  # where the measures that were in the database are, until they are added back
has_measures=$(sql -e "SELECT COUNT(*) FROM information_schema.tables
                        WHERE table_schema = DATABASE() AND table_name = 'raw_measures'") || exit 1
if [ "${has_measures}" = 1 ]; then
    # Renamed at once (the collector's next insert fails and is kept in failed_request.sql, stored later), then without
    # its foreign keys: their names must stay free for the dump's table
    sql -e "RENAME TABLE raw_measures TO ${KEPT}" || exit 1
    for key in $(sql -e "SELECT constraint_name FROM information_schema.table_constraints
                          WHERE table_schema = DATABASE() AND table_name = '${KEPT}'
                            AND constraint_type = 'FOREIGN KEY'"); do
        sql -e "ALTER TABLE ${KEPT} DROP FOREIGN KEY \`${key}\`" || exit 1
    done
    KEPT_NOTE="The measures that were in the database are in the table ${KEPT}."
    printf -- "Measures already in the database '%s': %s, set aside (table %s)\n" \
        "${DBNAME}" "$(sql -e "SELECT COUNT(*) FROM ${KEPT}")" "${KEPT}"
fi

printf -- "Restoring %s into the database '%s'...\n" "${DUMP}" "${DBNAME}"
# Its own CREATE DATABASE and USE left out: into the database of the config
if ! read_dump | sed -e '/^CREATE DATABASE /d' -e '/^USE `/d' | sql; then
    echo "ERROR: the restore failed (see above). ${KEPT_NOTE}" >&2
    exit 1
fi
printf -- "Restored: %s measures.\n" "$(sql -e "SELECT COUNT(*) FROM raw_measures")"

if ! "$(dirname "$0")/db_migrate.sh"; then
    echo "ERROR: the migrations failed (see above). Run bin/db_migrate.sh again once fixed. ${KEPT_NOTE}" >&2
    exit 1
fi

if [ -n "${KEPT_NOTE}" ]; then
    # Back, unless the dump has a measure of the sensor at that second (the unique key of migration 010)
    added=$(sql -e "INSERT IGNORE INTO raw_measures (sensor, epochtimestamp, measure, synchronised)
                     SELECT kept.sensor, kept.epochtimestamp, kept.measure, kept.synchronised
                     FROM   ${KEPT} AS kept JOIN sensors ON sensors.name = kept.sensor;
                     SELECT ROW_COUNT();") || exit 1
    printf -- "Measures set aside added back: %s\n" "${added}"
    unknown=$(sql -e "SELECT COUNT(*) FROM ${KEPT} AS kept LEFT JOIN sensors ON sensors.name = kept.sensor
                       WHERE sensors.name IS NULL") || exit 1
    if [ "${unknown}" != 0 ]; then
        UNKNOWN_FILE="${HOME}/restore_unknown_sensors_${KEPT#restore_kept_}.tsv"
        sql -e "SELECT kept.sensor, kept.epochtimestamp, kept.measure, kept.synchronised
                FROM   ${KEPT} AS kept LEFT JOIN sensors ON sensors.name = kept.sensor
                WHERE  sensors.name IS NULL ORDER BY kept.sensor, kept.epochtimestamp" > "${UNKNOWN_FILE}" || exit 1
        printf -- "Measures of sensors that the dump does not have: %s, written to %s\n" "${unknown}" "${UNKNOWN_FILE}"
    fi
    sql -e "DROP TABLE ${KEPT}" || exit 1
fi
echo "Done."
