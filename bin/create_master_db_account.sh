#!/usr/bin/env bash
# Lets a master station (e.g. a NAS showing the measures of several stations) read the database of this one: a
# MariaDB account for the master's address only, and MariaDB listening on the network. Run it on this station as the
# data-collector user (its config gives the database), an administrator (it uses sudo); run it again to renew the
# password:
#   bin/create_master_db_account.sh 192.168.1.218
# Then copy the section it prints into the collector's config on the master.
#
# Why:
# - The master copies the measures of this station (copy_values_from_server(): it reads the sensors, the measures not
#   copied yet, and marks them as copied) and the paths of its pictures: the account can read the database, and change
#   nothing else than that mark (raw_measures.synchronised). A flaw on the master can neither delete nor change the
#   measures of this station.
# - Its password is random, typed by nobody, never on a command line (visible with 'ps'): only in MariaDB and in the
#   master's config, where you paste it.
# - MariaDB of Debian and Raspberry Pi OS only listens on this station itself (bind-address 127.0.0.1): a file of
#   its config (MARIADB_CONF) makes it listen on the network, and MariaDB is restarted (a few seconds). Only the
#   master's account may log in from there: the others are for this station itself ('localhost'), and root logs in
#   as the Unix root only. Do not forward MariaDB's port (3306) from the internet on your router.
#
# Usage: bin/create_master_db_account.sh MASTER_ADDRESS
#   MASTER_ADDRESS  the master's address on the local network, as this station sees it (e.g. 192.168.1.218)
# Environment:
#   MASTER_USER     the account's name (default master)
#   MYSQL           MariaDB client command, as an account allowed to create users, reading SQL on its standard input
#                   (default 'sudo mariadb -u root')
#   MARIADB_CONF    the config file written to listen on the network
#                   (default /etc/mysql/mariadb.conf.d/90-susanoo-master.cnf)
#   RESTART_MARIADB command restarting MariaDB when that file changes (default 'sudo systemctl restart mariadb')
#   SUDO            command writing that file as root (default sudo; empty: as the user running this script)
#   SUSANOO_CONFIG  the collector's config (see bin/db_config.sh)
set -e

MASTER="$1"
SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
source "${SCRIPT_DIR}/helper_functions.sh"
MASTER_USER="${MASTER_USER:-master}"
MYSQL="${MYSQL:-sudo mariadb -u root}"
MARIADB_CONF="${MARIADB_CONF:-/etc/mysql/mariadb.conf.d/90-susanoo-master.cnf}"
RESTART_MARIADB="${RESTART_MARIADB:-sudo systemctl restart mariadb}"
SUDO="${SUDO-sudo}"  # writes MARIADB_CONF (empty: as the user running the script)

if [ "$#" -ne 1 ] || ! [[ "${MASTER}" =~ ^[A-Za-z0-9.:-]+$ ]]; then
    echo "Usage: $0 MASTER_ADDRESS (the master's address on the local network, e.g. 192.168.1.218)" >&2
    exit 2
fi
[[ "${MASTER_USER}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "Invalid MASTER_USER: '${MASTER_USER}'" >&2; exit 1; }

. "${SCRIPT_DIR}/db_config.sh"
DBPORT=$(db_setting port)
DBPORT="${DBPORT:-3306}"
[[ "${DBNAME}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "Invalid database name: '${DBNAME}'" >&2; exit 1; }

PASSWORD=$(random_db_password) || { echo "Could not generate a password" >&2; exit 1; }
ACCOUNT="\`${MASTER_USER}\`@\`${MASTER}\`"
# REVOKE first: exactly these rights, even for an account that existed with more
# --show-warnings: the reason of a failure, which MariaDB otherwise hides behind "Operation ALTER USER failed"
if ! { sql_set_account_password "${ACCOUNT}" "${PASSWORD}"
       printf -- "%s\n" \
           "REVOKE ALL PRIVILEGES, GRANT OPTION FROM ${ACCOUNT};" \
           "GRANT SELECT ON \`${DBNAME}\`.* TO ${ACCOUNT};" \
           "GRANT UPDATE (synchronised) ON \`${DBNAME}\`.raw_measures TO ${ACCOUNT};"
     } | ${MYSQL} --show-warnings
then
    echo "Could not set up the MariaDB account (see the error above): it may be partly changed. Run this script" \
         "again once fixed." >&2
    exit 1
fi
printf -- "MariaDB account '%s'@'%s': reads the database '%s', marks the measures it copied.\n" \
    "${MASTER_USER}" "${MASTER}" "${DBNAME}"

# MariaDB listening on the network, if this file is not there yet (its folder: Debian's and Raspberry Pi OS's)
CONF_CONTENT="# Written by bin/create_master_db_account.sh: MariaDB listens on the network, for the master station
# (${MASTER}) and its account only. Do not forward its port from the internet.
[mysqld]
bind-address = 0.0.0.0"
if [ "$(cat "${MARIADB_CONF}" 2> /dev/null)" = "${CONF_CONTENT}" ]; then
    printf -- "MariaDB already listens on the network (%s).\n" "${MARIADB_CONF}"
elif [ -d "$(dirname "${MARIADB_CONF}")" ]; then
    printf -- "%s\n" "${CONF_CONTENT}" | ${SUDO} tee "${MARIADB_CONF}" > /dev/null
    ${SUDO} chmod 644 "${MARIADB_CONF}"
    printf -- "MariaDB now listens on the network (%s): restarting it...\n" "${MARIADB_CONF}"
    ${RESTART_MARIADB}
else
    printf -- "TO DO: make MariaDB listen on the network ('bind-address = 0.0.0.0' in the [mysqld] section of its\n"
    printf -- "config; %s does not exist here), then restart it.\n" "$(dirname "${MARIADB_CONF}")"
fi

ADDRESS=$(hostname -I 2> /dev/null | awk '{print $1}')
printf -- "\nOn the master, add this section to the collector's config (e.g. ~meteo/.config/susanoo_WeatherStation.conf;\n"
printf -- "with the address of this station as the master reaches it). The password is stored nowhere else: copy it\n"
printf -- "now, or run this script again later for a new one.\n\n"
printf -- "[remote:%s]\n" "${ADDRESS:-<address of this station>}"
printf -- "Name = %s\n" "${DBNAME}"
printf -- "Port = %s\n" "${DBPORT}"
printf -- "User = %s\n" "${MASTER_USER}"
printf -- "Password = %s\n\n" "${PASSWORD}"
unset PASSWORD
printf -- "For its pictures: bin/create_capture_sync_account.sh (rsync_user and captures_folder in that section).\n"
