#!/usr/bin/env bash
set -e
# set -x  # uncomment this line for debugging...

# Creates (or updates) the Python virtual environment of the station and installs its libraries, as root:
#   sudo ./install_python_venv_and_libs.sh /usr/local/share/susanoo-py-venv
# Run by install.sh; again when update.sh says that it changed.

PY_VENV=$1
SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )

source "${SCRIPT_DIR}/bin/helper_functions.sh"

if [ -z "${PY_VENV}" ]; then
  fail "Usage: sudo $0 <path of the virtual environment, e.g. /usr/local/share/susanoo-py-venv>"
fi

# On a Raspberry Pi, the libraries of its sensors must install: a failure is an error, told at the end. Elsewhere (e.g.
# a NAS showing the measures of remote Raspberry Pis), they are not needed and may fail.
ON_RASPBERRY_PI=false
if [ -r /proc/device-tree/model ] && tr -d '\0' < /proc/device-tree/model | grep -q "Raspberry Pi"; then
  ON_RASPBERRY_PI=true
fi
FAILED_LIBRARIES=""
pip_install_sensor_library() {
  if ! pip3 install "$1"; then
    if [ "${ON_RASPBERRY_PI}" = true ]; then
      FAILED_LIBRARIES="${FAILED_LIBRARIES} $1"
    else
      printf -- "Not a Raspberry Pi: %s is not needed.\n" "$1"
    fi
  fi
}

printf -- "\n\n*** APT installs for Python Virtual Environment... ***\n"
apt_install_or_skip python3-venv

printf -- "\n\n*** Create Python virtual environment '%s'... ***\n" "${PY_VENV}"
# printf -- "(administrator rights required to create venv in shared folder)\n"
# With the system's site packages: the libraries installed with apt (e.g. python3-picamera, the camera) are seen too.
# Those installed below, in the environment, come first.
python3 -m venv --system-site-packages "${PY_VENV}"
chmod -R 755 "${PY_VENV}"
printf -- "\nActivate the environment with 'source %s/bin/activate'\n" "${PY_VENV}"
source "${PY_VENV}/bin/activate"

printf -- "\n\nUpgrade of existing packages to last version:\n"
# --local: only those of the environment, not the system's
python3 -m pip list --local --format=freeze | cut -d '=' -f 1 | xargs -r -n1 pip3 install -U \
|| printf -- "WARNING! Upgrade of packages to last version FAILED (may happen during re-install). Proceeding anyway...\n"

printf -- "\n\n*** PIP Installs: ***\n"

printf -- "- gpiozero for CPU temperature reading and other GPIO\n"
pip3 install gpiozero

printf -- "- RPi.GPIO for input/output management (only on a Raspberry Pi)\n"
pip_install_sensor_library RPi.GPIO

printf -- "- Adafruit_GPIO for input/output management (only on a Raspberry Pi)\n"
pip_install_sensor_library Adafruit_GPIO

# note: if issues for Adafruit_GPIO install, launch with "python -m pip" instead of "pip"
printf -- "- tsl2561 for sensors reading (only on a Raspberry Pi)\n"
# A tutorial? about how to use the pressure/humidity/light/temperature sensors with I2C/SPI:
# https://learn.sparkfun.com/tutorials/raspberry-pi-spi-and-i2c-tutorial/all
# https://pypi.org/project/tsl2561/
pip_install_sensor_library tsl2561

printf -- "- Adafruit-BMP for the BMP085 / BMP180 sensor (temperature, pressure; only on a Raspberry Pi)\n"
# From PyPI (the same version 1.5.4 as Adafruit's repository, whose 'setup.py install' fails on Python 3.13)
pip_install_sensor_library Adafruit-BMP

printf -- "- PyMySQL for database connection\n\n"
# pip3 install mariadb
pip3 install pymysql

if ! python3 -c "import cgi" 2>/dev/null; then
  printf -- "- legacy-cgi for the cgi and cgitb modules (removed from the standard library in Python 3.13)\n\n"
  pip3 install legacy-cgi
fi

if [ -n "${FAILED_LIBRARIES}" ]; then
  printf -- "\nERROR: these libraries of the sensors could not be installed:%s\n" "${FAILED_LIBRARIES}" >&2
  printf -- "Their sensors cannot be read. See the messages above, fix the cause and run this script again:\n" >&2
  printf -- "  sudo %s %s\n" "$0" "${PY_VENV}" >&2
  exit 1
fi

exit 0
