#!/usr/bin/env bash
# Updates this station to the latest version. Run it as the data-collector user (the owner of this repository, as
# install.sh was), without sudo, from any folder:
#   ~/susanoo_WeatherStation/update.sh
# It gets the new version (git pull), shows what changed (the new entries of CHANGELOG.md), backs up the database
# before applying its migrations, links the new pages into the web root, updates the Python libraries and restarts
# the web server when needed (with sudo, when it may without a password), and ends with what is left to do by hand.
# Stopped by an error, it says what to do; run it again then: it goes on from where it stopped (the version it last
# completed is kept in the repository's git config, susanoo.updated).
# Settings, from the environment (install.sh's defaults):
#   WEB_USER  the user of the web server (web)
#   PY_VENV   the Python virtual environment (/usr/local/share/susanoo-py-venv)

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
source "${SCRIPT_DIR}/bin/helper_functions.sh"
WEB_USER="${WEB_USER:-web}"
PY_VENV="${PY_VENV:-/usr/local/share/susanoo-py-venv}"
# What runs the web server and the watchdog as root, where install.sh's instructions put it (other places: for the
# tests only, which must never restart the web server of the station running them)
WEB_SERVICE_FILE="${SUSANOO_WEB_SERVICE_FILE:-/etc/systemd/system/${WEB_SERVICE}}"
WATCHDOG_COPIES="${SUSANOO_WATCHDOG_COPIES:-/usr/local/lib/susanoo}"
SYNOLOGY_LAUNCHER="${SUSANOO_SYNOLOGY_LAUNCHER:-/usr/local/etc/rc.d/weatherStationWeb.sh}"  # a Synology NAS

TO_DO=""
step() {
  printf -- "\n=== %s\n" "$*"
}
to_do() {  # something this script cannot do: listed again at the end
  printf -- "TO DO: %s\n" "$*"
  TO_DO="${TO_DO}- $*"$'\n'
}
# Whether files changed between the version last completed and this one
changed() {
  ! git diff --quiet "${LAST}" "${NOW}" -- "$@"
}

# The whole script is in functions, read before anything runs: 'git pull' may change this file meanwhile
main() {
  if [ "$(id -u)" -eq 0 ]; then
    fail "Run this script as the data-collector user (e.g. pi), owner of this repository, without sudo."
  fi
  cd "${SCRIPT_DIR}" || exit 1
  command -v git > /dev/null || fail "git is not installed (sudo apt install git), or not in the PATH."
  if [ ! -d .git ]; then
    fail "${SCRIPT_DIR} is not a clone of the repository (git clone, see README.md): download the new version again."
  fi
  local owner
  owner=$(ls -ld . | awk '{print $3}')
  if [ "$(id -un)" != "${owner}" ]; then
    fail "Run this script as '${owner}', owner of this repository (e.g. sudo -u ${owner} -H ${SCRIPT_DIR}/update.sh)."
  fi

  local before orig_head
  if [ "$1" = "--pulled" ] && [ -n "$2" ]; then
    before="$2"  # started again by the previous version of this script, after its pull
    orig_head="$3"
  else
    step "New version (git pull)"
    before=$(git rev-parse HEAD)
    orig_head=$(git rev-parse -q --verify ORIG_HEAD || true)  # read before the pull, which sets it
    if ! git pull --ff-only; then
      cat >&2 << EOF

ERROR: the new version could not be fetched (git's messages above). Usual causes:
- files of the repository changed on this computer, which the new version changes too: keep a copy of your changes
  (git diff > ~/my-changes.diff), undo them (git checkout -- <file>), then run this script again;
- no network, or GitHub unreachable: run this script again later.
EOF
      exit 1
    fi
    if ! git diff --quiet "${before}" HEAD -- update.sh; then
      printf -- "update.sh itself changed: its new version goes on.\n"
      exec bash "${SCRIPT_DIR}/update.sh" --pulled "${before}" "${orig_head}"
    fi
  fi

  NOW=$(git rev-parse HEAD)
  LAST=$(git config --get susanoo.updated || true)
  if [ -z "${LAST}" ] || ! git cat-file -e "${LAST}^{commit}" 2> /dev/null; then
    # Never completed here: from the version before this pull, or before a 'git pull' made by hand just before (a
    # station older than this script: ORIG_HEAD). Kept at once: a second run after an error goes on from there.
    LAST="${before}"
    if [ "${LAST}" = "${NOW}" ] && [ -n "${orig_head}" ]; then
      LAST="${orig_head}"
    fi
    git config susanoo.updated "${LAST}"
  fi

  if [ "${LAST}" = "${NOW}" ]; then
    step "Version $(git describe --tags --always): already up to date"
  else
    step "What changed since $(git describe --tags --always "${LAST}") (CHANGELOG.md)"
    if changed CHANGELOG.md; then
      git diff --no-color -U0 "${LAST}" "${NOW}" -- CHANGELOG.md | sed -n '/^+++/d; s/^+//p'
    else
      printf -- "Nothing for the users (%s commits: git log %s..%s).\n" \
        "$(git rev-list --count "${LAST}..${NOW}")" "${LAST:0:7}" "${NOW:0:7}"
    fi
  fi

  step "Database"
  local status pending
  status=$(bin/db_migrate.sh --status) \
    || fail "The database could not be read (bin/db_migrate.sh --status: messages above)."
  pending=$(printf -- "%s\n" "${status}" | sed -n 's/^pending  *//p')
  if [ -z "${pending}" ]; then
    printf -- "No migration to apply: the database is up to date.\n"
  else
    printf -- "Migrations to apply: %s\n" "$(printf -- "%s" "${pending}" | tr '\n' ' ')"
    printf -- "A backup of the database first (bin/backup.sh)...\n"
    bin/backup.sh \
      || fail "The backup failed (messages above): no migration applied. Fix it, then run this script again."
    bin/db_migrate.sh || fail "A migration failed (what to do: above). Fix it, then run this script again."
  fi

  step "Pages of the web site"
  # Where create_server_pages.sh makes it: in the web user's home folder, next to this user's
  local web_root links_before output
  web_root=$(cd "${HOME}/../${WEB_USER}/public_html" 2> /dev/null && pwd)
  if [ -z "${web_root}" ]; then
    printf -- "No web root in the home folder of '%s': no web server here, or another user (WEB_USER=<it> %s).\n" \
      "${WEB_USER}" "$0"
  else
    links_before=$(cd "${web_root}" && find . -type l | sort)
    if ! output=$(bin/create_server_pages.sh "${HOME}" "${WEB_USER}" 2>&1); then
      printf -- "%s\n" "${output}" >&2
      fail "The links of the pages could not be made (messages above)."
    fi
    local new_links
    new_links=$(comm -13 <(printf -- "%s\n" "${links_before}") <(cd "${web_root}" && find . -type l | sort) \
                | sed 's|^\./||' | tr '\n' ' ')
    new_links="${new_links% }"
    printf -- "Links of the pages checked in %s%s\n" "${web_root}" "${new_links:+; new: ${new_links}}"
  fi

  if changed install_python_venv_and_libs.sh; then
    step "Python libraries (install_python_venv_and_libs.sh changed)"
    if [ ! -x "${PY_VENV}/bin/python3" ]; then
      to_do "No Python virtual environment in ${PY_VENV} (PY_VENV=<its path> $0, if it is elsewhere): install the" \
            "libraries listed by install_python_venv_and_libs.sh for the Python that runs the collector."
    elif sudo -n true 2> /dev/null; then
      sudo "${SCRIPT_DIR}/install_python_venv_and_libs.sh" "${PY_VENV}" \
        || fail "The Python libraries could not be installed (messages above). Fix it, then run this script again."
    else
      to_do "As an administrator: sudo ${SCRIPT_DIR}/install_python_venv_and_libs.sh ${PY_VENV}"
    fi
  fi

  if changed src/main/py/server3.py; then
    step "Web server (server3.py changed: it must be restarted)"
    if [ -f "${WEB_SERVICE_FILE}" ]; then
      if sudo -n systemctl restart "${WEB_SERVICE}" 2> /dev/null; then
        printf -- "Web server restarted.\n"
      else
        to_do "As an administrator: sudo systemctl restart ${WEB_SERVICE}"
      fi
    elif [ -f "${SYNOLOGY_LAUNCHER}" ]; then
      to_do "As an administrator: sudo ${SYNOLOGY_LAUNCHER} restart"
    else
      to_do "Restart the web server (or this computer): stop the process '${PY_VENV}/bin/python3 ... server3.py' of" \
            "${WEB_USER}, then start it as at boot."
    fi
  fi

  step "Copies run by root"
  local stale="" file
  # The watchdog's (install.sh's instructions): root runs them, never the repository's files
  for file in watchdog_gpio.py utils.py; do
    if [ -f "${WATCHDOG_COPIES}/${file}" ] && ! cmp -s "${WATCHDOG_COPIES}/${file}" "src/main/py/${file}"; then
      stale="${stale} ${SCRIPT_DIR}/src/main/py/${file}"
    fi
  done
  if [ -n "${stale}" ]; then
    to_do "The watchdog's copies differ from this version. As an administrator: sudo install -o root -g root -m 644" \
          "${stale# } ${WATCHDOG_COPIES}/ ; then restart the watchdog (or this computer)."
  fi
  # The web server's launcher on a Synology NAS: its first lines hold the paths of this NAS, the rest must be the same
  if [ -f "${SYNOLOGY_LAUNCHER}" ]; then
    local paths='/^(WEB_USER|PY_VENV|SERVER|WORK_DIR|LOG_FILE)=/d'
    if ! diff -q <(sed -E "${paths}" "${SYNOLOGY_LAUNCHER}") \
                 <(sed -E "${paths}" bin/susanoo_WeatherStation_startWebServer.sh) > /dev/null 2>&1; then
      to_do "${SYNOLOGY_LAUNCHER} differs from bin/susanoo_WeatherStation_startWebServer.sh. As an administrator:" \
            "copy it again, set its paths (its first lines) as in the old copy, then: sudo ${SYNOLOGY_LAUNCHER} restart"
      stale="yes"
    fi
  fi
  [ -n "${stale}" ] || printf -- "Nothing to copy.\n"

  if changed bin/susanoo_WeatherStation_template.conf bin/susanoo_WeatherStation_Web_template.conf; then
    to_do "The config templates changed: compare them with your configs (new settings?):" \
          "git -C ${SCRIPT_DIR} diff ${LAST:0:7} ${NOW:0:7} -- bin/susanoo_WeatherStation_template.conf" \
          "bin/susanoo_WeatherStation_Web_template.conf"
  fi

  git config susanoo.updated "${NOW}"
  step "Done: version $(git describe --tags --always)"
  if [ -n "${TO_DO}" ]; then
    printf -- "Still to do by hand:\n%s" "${TO_DO}"
  else
    printf -- "Nothing left to do.\n"
  fi
}

main "$@"
