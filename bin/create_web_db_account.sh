#!/usr/bin/env bash
# Gives the web server its own MariaDB account, allowed to read the database only (SELECT), and writes it to the
# web server's config. Run by an administrator once the data collector is installed and configured (its config
# gives the database name and port); run it again at any time to renew the password.
#
# Why:
# - The web server is exposed to the internet and only reads the database: with a read-only account, a flaw in
#   the web code can neither modify nor delete measures.
# - The web server has its own config, never the collector's one nor a link to it: the collector's config holds
#   its read-write account and the accounts of the remote stations. Once the web server has its own config, the
#   collector's one is made private (mode 600).
# - The password is random and only stored in the web server's config (mode 600) and in MariaDB: nobody types
#   it, and it never appears on a command line (visible with 'ps'), in a shell or MariaDB client history, nor in
#   the client's error messages.
#
# Usage: bin/create_web_db_account.sh [COLLECTOR_USER] [WEB_USER]
#   COLLECTOR_USER  user of the data collector (default: owner of this repository)
#   WEB_USER        user of the web server (default: web); also the name of its MariaDB account
# Environment:
#   MYSQL           MariaDB client command, as an account allowed to create users, reading SQL on its standard
#                   input. Default 'sudo mariadb -u root' (Raspberry Pi OS: MariaDB's root is the Unix root).
#                   Synology NAS: MYSQL='/usr/local/mariadb10/bin/mariadb -u root -p' (asks for the password).
#   PY_VENV         Python venv of the web server, to check the new account (default /usr/local/share/susanoo-py-venv)
#   DB_ACCOUNT_HOST host part of the account (default localhost: the web server runs on the database's host).
#                   127.0.0.1 on a server with skip_name_resolve: the web server connects over TCP (pymysql), and
#                   'localhost' accounts then match no TCP connection.
#   SUSANOO_CONFIG / WEB_CONFIG  config files of the collector / web server (default: in their home folders)
set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
REPOSITORY=$(dirname "${SCRIPT_DIR}")
source "${SCRIPT_DIR}/helper_functions.sh"
COLLECTOR_USER="${1:-$(ls -ld "${REPOSITORY}" | awk '{print $3}')}"
WEB_USER="${2:-web}"
MYSQL="${MYSQL:-sudo mariadb -u root}"
PY_VENV="${PY_VENV:-/usr/local/share/susanoo-py-venv}"
DB_ACCOUNT_HOST="${DB_ACCOUNT_HOST:-localhost}"

# Runs a command as another user, with that user's HOME (where its config is)
run_as() {
    local user="$1"
    shift
    if [ "${user}" = "$(id -un)" ]; then "$@"; else sudo -H -u "${user}" "$@"; fi
}

home_of() {
    run_as "$1" sh -c 'printf "%s" "${HOME}"'
}

# Value of a key (case-insensitive, like Python's configparser) in a section of a config file, read by its owner
ini_setting() {
    local user="$1" file="$2" section="$3" key="$4"
    run_as "${user}" awk -v section="${section}" -v key="${key}" '
        /^[ \t]*\[/ { name = $0; gsub(/^[ \t]*\[|\][ \t\r]*$/, "", name); in_section = (tolower(name) == section); next }
        in_section && /=/ {
            name = $0; sub(/[ \t]*=.*/, "", name); gsub(/^[ \t]+/, "", name)
            if (tolower(name) == key) { sub(/^[^=]*=[ \t]*/, ""); sub(/[ \t\r]+$/, ""); print; exit }
        }' "${file}" 2> /dev/null || true
}

# On a Synology NAS, a new file in a home folder gets the ACL of its folder whatever its mode: that ACL then rules
# who can read it ('+' after the mode in 'ls -l'), e.g. the administrators and users given Read on all homes
note_acl() {
    if [ "$(run_as "$1" ls -ld "$2" | cut -c11)" = "+" ]; then
        printf -- "Note: an ACL, inherited from its folder, rules who can read %s (not its mode). See it with:\n" "$2"
        printf -- "    /usr/syno/bin/synoacltool -get %s\n" "$2"
    fi
}

valid_name() {
    [[ "$1" =~ ^[A-Za-z0-9_]+$ ]] || { echo "Invalid $2: '$1'" >&2; exit 1; }
}

COLLECTOR_CONFIG="${SUSANOO_CONFIG:-$(home_of "${COLLECTOR_USER}")/.config/susanoo_WeatherStation.conf}"
WEB_CONFIG="${WEB_CONFIG:-$(home_of "${WEB_USER}")/.config/susanoo_WeatherStation.conf}"
# One user for both (or one config file): the web-only config would replace the collector's one, and its account
# would lose its write rights. The collection would stop.
if [ "${COLLECTOR_USER}" = "${WEB_USER}" ]; then
    echo "The collector and the web server are the same user '${WEB_USER}': nothing changed. A read-only" \
         "account needs a web user of its own (see the security model in CLAUDE.md)." >&2
    exit 1
fi
if [ "${COLLECTOR_CONFIG}" = "${WEB_CONFIG}" ]; then
    echo "The collector and the web server have the same config ${WEB_CONFIG}: nothing changed." >&2
    exit 1
fi

DB_NAME=$(ini_setting "${COLLECTOR_USER}" "${COLLECTOR_CONFIG}" database name)
DB_NAME="${DB_NAME:-weather_station}"
DB_PORT=$(ini_setting "${COLLECTOR_USER}" "${COLLECTOR_CONFIG}" database port)
DB_PORT="${DB_PORT:-3306}"
valid_name "${WEB_USER}" "web user"
valid_name "${DB_NAME}" "database name"
[[ "${DB_PORT}" =~ ^[0-9]+$ ]] || { echo "Invalid database port: '${DB_PORT}'" >&2; exit 1; }
[[ "${DB_ACCOUNT_HOST}" =~ ^[A-Za-z0-9_.%-]+$ ]] || { echo "Invalid account host: '${DB_ACCOUNT_HOST}'" >&2; exit 1; }
# Settings of the web server itself, kept from its current config (possibly still the collector's one)
WEB_PORT=$(ini_setting "${WEB_USER}" "${WEB_CONFIG}" default webserverport)
WEB_HOST=$(ini_setting "${WEB_USER}" "${WEB_CONFIG}" default webserverhost)

printf -- "Read-only MariaDB account '%s'@'%s' on database '%s' (port %s), written to %s\n" \
    "${WEB_USER}" "${DB_ACCOUNT_HOST}" "${DB_NAME}" "${DB_PORT}" "${WEB_CONFIG}"

# What the check of the new account needs, checked before the account is changed: once its password is
# changed, the web server's current config may no longer work
if ! run_as "${WEB_USER}" "${PY_VENV}/bin/python3" -c "import pymysql" 2> /dev/null; then
    echo "${PY_VENV}/bin/python3 with pymysql cannot be run by ${WEB_USER} (see PY_VENV): nothing changed" >&2
    exit 1
fi

PASSWORD=$(random_db_password) || { echo "Could not generate a password" >&2; exit 1; }

# The new config is written next to the current one first, and only replaces it once the account works
NEW_CONFIG="${WEB_CONFIG}.new"
{
    echo "# Config of the web server, written by bin/create_web_db_account.sh (run it again to renew the password)."
    echo "# Private to ${WEB_USER} (mode 600). Its MariaDB account can only read the database."
    echo "[DEFAULT]"
    [ -n "${WEB_PORT}" ] && echo "WebServerPort = ${WEB_PORT}"
    [ -n "${WEB_HOST}" ] && echo "WebServerHost = ${WEB_HOST}"
    echo
    echo "[DATABASE]"
    echo "Name = ${DB_NAME}"
    echo "Port = ${DB_PORT}"
    echo "User = ${WEB_USER}"
    echo "Password = ${PASSWORD}"
} | run_as "${WEB_USER}" sh -c 'umask 077 && mkdir -p "$(dirname "$1")" && cat > "$1"' sh "${NEW_CONFIG}"

# REVOKE first: exactly SELECT on the database, even for an account that existed with more rights
# --show-warnings: the reason of a failure (e.g. "Your password does not satisfy the current policy requirements"),
# which MariaDB otherwise hides behind "Operation ALTER USER failed"
ACCOUNT="\`${WEB_USER}\`@\`${DB_ACCOUNT_HOST}\`"
if ! { sql_set_account_password "${ACCOUNT}" "${PASSWORD}"
       printf -- "%s\n" \
           "REVOKE ALL PRIVILEGES, GRANT OPTION FROM ${ACCOUNT};" \
           "GRANT SELECT ON \`${DB_NAME}\`.* TO ${ACCOUNT};"
     } | ${MYSQL} --show-warnings
then
    # The statements before the failing one did run: e.g. a new password, but no rights yet
    run_as "${WEB_USER}" rm -f "${NEW_CONFIG}"
    echo "Could not set up the MariaDB account (see the error above), which may be partly changed. The web" \
         "server's config is unchanged: if it already used this account, run this script again once fixed." >&2
    exit 1
fi
unset PASSWORD

# Checked as the web server connects (pymysql, TCP to localhost), before replacing its config
CHECK='
import configparser, re, sys
import pymysql
config = configparser.ConfigParser()
config.read(sys.argv[1])
db = config["DATABASE"]
conn = pymysql.connect(host="localhost", port=db.getint("port", 3306), user=db["user"], password=db["password"],
                       database=db.get("name", "weather_station"))
curs = conn.cursor()
curs.execute("SHOW GRANTS")
for (grant,) in curs.fetchall():
    print("   " + re.sub(r" IDENTIFIED BY .*", "", grant))
'
if ! run_as "${WEB_USER}" "${PY_VENV}/bin/python3" -c "${CHECK}" "${NEW_CONFIG}"; then
    # The account is already changed: the new config (its new password) is kept for a look, not deleted
    echo "The account was changed but does not work for ${WEB_USER} (see the error above). Its config is" \
         "unchanged, and no longer works if it used this account; the new one is kept as ${NEW_CONFIG}." >&2
    exit 1
fi

# A previous config of its own is kept (private); a link (e.g. to the collector's config) is just replaced.
# Tested as its user, like every access to its files: the administrator running this script may not be
# allowed into its home folder
if run_as "${WEB_USER}" test -f "${WEB_CONFIG}" && ! run_as "${WEB_USER}" test -L "${WEB_CONFIG}"; then
    run_as "${WEB_USER}" sh -c 'umask 077 && cp "$1" "$1.bak" && chmod 600 "$1.bak"' sh "${WEB_CONFIG}"
    printf -- "Previous config kept as %s.bak\n" "${WEB_CONFIG}"
fi
run_as "${WEB_USER}" mv -f "${NEW_CONFIG}" "${WEB_CONFIG}"
printf -- "Web server config written (mode 600): its CGI scripts use the new account from their next request.\n"
note_acl "${WEB_USER}" "${WEB_CONFIG}"

# The web server no longer reads the collector's config: private to the collector from now on. Copied, then
# renamed over the original: that also gives it to the collector if another user owned it.
if [ "${COLLECTOR_USER}" != "${WEB_USER}" ] && run_as "${COLLECTOR_USER}" test -f "${COLLECTOR_CONFIG}"; then
    run_as "${COLLECTOR_USER}" sh -c 'umask 077 && cp "$1" "$1.tmp" && chmod 600 "$1.tmp" && mv -f "$1.tmp" "$1"' sh "${COLLECTOR_CONFIG}"
    printf -- "Collector config made private: %s\n" "${COLLECTOR_CONFIG}"
    note_acl "${COLLECTOR_USER}" "${COLLECTOR_CONFIG}"
fi
