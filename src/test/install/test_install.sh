#!/usr/bin/env bash
# install.sh then update.sh as a new user runs them, in a disposable Debian 13 container with systemd (Docker, the
# container privileged for systemd): a user other than 'pi' clones the repository's committed HEAD under git's default
# folder name and installs the station with the default answers; then a new version is published (a migration, a
# change of server3.py, a CHANGELOG entry) and update.sh applies it. The packages come from Debian and PyPI: about
# 5 minutes. From anywhere, with Docker running:
#   src/test/install/test_install.sh
# Exit code 0 when every check passed. The container is removed at the end (KEEP=1 keeps it, to look into it);
# BASE_IMAGE=<image> tests another system (default debian:trixie).
set -e
TEST_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
REPOSITORY=$(cd "${TEST_DIR}/../../.." && pwd)
NAME="susanoo-install-test-$$"
BASE_IMAGE="${BASE_IMAGE:-debian:trixie}"
WORK=$(mktemp -d)
cleanup() {
  if [ -z "${KEEP}" ]; then docker rm -f "${NAME}" > /dev/null 2>&1 || true; else echo "Container kept: ${NAME}"; fi
  rm -rf "${WORK}"
}
trap cleanup EXIT

fail() {
  echo "FAILED: $*" >&2
  exit 1
}
check() {  # <what> <command...>: the command must succeed
  local what="$1"
  shift
  if "$@"; then echo "ok: ${what}"; else fail "${what}"; fi
}
as_root() {
  docker exec "${NAME}" bash -c "$1"
}
as_alice() {  # in the station's repository, as the user who installed it
  docker exec -u alice -w /home/alice/susanoo_WeatherStation "${NAME}" bash -c "$1"
}
in_log() {  # <log> <text>: the text in the log of a step
  grep -q -F -- "$2" "${WORK}/$1"
}
home_page_shows() {  # <text>: the home page (served by the systemd service) holds it, within 30 s of a (re)start
  local i
  for i in $(seq 30); do
    as_root "curl -s -f http://127.0.0.1:8080/" 2> /dev/null | grep -q -F -- "$1" && return 0
    sleep 1
  done
  return 1
}

echo "=== Image: ${BASE_IMAGE} with systemd, sudo, git, cron"
docker build -q -t susanoo-install-test --build-arg BASE_IMAGE="${BASE_IMAGE}" "${TEST_DIR}" > /dev/null

echo "=== Container ${NAME}"
docker run -d --name "${NAME}" --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run \
  --tmpfs /run/lock susanoo-install-test > /dev/null
for i in $(seq 60); do
  as_root "systemctl is-system-running" 2> /dev/null | grep -q -E "running|degraded" && break
  sleep 1
done

echo "=== The repository's committed HEAD ($(git -C "${REPOSITORY}" log --oneline -1)) as the station's GitHub"
git clone -q --bare "${REPOSITORY}" "${WORK}/susanoo_WeatherStation.git"
docker cp "${WORK}/susanoo_WeatherStation.git" "${NAME}:/srv/"
as_root "chown -R alice: /srv/susanoo_WeatherStation.git"
docker exec -u alice -w /home/alice "${NAME}" git clone -q /srv/susanoo_WeatherStation.git

echo "=== install.sh, with the default answers"
if ! as_alice 'printf "\n%.0s" $(seq 1 40) | ./install.sh' > "${WORK}/install.log" 2>&1; then
  tail -40 "${WORK}/install.log"
  fail "install.sh"
fi
check "install.sh terminated" in_log install.log "install.sh script terminated successfully"
check "the web server's systemd service, active and started at boot" \
  as_root "systemctl is-active --quiet susanoo-web && systemctl is-enabled --quiet susanoo-web"
check "the server run as web, from the repository" \
  as_root "ps -o user=,args= -C python3 | grep -q '^web .*/home/alice/susanoo_WeatherStation/src/main/py/server3.py'"
check "the home page, with the tile of the CPU temperature" home_page_shows 'data-sensor="CPU_temp"'
check "the web user, without shell" as_root '[ "$(getent passwd web | cut -d: -f7)" = /usr/sbin/nologin ]'
check "the configs, private" as_root 'for f in /home/alice/.config/susanoo_WeatherStation.conf \
  /home/web/.config/susanoo_WeatherStation.conf; do [ "$(stat -c %a "$f")" = 600 ] || exit 1; done'
check "the links of the pages, to the repository" \
  as_root '[ "$(readlink /home/web/public_html/index.html)" = \
            /home/alice/susanoo_WeatherStation/src/main/py/public_html/index.html.py ]'
check "the crontab: the collector and the removal of the oldest pictures" \
  as_alice "crontab -l | grep -q -F 'src/main/py/periodical_sensor_reading.py' \
            && crontab -l | grep -q -F 'bin/remove-oldest-captures.sh'"
check "a run of the collector" as_alice "/usr/local/share/susanoo-py-venv/bin/python3 \
  src/main/py/periodical_sensor_reading.py && tail -c 2000 ~/susanoo-data.log | grep -q Terminates"
check "the database: all the migrations, no problem" as_alice "bin/db_check.sh | grep -q 'no problem found'"
check "a backup" as_alice "bin/backup.sh | grep -q 'Backup written to'"

echo "=== A new version: a migration, server3.py changed, an entry of CHANGELOG.md"
docker exec -u alice -w /home/alice "${NAME}" bash -c '
  set -e
  git clone -q /srv/susanoo_WeatherStation.git dev
  cd dev
  git config user.name test && git config user.email test@example.org
  printf -- "-- The install test: a table\nCREATE TABLE IF NOT EXISTS install_test (id INT);\n" \
    > bin/db_migrations/999_install_test.sql
  echo "# changed by the install test" >> src/main/py/server3.py
  sed -i "0,/^### Version/s//### Version 9.9.9 (install test)\n\n- The new version of the install test.\n\n### Version/" \
    CHANGELOG.md
  git add -A && git commit -q -m "The install test: a new version" && git push -q origin HEAD'
before=$(as_root "systemctl show -p MainPID --value susanoo-web")

echo "=== update.sh"
if ! docker exec -u alice -w /tmp "${NAME}" /home/alice/susanoo_WeatherStation/update.sh > "${WORK}/update.log" 2>&1
then
  cat "${WORK}/update.log"
  fail "update.sh"
fi
check "the new entry of CHANGELOG.md shown" in_log update.log "- The new version of the install test."
check "a backup before the migration" in_log update.log "Backup written to"
check "the migration applied" in_log update.log "applied 999_install_test.sql"
check "the web server restarted" in_log update.log "Web server restarted."
check "a new process of the web server" \
  as_root "[ \"\$(systemctl show -p MainPID --value susanoo-web)\" != '${before}' ]"
check "nothing left to do" in_log update.log "Nothing left to do."
check "the home page, after the restart" home_page_shows 'data-sensor="CPU_temp"'
as_alice "./update.sh" > "${WORK}/update-again.log" 2>&1 || { cat "${WORK}/update-again.log"; fail "update.sh again"; }
check "a second update: already up to date" in_log update-again.log "already up to date"

echo "=== All the checks passed"
