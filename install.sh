#!/usr/bin/env bash
set -e
set +x
# set -x

# Run as the data-collector user (e.g. pi), owner of this repository: the script uses sudo itself where needed.
# As root, the configs, the web root and its links would be created in root's home folder, owned by root.
if [ "$(id -u)" -eq 0 ]; then
  printf -- "Run this script as the data-collector user (e.g. pi), without sudo: it uses sudo itself.\n" >&2
  exit 1
fi

# Constants
SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
printf -- "Script directory: '%s'\n" "${SCRIPT_DIR}"
START_DIR=$(pwd)
source "${SCRIPT_DIR}/bin/helper_functions.sh"

# Config files: one per user, each private to its user (mode 600). The collector's one holds its read-write
# database account and the accounts of the remote stations; the web server's one only its read-only account
# (written by bin/create_web_db_account.sh). Never link the web server's config to the collector's one.
COLLECTOR_CONFIG="${HOME}/.config/susanoo_WeatherStation.conf"
function install_config_files() {
  mkdir -p "${HOME}/.config"
  if [ -f "${COLLECTOR_CONFIG}" ]; then
    printf -- "An existing config file has been found\n"
    printf -- "Here is a diff of current version vs. template:\n"
    diff "${COLLECTOR_CONFIG}" "${SCRIPT_DIR}/bin/susanoo_WeatherStation_template.conf" || true
  else
    printf -- "No pre-existing config file found\n"
    (umask 077 && cp "${SCRIPT_DIR}/bin/susanoo_WeatherStation_template.conf" "${COLLECTOR_CONFIG}")
    printf -- "New config file has been copied for user collecting the sensors data.\n"
  fi
  # Private, unless the web server still reads it through a link (older installs): it would lose its database
  # access. bin/create_web_db_account.sh first gives it a config of its own, then makes this one private.
  if sudo -H -u "${WEB_USER}" sh -c 'test -L "${HOME}/.config/susanoo_WeatherStation.conf"'; then
    printf -- "WARNING: the web server's config is a link to this one, which stays readable by it until\n"
    printf -- "bin/create_web_db_account.sh gives it its own (run below if the database is created).\n"
  else
    chmod 600 "${COLLECTOR_CONFIG}"
  fi
  printf -- "After install script is done, adjust it with:\n"
  printf -- "vi %s\n\n" "${COLLECTOR_CONFIG}"
  read -r -p "Press Enter to continue..."

  # Written as the web user: it owns its config, and the installing user cannot write in its home folder
  if sudo -H -u "${WEB_USER}" sh -c 'test -f "${HOME}/.config/susanoo_WeatherStation.conf"'; then
    printf -- "Existing config file of the web server kept\n"
  else
    sudo -H -u "${WEB_USER}" sh -c 'umask 077 && mkdir -p "${HOME}/.config" && cat > "${HOME}/.config/susanoo_WeatherStation.conf"' \
      < "${SCRIPT_DIR}/bin/susanoo_WeatherStation_Web_template.conf"
    printf -- "New config file has been copied for web server (its database account is set below).\n"
  fi
}

# Value of a key (case-insensitive, like Python's configparser) in the [DATABASE] section of the collector's config.
# '%%' is read as '%', as by the Python code (see bin/db_config.sh)
function collector_db_setting() {
  awk -v key="$1" '
    /^[ \t]*\[/ { in_db = (tolower($0) ~ /^[ \t]*\[database\]/); next }
    in_db && /=/ {
      name = $0; sub(/[ \t]*=.*/, "", name); gsub(/^[ \t]+/, "", name)
      if (tolower(name) == key) { sub(/^[^=]*=[ \t]*/, ""); sub(/[ \t\r]+$/, ""); gsub(/%%/, "%"); print; exit }
    }' "${COLLECTOR_CONFIG}"
}

# Sets the password of the [DATABASE] section of the collector's config (kept private): replaces its line, or adds
# one at the end of the section (or the section itself) when there is none. Given to awk in its environment,
# readable by its user only, not as an argument ('-v'): anyone can read the arguments (e.g. 'ps').
function set_collector_db_password() {
  (umask 077 && DB_PASSWORD="$1" awk '
    function add() { if (in_db && !done) { print "password = " ENVIRON["DB_PASSWORD"]; done = 1 } }
    /^[ \t]*\[/ { add(); in_db = (tolower($0) ~ /^[ \t]*\[database\]/); if (in_db) seen = 1 }
    in_db && tolower($0) ~ /^[ \t]*password[ \t]*=/ {
      if (!done) print "password = " ENVIRON["DB_PASSWORD"]
      done = 1; next
    }
    { print }
    END { add(); if (!seen) { print ""; print "[DATABASE]"; print "password = " ENVIRON["DB_PASSWORD"] } }
    ' "${COLLECTOR_CONFIG}" > "${COLLECTOR_CONFIG}.tmp")
  mv -f "${COLLECTOR_CONFIG}.tmp" "${COLLECTOR_CONFIG}"
}


# todo Below attributions should be replaced by a call to func. that manages a config file ~/.config/susanoo_WeatherStation.conf (GPIO numbers also could be informed there)
# Parsing of .ini/.conf files from bash is described:
#   here:     https://ajdiaz.wordpress.com/2008/02/09/bash-ini-parser/
#   or there: https://github.com/rudimeier/bash_ini_parser
printf -- "\n"
WEB_USER=$(ask_with_default "Inform user to run the Web server or press ENTER for default" "web")

printf -- "\nInform user to run the weather station\n(by default: user who launched the script, usually \"pi\" for default user on Raspberry Pi...)\n"
INSTALL_USER=$(ask_with_default "or press ENTER for default" "$(whoami)")

printf -- "\n"
PY_VENV=$(ask_with_default "Inform Python virtual environment path or press ENTER for default" "/usr/local/share/susanoo-py-venv")

# Written into commands, a systemd unit and SQL below
for name in "${WEB_USER}" "${INSTALL_USER}"; do
  [[ "${name}" =~ ^[a-z_][a-z0-9_-]*$ ]] || fail "Invalid user name: '${name}'"
done

# Test if the 'apt' package tool is available on running system:
package_tool_ok=true  # used later in install_python.sh
if ! command -v apt &> /dev/null
then
	printf -- "No 'apt' tool found.\n"
	printf -- "(all right if installing on unusual places such as Synology NAS,  etc...)\n"
	# Below variable package_tool_ok is used later in install_python.sh
	# shellcheck disable=SC2034
	package_tool_ok=false
else
	# The lists of packages first: missing on a fresh system, or too old (its packages since replaced)
	printf -- "Updating the lists of packages (apt-get update)...\n"
	sudo apt-get update
fi

source "${SCRIPT_DIR}/install_python.sh"

# This script can be adapted to be executed from a Synology NAS to use it as web-server
# Pre-requisites:
# - activate ssh and connect as admin
# - add SynoCommunity as Package Sources (cf. https://synocommunity.com/ for more information).
# - add git package
# command should be 'synopkg install_from_server py3k', 'synopkg install_from_server MariaDB10'

printf -- "Installing MariaDB (database server)...\n"
apt_install_or_skip mariadb-server

printf -- "\n\n*** APT installs for:... ***\n"
printf -- "- gpac to get 'MP4Box' command for webcam video captures\n"
# As detailed https://www.raspberrypi.org/documentation/usage/camera/raspicam/raspivid.md
printf -- "Installing multimedia...\n"
# Only the camera trap's videos need it (video_capture_on_motion.py): not in Debian 13 "trixie", said, not an error
if [ "${package_tool_ok}" = true ] && ! sudo apt-get install -y gpac; then
  printf -- "WARNING: gpac (MP4Box) could not be installed: only the videos of the camera trap need it.\n"
fi

## Also useful for developing from ssh command-line:
# sudo apt install vim vim-addon-manager

## mkdir -p ~/.vim/autoload ~/.vim/bundle
## curl -LSso ~/.vim/autoload/pathogen.cim https://tpo.pe/pathogen.vim
## echo "execute pathogen#infect()" >> ~/.vimrc
## echo "syntax on" >> ~/.vimrc
## echo "filetype plugin indent on" >> ~/.vimrc
## cd ~/.vim/bundle
## git clone https://github.com/klen/python-mode.git

printf -- "\n\n*** Create folder where images will be saved... ***\n"
mkdir -p "${SCRIPT_DIR}/captures/"

# Executed on dev machine / includes GitHub project:
# mkdir -p ~/workspace/meteo/src/lib
# git clone https://github.com/adafruit/Adafruit_Python_BMP.git

printf -- "\n\n*** User to run web-server from... ***\n"

if id "${WEB_USER}" &>/dev/null; then
  printf -- "User \"%s\" already exists. No need to create it.\n" "${WEB_USER}"
else
  printf -- "\nUser \"%s\" does not exist but is required to run the web-server.\n" "${WEB_USER}"
  # Ask for confirmation before creating the user
  if ask_confirmation "Create user \"${WEB_USER}\" to run web-server from?" "yes"; then
    # The web server is exposed to the internet: its user gets the bare minimum. No password and no shell, so
    # nobody logs in as it (administrators use 'sudo -u ${WEB_USER} <command>'), and no extra group: never add
    # it to sudo, adm or (Synology NAS) administrators, which would hand a flaw in a page the whole machine.
    sudo adduser --disabled-password --gecos "" --shell /usr/sbin/nologin "${WEB_USER}" \
      || printf -- "ERROR! Does user \"%s\" already exist?!\n" "${WEB_USER}"
  else
    printf -- "User creation canceled.\n"
  fi
fi
for group in sudo adm administrators; do
  if id -nG "${WEB_USER}" 2> /dev/null | tr ' ' '\n' | grep -q -x "${group}"; then
    printf -- "WARNING: user \"%s\" is in group \"%s\": remove it (the web server must not have admin rights).\n" \
      "${WEB_USER}" "${group}"
  fi
done

# Raspberry Pi OS (Bookworm and later) creates private home folders (700): the web user could not reach the
# pages in this repository. Traverse right only (x): it cannot list the home folder, and the private files in it
# (config 600, ~/.ssh 700) stay private.
chmod o+x "${HOME}"

source "${SCRIPT_DIR}/bin/create_server_pages.sh" "${HOME}" "${WEB_USER}"

install_config_files

if ask_confirmation "Should we create database?" "yes"; then
  printf -- "Create database...\n"
  # One account per program, each with the least rights it needs: the collector can do anything, but only on
  # its database; the web server can only read it (bin/create_web_db_account.sh). Passwords are random and only
  # stored in the configs (mode 600): never a default password, and none on a command line (visible with 'ps').
  DB_NAME=$(collector_db_setting name)
  DB_NAME="${DB_NAME:-weather_station}"  # default of the Python code
  DB_USER=$(collector_db_setting user)
  DB_USER="${DB_USER:-${INSTALL_USER}}"
  # Written into SQL below (names between backquotes, a string)
  [[ "${DB_NAME}" =~ ^[A-Za-z0-9_]+$ ]] || { printf -- "Invalid database name: '%s'\n" "${DB_NAME}" >&2; exit 1; }
  [[ "${DB_USER}" =~ ^[A-Za-z0-9_.-]+$ ]] || { printf -- "Invalid database user: '%s'\n" "${DB_USER}" >&2; exit 1; }
  DB_PASSWORD=$(collector_db_setting password)
  if [ -z "${DB_PASSWORD}" ] || [ "${DB_PASSWORD}" = "SetRandomPassword123" ]; then
    DB_PASSWORD=$(random_db_password)
    set_collector_db_password "${DB_PASSWORD}"
    # Read back before the account gets it: a password stored nowhere would lock the collector out
    if [ "$(collector_db_setting password)" != "${DB_PASSWORD}" ]; then
      printf -- "Could not write the new password into %s: the database is unchanged\n" "${COLLECTOR_CONFIG}" >&2
      exit 1
    fi
  fi
  { printf -- "%s\n" "CREATE DATABASE IF NOT EXISTS \`${DB_NAME}\`;"
    sql_set_account_password "\`${DB_USER}\`@\`localhost\`" "${DB_PASSWORD}"
    printf -- "%s\n" "GRANT ALL PRIVILEGES ON \`${DB_NAME}\`.* TO \`${DB_USER}\`@\`localhost\`;"
  } | sudo mariadb -u root --show-warnings
  unset DB_PASSWORD
  # To check users:        SELECT Host, User FROM mysql.user;
  # The initial schema and data only on a new database: their statements are not idempotent, and re-running
  # install.sh on an existing station would stop here. Later schema changes are migrations (db_migrate.sh).
  TABLES=$(sudo mariadb -u root -N -e "SELECT COUNT(*) FROM information_schema.tables
                                       WHERE table_schema = '${DB_NAME}' AND table_name = 'raw_measures'")
  if [ "${TABLES}" = "0" ]; then
    sudo mariadb -u root "${DB_NAME}" < "${SCRIPT_DIR}/bin/db_initialization1_tables.sql"
    sudo mariadb -u root "${DB_NAME}" < "${SCRIPT_DIR}/bin/db_initialization2_data.sql"
  else
    printf -- "Database '%s' already initialised: only its pending migrations are applied\n" "${DB_NAME}"
  fi
  "${SCRIPT_DIR}/bin/db_migrate.sh"
  if [ "${INSTALL_USER}" = "${WEB_USER}" ]; then
    # create_web_db_account.sh would replace the collector's own config with the web server's read-only one
    printf -- "WARNING: the web server runs as the collector user '%s': it uses the collector's config and its\n" "${WEB_USER}"
    printf -- "read-write database account. A web user of its own (default 'web') only gets a read-only one.\n"
  else
    MYSQL="sudo mariadb -u root" PY_VENV="${PY_VENV}" "${SCRIPT_DIR}/bin/create_web_db_account.sh" "${INSTALL_USER}" "${WEB_USER}"
  fi

  printf -- "\n"
  printf -- "In order to use 'remote:' sensors (multiple weather stations/servers),\n"
  printf -- "you would need to configure your database to accept external connections.\n"
  printf -- "Check 'Activate remote access' for your database.\n"
  printf -- "For MySQL and MariaDB, comment parameter 'bind-address' that limit access to those IP\n"
  printf -- "in file below:\n"
  printf -- "\tcat /etc/mysql/my.cnf\n"
  printf -- "\n"
  # The master server reads the measures, sensors and captures of this station and marks the measures it copied
  # (raw_measures.synchronised): nothing more, and from its address only.
  printf -- "Appropriate user should also be created like (random password, also in the master's config):\n"
  printf -- "$ sudo mariadb -u root\n"
  printf -- "> CREATE USER 'remote_pi'@'192.168.0.{server-IP}' IDENTIFIED BY '<random password>';\n"
  printf -- "> GRANT SELECT ON %s.* TO 'remote_pi'@'192.168.0.{server-IP}';\n" "${DB_NAME}"
  printf -- "> GRANT UPDATE (synchronised) ON %s.raw_measures TO 'remote_pi'@'192.168.0.{server-IP}';\n" "${DB_NAME}"
  printf -- "\n"
fi

# The master copies the pictures through an account of this station dedicated to it, which may only read them:
# never as the web user, which has no shell (see bin/create_capture_sync_account.sh)
printf -- "\nIf a master station copies the pictures of this one: copy the public key of the master's\n"
printf -- "collector user here (e.g. ~meteo/.ssh/id_rsa.pub on the NAS), then run:\n"
printf -- "$ sudo FROM=<master's address> %s/bin/create_capture_sync_account.sh <that key file>\n\n" "${SCRIPT_DIR}"


printf -- "\n\n*** Start of the web server at boot... ***\n"
# Its home folder, from the user database (create_server_pages.sh made its web root there)
WEB_HOME=$(getent passwd "${WEB_USER}" | cut -d: -f6)
WEB_HOME="${WEB_HOME:-${HOME}/../${WEB_USER}}"
WEB_COMMAND="${PY_VENV}/bin/python3 ${SCRIPT_DIR}/src/main/py/server3.py"
# A systemd service (Raspberry Pi OS, Debian...): started at boot after the database, started again if it stops. It runs
# the server as ${WEB_USER} directly: root runs nothing of this repository, which the collector user can change.
function web_service_unit() {
  cat << EOF
[Unit]
Description=Susanoo weather station: web server
# The pages read the database: started after it, when it runs on this computer
After=network-online.target mariadb.service
Wants=network-online.target

[Service]
User=${WEB_USER}
WorkingDirectory=${WEB_HOME}/public_html
Environment=PYTHONUNBUFFERED=1
# Its output goes to its log, opened by the shell run as ${WEB_USER}: never by root in a folder that ${WEB_USER}
# controls (a link planted there would make root write to any file)
ExecStart=/bin/sh -c 'exec ${WEB_COMMAND} >> ${WEB_HOME}/susanoo-web.log 2>&1'
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
EOF
}
if [ ! -d /run/systemd/system ]; then
  printf -- "No systemd here: start the web server at boot yourself, as %s, from %s/public_html:\n" "${WEB_USER}" "${WEB_HOME}"
  printf -- "  %s\n" "${WEB_COMMAND}"
  printf -- "(on a Synology NAS: bin/susanoo_WeatherStation_startWebServer.sh, an rc.d script)\n"
elif ! [[ "${PY_VENV}${SCRIPT_DIR}${WEB_HOME}" =~ ^[A-Za-z0-9_./-]+$ ]]; then
  # Written as they are into the unit (systemd reads spaces, quotes, '%' and '$' in its own ways)
  printf -- "A path holds spaces or special characters: no systemd service. Start the web server at boot yourself,\n"
  printf -- "as %s, from %s/public_html: %s\n" "${WEB_USER}" "${WEB_HOME}" "${WEB_COMMAND}"
elif ask_confirmation "Start the web server at boot (systemd service ${WEB_SERVICE})?" "yes"; then
  web_service_unit | sudo tee "/etc/systemd/system/${WEB_SERVICE}" > /dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable --now "${WEB_SERVICE}"
  printf -- "Web server started (sudo systemctl status %s), its log: %s/susanoo-web.log\n" "${WEB_SERVICE}" "${WEB_HOME}"
fi

printf -- "\n\n*** Reading of the sensors every minute (cron)... ***\n"
COLLECTOR_COMMAND="${PY_VENV}/bin/python3 ${SCRIPT_DIR}/src/main/py/periodical_sensor_reading.py >> ${HOME}/susanoo-data.log 2>&1"
CLEANUP_COMMAND="${SCRIPT_DIR}/bin/remove-oldest-captures.sh >> ${HOME}/susanoo-data.log 2>&1"
if [ "${INSTALL_USER}" != "$(whoami)" ]; then
  printf -- "Add these lines to the crontab of %s (sudo crontab -u %s -e):\n" "${INSTALL_USER}" "${INSTALL_USER}"
  printf -- "* * * * *  %s\n0 0 * * *  %s\n" "${COLLECTOR_COMMAND}" "${CLEANUP_COMMAND}"
else
  current_crontab=$(crontab -l 2> /dev/null || true)
  new_lines=""
  if printf -- "%s\n" "${current_crontab}" | grep -q -F "/src/main/py/periodical_sensor_reading.py"; then
    printf -- "The crontab of %s already reads the sensors.\n" "${INSTALL_USER}"
  elif ask_confirmation "Read the sensors every minute (a line added to the crontab of ${INSTALL_USER})?" "yes"; then
    new_lines+="* * * * *  ${COLLECTOR_COMMAND}"$'\n'
  fi
  if printf -- "%s\n" "${current_crontab}" | grep -q -F "/bin/remove-oldest-captures.sh"; then
    printf -- "The crontab of %s already removes the oldest pictures.\n" "${INSTALL_USER}"
  elif ask_confirmation "With a camera: every night, delete its oldest pictures while the disk is more than 80% full?" "yes"; then
    new_lines+="0 0 * * *  ${CLEANUP_COMMAND}"$'\n'
  fi
  if [ -n "${new_lines}" ]; then
    if [ -n "${current_crontab}" ]; then
      printf -- "%s\n%s" "${current_crontab}" "${new_lines}" | crontab -
    else
      printf -- "%s" "${new_lines}" | crontab -
    fi
    printf -- "Crontab of %s (crontab -e to change it):\n" "${INSTALL_USER}"
    crontab -l
  fi
fi

cat << EOF


****************************************************************
*** INSTRUCTIONS TO MANUALLY FINISH THE INSTALLATION PROCESS ***
****************************************************************

- The sensors of the station: the table 'sensors' of the database lists them, with how each one is read
  (sensor_type; 'ignored': not read) and its place on the home page (priority; 10 or less: not shown). A new
  station only reads its CPU temperature; e.g. for a BMP085 / BMP180 (temperature and pressure):
    sudo mariadb ${DB_NAME:-weather_station}
    > UPDATE sensors SET sensor_type = 'temperature', priority = 90 WHERE name = 'temp_ext';
    > UPDATE sensors SET sensor_type = 'pressure', priority = 80 WHERE name = 'pressure';
  The other sensors: see ${SCRIPT_DIR}/bin/db_initialization2_data.sql. Their settings (GPIO pins, altitude,
  cameras...) are in ${COLLECTOR_CONFIG}.

- The web site: http://<address of this station>:8080/ (WebServerPort of the web server's config:
  ${WEB_HOME}/.config/susanoo_WeatherStation.conf, with its language and title).

- To update the station later: ${SCRIPT_DIR}/update.sh

- Optional, as admin, at the end of /etc/rc.local, before its last 'exit 0' (watchdog LED and shutdown button, camera
  trap, WiFi always on):
$ sudo vi /etc/rc.local
[...]
# Watchdog (only used for optional visible LED and possibility of shutting down the Raspberry Pi with button).
# It runs as root (shutdown): from root-owned copies and the system python (python3-rpi.gpio), never from
# this repository nor the venv, which the collector user can change. Copied once, and after each update of
# watchdog_gpio.py or utils.py (update.sh tells):
#   sudo install -d -o root -g root -m 755 /usr/local/lib/susanoo
#   sudo install -o root -g root -m 644 ${SCRIPT_DIR}/src/main/py/watchdog_gpio.py ${SCRIPT_DIR}/src/main/py/utils.py /usr/local/lib/susanoo/
# (its config, [GPIO] section, is then root's: /root/.config/susanoo_WeatherStation.conf)
nohup -- /usr/bin/python3 -E -s -u /usr/local/lib/susanoo/watchdog_gpio.py >> /var/log/watchdog_gpio.log 2>&1 &

# Camera trap:
sudo su - ${INSTALL_USER} --command "nohup -- ${PY_VENV}/bin/python3 ${SCRIPT_DIR}/src/main/py/video_capture_on_motion.py >> ${SCRIPT_DIR}/video.log 2>&1" &

# Required to keep WiFi always on:
sleep 30 && sudo iw dev wlan0 set power_save off &

exit 0
-

Also, if willing to start without graphical GUI, this can be configured with 'sudo raspi-config'.
EOF

cd "${START_DIR}"
printf -- "\n\n\n%s script terminated successfully.\n" "${BASH_SOURCE[0]}"
exit 0
