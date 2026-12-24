#!/usr/bin/env bash
set -e
# set -x

# Creates the web root of the web server (~WEB_USER/public_html/) with links to the pages of this repository.
# Run it as the data-collector user, owner of this repository; again after a 'git pull' that adds pages.
#
# Security model, the reasons for the owners and rights below:
# - The web server is exposed to the internet. It runs as WEB_USER, which can only read: its web root and the
#   code it runs belong to the collector user. A flaw in a page then cannot change any page, nor the collector's
#   code (run every minute by cron), nor anything else. So never make WEB_USER the owner of these files, nor a
#   member of an administrators / sudo group (on a Synology NAS, 'administrators' can write nearly every shared
#   folder and use sudo).
# - The collector user owns the code the links point to: owning the web root as well gives it no extra power, and
#   lets it add the links of new pages without root. Only the first creation of the folders needs root: where
#   the collector user cannot use sudo (e.g. a Synology NAS), an administrator runs this script once with sudo.
# - WEB_USER needs read access to the repository (pages, captures). On a Synology NAS, the home folders have
#   ACLs: give WEB_USER the Read permission on the repository folder (File Station > Properties > Permission,
#   applied to this folder, sub-folders and files). On Raspberry Pi OS (Bookworm and later), home folders are
#   private (700): 'chmod o+x' the collector's home so that WEB_USER can reach the repository; keep the
#   collector's config private (600, see create_web_db_account.sh).
# - The database: see create_web_db_account.sh (read-only account and private config for the web server).
# - Nothing logs in as WEB_USER, which therefore needs no shell: on a remote station, the master copies the
#   pictures through an account dedicated to it, which may only read them (create_capture_sync_account.sh).

# Check if the script has received exactly 2 arguments
if [ "$#" -ne 2 ]; then
    printf -- "Error: This script requires 2 arguments.\n"
    printf -- "Usage: %s INSTALLER_HOME WEB_USER\n" "$0"
    printf -- "\n"
    printf -- "INSTALLER_HOME is the \${HOME} folder of the data-collector user (eg.: /home/pi).\n"
    printf -- "WEB_USER is the user who run the web server (eg.: web)\n"
    exit 1
fi

L_SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
L_HOME="$1"
L_WEB_USER="$2"

source "${L_SCRIPT_DIR}/helper_functions.sh"

# TODO Create a variable that replaces '${L_HOME}/../${L_WEB_USER}' by direct '${HOME_WEB_USER}' (without '..')
L_WEB_HOME="${L_HOME}/../${L_WEB_USER}"
L_WEB_ROOT="${L_WEB_HOME}/public_html"
# This repository, whatever the name of its folder (e.g. ~/susanoo_WeatherStation, git clone's default)
L_REPOSITORY=$(dirname "${L_SCRIPT_DIR}")
L_PAGES="${L_REPOSITORY}/src/main/py/public_html"
L_OWNER=$(ls -ld "${L_REPOSITORY}" | awk '{print $3}')  # the collector user
L_SCRIPT="${L_SCRIPT_DIR}/create_server_pages.sh"  # not $0: install.sh sources this script
if [ "$(id -u)" -eq 0 ] && [ "${L_OWNER}" != "root" ]; then
    # Run by an administrator with sudo: root only creates the folders, the links are created as their owner.
    # Debian 12 / Raspberry Pi OS Bookworm create private home folders (700): the owner needs the traverse right
    # (x, without listing) on the web user's one to reach the web root. Only when missing: on a Synology NAS,
    # chmod may replace the ACL of the folder.
    sudo -H -u "${L_OWNER}" test -x "${L_WEB_HOME}" || chmod o+x "${L_WEB_HOME}"
    mkdir -p "${L_WEB_ROOT}/html"
    chown "${L_OWNER}" "${L_WEB_ROOT}" "${L_WEB_ROOT}/html"
    chmod 755 "${L_WEB_ROOT}" "${L_WEB_ROOT}/html"
    printf -- "Folder '%s' owned by '%s', read-only for '%s'\n" "${L_WEB_ROOT}" "${L_OWNER}" "${L_WEB_USER}"
    exec sudo -H -u "${L_OWNER}" bash "${L_SCRIPT}" "${L_HOME}" "${L_WEB_USER}"
fi
if [ "$(id -un)" != "${L_OWNER}" ]; then
    printf -- "Run this script as '%s', owner of the repository (e.g.: sudo -u %s %s %s %s)\n" \
        "${L_OWNER}" "${L_OWNER}" "${L_SCRIPT}" "${L_HOME}" "${L_WEB_USER}"
    exit 1
fi
if [ ! -x "${L_WEB_HOME}" ] || [ ! -d "${L_WEB_ROOT}/html" ] || [ ! -w "${L_WEB_ROOT}" ] \
        || [ ! -w "${L_WEB_ROOT}/html" ]; then
    # First time (or a web root created by an older version of this script, owned by root): needs root. The
    # traverse right on the web user's home: see above
    if ! { { [ -x "${L_WEB_HOME}" ] || sudo chmod o+x "${L_WEB_HOME}"; } &&
           sudo mkdir -p "${L_WEB_ROOT}/html" &&
           sudo chown "${L_OWNER}" "${L_WEB_ROOT}" "${L_WEB_ROOT}/html" &&
           sudo chmod 755 "${L_WEB_ROOT}" "${L_WEB_ROOT}/html"; }; then
        printf -- "Could not create '%s' with sudo: run this script once as root (sudo %s %s %s)\n" \
            "${L_WEB_ROOT}" "${L_SCRIPT}" "${L_HOME}" "${L_WEB_USER}"
        exit 1
    fi
    printf -- "Folder '%s' created, owned by '%s', read-only for '%s'\n" "${L_WEB_ROOT}" "${L_OWNER}" "${L_WEB_USER}"
fi

create_link "${L_PAGES}/captures.json.py" "${L_WEB_ROOT}/captures.json"
create_link "${L_PAGES}/index.html.py" "${L_WEB_ROOT}/index.html"
create_link "${L_PAGES}/favicon.ico" "${L_WEB_ROOT}/favicon.ico"
create_link "${L_PAGES}/graph.svg.py" "${L_WEB_ROOT}/graph.svg"
create_link "${L_PAGES}/measures.json.py" "${L_WEB_ROOT}/measures.json"
create_link "${L_PAGES}/thumbnails.json.py" "${L_WEB_ROOT}/thumbnails.json"
create_link "${L_PAGES}/export.html.py" "${L_WEB_ROOT}/export.html"
create_link "${L_PAGES}/export.csv.py" "${L_WEB_ROOT}/export.csv"
create_link "${L_PAGES}/html/capture.html" "${L_WEB_ROOT}/html/capture.html"
create_link "${L_PAGES}/html/health.html" "${L_WEB_ROOT}/html/health.html"
create_link "${L_PAGES}/html/graph.html" "${L_WEB_ROOT}/html/graph.html"
create_link "${L_PAGES}/html/graph.js" "${L_WEB_ROOT}/html/graph.js"
create_link "${L_PAGES}/health.json.py" "${L_WEB_ROOT}/health.json"
create_link "${L_PAGES}/html/favicon.ico" "${L_WEB_ROOT}/html/favicon.ico"
create_link "${L_PAGES}/html/favicon.svg" "${L_WEB_ROOT}/html/favicon.svg"
create_link "${L_PAGES}/html/script.js" "${L_WEB_ROOT}/html/script.js"
create_link "${L_PAGES}/html/styles.css" "${L_WEB_ROOT}/html/styles.css"
create_link "${L_PAGES}/html/undefined_4x3.png" "${L_WEB_ROOT}/html/undefined_4x3.png"

create_link "${L_REPOSITORY}/captures" "${L_WEB_ROOT}/captures"

# Links to pages removed from the repository (e.g. disk.json, replaced by health.json): removed too, else the server
# would answer them with an error. Only those pointing into the repository's pages: the web root is not ours alone
for L_LINK in "${L_WEB_ROOT}"/* "${L_WEB_ROOT}"/html/*; do
    if [ -L "${L_LINK}" ] && [ ! -e "${L_LINK}" ]; then
        case "$(readlink "${L_LINK}")" in
            "${L_PAGES}"/*)
                rm -f "${L_LINK}"
                printf -- "Link '%s' removed: its page is no longer in the repository\n" "${L_LINK}"
                ;;
        esac
    fi
done
printf -- "Links created in '%s' pointing to adequate folder '%s'\n" "${L_WEB_ROOT}" "${L_REPOSITORY}/..."
