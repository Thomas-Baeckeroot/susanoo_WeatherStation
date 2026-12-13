#!/bin/bash
# Checks the database of the measures, and with --fix removes the duplicated measures.
# Run as the data-collector user (DB settings from ~/.config/susanoo_WeatherStation.conf, or SUSANOO_CONFIG):
#   bin/db_check.sh          report, changing nothing: keys of the tables, measures per sensor (of sensors missing
#                            from the sensors table, without time, before 2000 or in the future), duplicates (a
#                            sensor measured twice in the same second, e.g. a measure the master's synchronisation
#                            copied again; impossible once the unique key of migration 010 is there: not searched)
#   bin/db_check.sh --fix    the same, then keeps one measure per sensor and second: the value of identical
#                            duplicates, the average of different ones (their rows written to a file first)
# Exit code: 0 nothing to report (after --fix: nothing left), 1 problems found (left), 2 usage or database error.
# Reads the whole raw_measures table twice (once with the unique key): about 5 minutes each on the NAS for 20 million
# measures. The collector and the web pages keep working meanwhile (reads without locks, changes in small
# transactions); on a slow server (the NAS: 64 MB of InnoDB cache, a hard disk), PAUSE=<seconds> between the
# transactions of --fix leaves it responsive, e.g. PAUSE=2 bin/db_check.sh --fix

usage() {
    echo "Usage: $0 [--fix]"
    echo "  (no option)  report the problems found, without changing anything"
    echo "  --fix        also keep one measure per sensor and second (identical: the value, different: the average)"
}

# Checked first: a mistyped option must not change anything
case "$*" in
    "") fix=false ;;
    --fix) fix=true ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

MYSQL="${MYSQL:-mysql}"
# Synology's MariaDB package client is not always in PATH; recent MariaDB packages may only have 'mariadb'
if ! command -v "${MYSQL}" > /dev/null; then
    if [ -x /usr/local/mariadb10/bin/mysql ]; then
        MYSQL=/usr/local/mariadb10/bin/mysql
    elif command -v mariadb > /dev/null; then
        MYSQL=mariadb
    fi
fi
. "$(dirname "$0")/db_config.sh"
# Measures merged per transaction (seconds measured twice or more): short transactions, the collector's inserts
# never wait long
BATCH="${BATCH:-10000}"
PAUSE="${PAUSE:-0}"
# A work table of --fix (the seconds to merge), dropped at the end; the credentials file of db_config.sh too
WORK_TABLE=db_check_duplicates
cleanup() {
    [ "${fix}" = true ] && sql -e "DROP TABLE IF EXISTS ${WORK_TABLE}" 2> /dev/null
    rm -f "${DB_CREDENTIALS}"
}
trap cleanup EXIT

# Each call is a session: READ COMMITTED, so that reading the whole table locks none of its rows (with the default
# REPEATABLE READ, an INSERT ... SELECT would lock them all for minutes, blocking the collector's inserts)
sql() {
    "${MYSQL}" --defaults-extra-file="${DB_CREDENTIALS}" --batch --skip-column-names \
        --init-command="SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED" "${DBNAME}" "$@"
}

problems=0
problem() {
    problems=$((problems + 1))
    echo "  ! $*"
}

sql -e "DO 1" || exit 2

echo "== Tables"
primary_key=$(sql -e "SELECT COUNT(*) FROM information_schema.table_constraints
                      WHERE table_schema = DATABASE() AND table_name = 'sensors' AND constraint_type = 'PRIMARY KEY'") \
    || exit 2
foreign_key=$(sql -e "SELECT COUNT(*) FROM information_schema.referential_constraints
                      WHERE constraint_schema = DATABASE() AND table_name = 'raw_measures'
                        AND referenced_table_name = 'sensors'") || exit 2
# The unique key of migration 010: with it, a sensor cannot be measured twice in the same second
unique_key=$(sql -e "SELECT COUNT(*) FROM (SELECT index_name FROM information_schema.statistics
                     WHERE table_schema = DATABASE() AND table_name = 'raw_measures' AND non_unique = 0
                     GROUP BY index_name
                     HAVING GROUP_CONCAT(column_name ORDER BY seq_in_index) = 'sensor,epochtimestamp') AS k") \
    || exit 2
sensor_rows=$(sql -e "SELECT COUNT(*) FROM sensors") || exit 2
echo "  sensors: ${sensor_rows} rows, primary key: $([ "${primary_key}" = 0 ] && echo no || echo yes);" \
     "raw_measures: foreign key to sensors: $([ "${foreign_key}" = 0 ] && echo no || echo yes)," \
     "unique key (sensor, second): $([ "${unique_key}" = 0 ] && echo no || echo yes)"
# The migrations not applied yet: a key that one of them adds is part of that problem, not another one
status=$(MYSQL="${MYSQL}" "$(dirname "$0")/db_migrate.sh" --status) || exit 2
pending=$(printf '%s\n' "${status}" | sed -n 's/^pending  *//p')
missing_key() {  # <migration> <description>: a key missing although its migration is recorded (dropped since?)
    printf '%s\n' "${pending}" | grep -q "^$1_" ||
        problem "$2, although migration $1 is recorded as applied: run its file bin/db_migrations/$1_*.sql again"
}
[ "${primary_key}" = 0 ] && missing_key 009 "no primary key on sensors"
[ "${foreign_key}" = 0 ] && missing_key 009 "no foreign key from raw_measures to sensors"
[ "${unique_key}" = 0 ] && missing_key 010 "no unique key (sensor, epochtimestamp) on raw_measures"
named_twice=$(sql -e "SELECT CONCAT(name, ' (', COUNT(*), ' rows)') FROM sensors GROUP BY name HAVING COUNT(*) > 1") \
    || exit 2
[ -n "${named_twice}" ] && problem "sensors named twice in sensors:" ${named_twice}
[ -n "${pending}" ] && problem "$(printf '%s\n' "${pending}" | wc -l | tr -d ' ') migration(s) not applied yet:" \
    ${pending} "(bin/db_migrate.sh)"

echo "== Measures per sensor (reading all of them...)"
# One read of the index (sensor, epochtimestamp, measure): the table itself is not read
per_sensor=$(sql -e "
    SELECT IFNULL(m.sensor, 'NULL'), s.name IS NULL, m.measures, IFNULL(FROM_UNIXTIME(m.first), '-'),
           IFNULL(FROM_UNIXTIME(m.last), '-'), m.null_measures, m.no_time, m.before_2000, m.future
    FROM (SELECT sensor, COUNT(*) AS measures, MIN(epochtimestamp) AS first, MAX(epochtimestamp) AS last,
                 SUM(measure IS NULL) AS null_measures, SUM(epochtimestamp IS NULL) AS no_time,
                 SUM(epochtimestamp < UNIX_TIMESTAMP('2000-01-01')) AS before_2000,
                 SUM(epochtimestamp > UNIX_TIMESTAMP() + 3600) AS future
          FROM raw_measures GROUP BY sensor) AS m
        LEFT JOIN sensors AS s ON s.name = m.sensor
    ORDER BY m.sensor") || exit 2
printf '  %-10s %10s  %-19s  %-19s  %s\n' sensor measures first last "without value"
printf '%s\n' "${per_sensor}" | awk -F'\t' 'NF { printf "  %-10s %10s  %-19s  %-19s  %s%s\n", $1, $3, $4, $5, $6, ($2 == 1 ? "  (not in sensors)" : "") }'
total=$(printf '%s\n' "${per_sensor}" | awk -F'\t' '{ n += $3 } END { print n + 0 }')
echo "  ${total} measures"
unknown=$(printf '%s\n' "${per_sensor}" | awk -F'\t' '$2 == 1 { printf "%s%s (%s)", (n++ ? ", " : ""), $1, $3 }')
[ -n "${unknown}" ] && problem "measures of sensors missing from sensors: ${unknown}." \
    "Add their rows to sensors, or delete their measures: the foreign key refuses them (migration 009 refuses to run)"
odd_times=$(printf '%s\n' "${per_sensor}" | awk -F'\t' '{ t += $7; o += $8; f += $9 } END { if (t + o + f) printf "%d without time, %d before 2000, %d more than an hour in the future", t, o, f }')
[ -n "${odd_times}" ] && problem "measures with an unlikely time: ${odd_times} (not fixed by this script)"

if [ "${unique_key}" != 0 ]; then
    echo "== Duplicates: none possible, the unique key of raw_measures refuses them (not searched)"
    seconds=0
else
    echo "== Duplicates: a sensor measured more than once in the same second (reading all the measures again...)"
    # The seconds measured twice or more. With --fix, a table that the merging transactions below read (one
    # session each); else a temporary one
    if [ "${fix}" = true ]; then
        create="DROP TABLE IF EXISTS ${WORK_TABLE}; CREATE TABLE"
    else
        create="CREATE TEMPORARY TABLE"
    fi
    summary=$(sql -e "
        ${create} ${WORK_TABLE} (
            id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            sensor          VARBINARY(10) NOT NULL,
            epochtimestamp  INT NOT NULL,
            measures        INT NOT NULL,
            distinct_values INT NOT NULL,
            lowest          DOUBLE NULL,
            average         DOUBLE NULL,
            synchronised    BOOLEAN NOT NULL DEFAULT FALSE
        ) ENGINE=InnoDB;
        INSERT INTO ${WORK_TABLE} (sensor, epochtimestamp, measures, distinct_values, lowest, average)
            SELECT sensor, epochtimestamp, COUNT(*), COUNT(DISTINCT measure), MIN(measure), AVG(measure)
            FROM raw_measures WHERE sensor IS NOT NULL AND epochtimestamp IS NOT NULL
            GROUP BY sensor, epochtimestamp HAVING COUNT(*) > 1
            ORDER BY sensor, epochtimestamp;
        SELECT 'sensor', sensor, COUNT(*), SUM(measures) - COUNT(*), SUM(distinct_values > 1),
               FROM_UNIXTIME(MIN(epochtimestamp)), FROM_UNIXTIME(MAX(epochtimestamp))
        FROM ${WORK_TABLE} GROUP BY sensor ORDER BY sensor;
        SELECT 'example', d.sensor, FROM_UNIXTIME(d.epochtimestamp),
               (SELECT GROUP_CONCAT(r.measure ORDER BY r.measure SEPARATOR ' / ') FROM raw_measures AS r
                WHERE r.sensor = d.sensor AND r.epochtimestamp = d.epochtimestamp)
        FROM ${WORK_TABLE} AS d WHERE d.distinct_values > 1 ORDER BY d.epochtimestamp DESC LIMIT 5") || exit 2
    seconds=$(printf '%s\n' "${summary}" | awk -F'\t' '$1 == "sensor" { n += $3 } END { print n + 0 }')
    extra=$(printf '%s\n' "${summary}" | awk -F'\t' '$1 == "sensor" { n += $4 } END { print n + 0 }')
    different=$(printf '%s\n' "${summary}" | awk -F'\t' '$1 == "sensor" { n += $5 } END { print n + 0 }')
    if [ "${seconds}" = 0 ]; then
        echo "  none"
    else
        printf '  %-10s %9s  %9s  %9s  %-19s  %s\n' sensor seconds "too many" different first last
        printf '%s\n' "${summary}" | awk -F'\t' '$1 == "sensor" { printf "  %-10s %9s  %9s  %9s  %-19s  %s\n", $2, $3, $4, $5, $6, $7 }'
        echo "  ${seconds} seconds measured more than once: ${extra} measures too many," \
             "${different} of these seconds with different values, e.g.:"
        printf '%s\n' "${summary}" | awk -F'\t' '$1 == "example" { printf "    %s %s: %s\n", $2, $3, $4 }'
        if [ "${fix}" = false ]; then
            problem "duplicated measures: bin/db_check.sh --fix keeps one per sensor and second"
        fi
    fi
fi

if [ "${fix}" = true ] && [ "${seconds}" != 0 ]; then
    echo "== Fix: one measure per sensor and second"
    if [ "${different}" != 0 ]; then
        # The measures replaced by their average, kept in a file: they could be put back
        file="${HOME}/db_check_merged_$(date +%Y-%m-%d_%H%M%S).tsv"
        {
            printf 'sensor\tepochtimestamp\tlocal_time\tmeasure\tsynchronised\n'
            sql -e "SELECT r.sensor, r.epochtimestamp, FROM_UNIXTIME(r.epochtimestamp), r.measure, r.synchronised
                    FROM raw_measures AS r JOIN ${WORK_TABLE} AS d
                        ON r.sensor = d.sensor AND r.epochtimestamp = d.epochtimestamp
                    WHERE d.distinct_values > 1 ORDER BY r.sensor, r.epochtimestamp, r.measure"
        } > "${file}" || exit 2
        echo "  the ${different} seconds with different values, before their average: ${file}"
    fi
    last_id=$(sql -e "SELECT IFNULL(MAX(id), 0) FROM ${WORK_TABLE}") || exit 2
    started=$(date +%s)
    first=1
    while [ "${first}" -le "${last_id}" ]; do
        end=$((first + BATCH - 1))
        # In one transaction: all the measures of these seconds replaced by one each. Synchronised (copied by the
        # master, on a remote Pi) if one of them was: else the master would copy the second again
        sql -e "
            START TRANSACTION;
            UPDATE ${WORK_TABLE} AS d
                SET d.synchronised = EXISTS (SELECT 1 FROM raw_measures AS r
                                             WHERE r.sensor = d.sensor AND r.synchronised = TRUE
                                               AND r.epochtimestamp = d.epochtimestamp)
                WHERE d.id BETWEEN ${first} AND ${end};
            DELETE r FROM raw_measures AS r JOIN ${WORK_TABLE} AS d
                ON r.sensor = d.sensor AND r.epochtimestamp = d.epochtimestamp
                WHERE d.id BETWEEN ${first} AND ${end};
            INSERT INTO raw_measures (epochtimestamp, measure, sensor, synchronised)
                SELECT epochtimestamp, IF(distinct_values > 1, average, lowest), sensor, synchronised
                FROM ${WORK_TABLE} WHERE id BETWEEN ${first} AND ${end};
            COMMIT;" || { echo "  stopped after $((first - 1)) of ${last_id} seconds (re-run to go on)" >&2; exit 2; }
        done_seconds=$((end < last_id ? end : last_id))
        if [ $((done_seconds % (BATCH * 10))) = 0 ] || [ "${done_seconds}" = "${last_id}" ]; then
            echo "  $(date '+%T') ${done_seconds} / ${last_id} seconds ($(( $(date +%s) - started )) s)"
        fi
        first=$((end + 1))
        [ "${PAUSE}" != 0 ] && [ "${first}" -le "${last_id}" ] && sleep "${PAUSE}"
    done
    echo "  ${extra} measures removed, ${different} seconds now with the average of their values"
fi

echo "== Result"
if [ "${fix}" = true ]; then
    [ "${problems}" = 0 ] && { echo "  no problem left"; exit 0; }
    echo "  ${problems} problem(s) left, not fixed by this script"
    exit 1
fi
[ "${problems}" = 0 ] && { echo "  no problem found"; exit 0; }
echo "  ${problems} problem(s) found"
exit 1
