#!/usr/bin/env bash
# Creates, on a remote station (a Raspberry Pi), the account through which the master station (e.g. the NAS)
# copies its pictures, and lets the master's ssh key do nothing else than read the captures folder. Run it as
# root on the remote station; run it again to replace the key (e.g. a new key on the master).
#
# Why:
# - The master copies the pictures with rsync over ssh, logged in as `rsync_user` (the [remote:<host>] section
#   of its config). It used to log in as the web user, which then needed a shell: the web user is exposed to
#   the internet and must have none (see create_server_pages.sh).
# - The master's key only runs 'rrsync -ro' on the captures folder; 'restrict' also forbids port, agent and X11
#   forwarding and a terminal. A stolen key, or a flaw on the master, can then neither write on this station,
#   nor read anything else on it, nor open a shell. FROM limits the key to the master's address as well.
# - The account has no password (key only) and no group with rights. Its home folder and authorized_keys belong
#   to root: it cannot lift its own restrictions. It has a shell (/bin/sh) only because sshd runs the forced
#   command through it.
#
# Usage: sudo bin/create_capture_sync_account.sh MASTER_PUBLIC_KEY_FILE
#   MASTER_PUBLIC_KEY_FILE  public key of the master's collector user, copied from the master (e.g. on the NAS:
#                           ~meteo/.ssh/id_rsa.pub, or id_ed25519.pub)
# Environment:
#   SYNC_USER  account to create (default meteo-sync)
#   CAPTURES   folder of the pictures (default: captures/ of this repository)
#   FROM       address(es) of the master, e.g. 192.168.1.10 (default: any; see 'from=' in 'man authorized_keys')
# Then, on the master, in the [remote:<this station>] section of its collector's config:
#   rsync_user = <SYNC_USER>
#   captures_folder = .
set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
SYNC_USER="${SYNC_USER:-meteo-sync}"
CAPTURES="${CAPTURES:-$(dirname "${SCRIPT_DIR}")/captures}"
FROM="${FROM:-}"

# Comment (GECOS field) of the accounts made by this script: the only existing accounts it changes
MARK="susanoo pictures copy (bin/create_capture_sync_account.sh)"

fail() { printf -- "%s\n" "$1" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "Run this script as root: sudo $0 MASTER_PUBLIC_KEY_FILE"
[ "$#" -eq 1 ] && [ -r "$1" ] || fail "Usage: sudo $0 MASTER_PUBLIC_KEY_FILE (a readable public key file)"
# Checked: they are written into authorized_keys, where a quote would end the options
KEY_PATTERN='^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-[a-z0-9@.-]+) [A-Za-z0-9+/=]+( [^"]*)?$'
KEY=$(grep -v -E '^[[:space:]]*(#|$)' "$1" || true)
[ "$(printf -- "%s\n" "${KEY}" | wc -l)" -eq 1 ] && [[ "${KEY}" =~ ${KEY_PATTERN} ]] \
    || fail "'$1' must hold one ssh public key (e.g. ssh-ed25519 AAAA... meteo@master)"
[[ "${SYNC_USER}" =~ ^[a-z_][a-z0-9_-]*$ ]] || fail "Invalid SYNC_USER: '${SYNC_USER}'"
[[ "${CAPTURES}" =~ ^/[A-Za-z0-9._/-]+$ ]] && [ -d "${CAPTURES}" ] || fail "Invalid CAPTURES folder: '${CAPTURES}'"
[ -z "${FROM}" ] || [[ "${FROM}" =~ ^[A-Za-z0-9.:,*?/!-]+$ ]] || fail "Invalid FROM: '${FROM}'"

# rrsync: /usr/bin/rrsync since rsync 3.2.4 (e.g. Raspberry Pi OS Bookworm). Older versions only ship it among
# rsync's documentation (a perl script): installed then as /usr/local/bin/rrsync, owned by root.
RRSYNC=$(command -v rrsync || true)
if [ -z "${RRSYNC}" ]; then
    RRSYNC=/usr/local/bin/rrsync
    if [ -f /usr/share/doc/rsync/scripts/rrsync.gz ]; then
        zcat /usr/share/doc/rsync/scripts/rrsync.gz > "${RRSYNC}.tmp"
    elif [ -f /usr/share/doc/rsync/scripts/rrsync ]; then
        cp /usr/share/doc/rsync/scripts/rrsync "${RRSYNC}.tmp"
    else
        fail "rrsync not found: install rsync (sudo apt install rsync)"
    fi
    chmod 755 "${RRSYNC}.tmp"
    mv -f "${RRSYNC}.tmp" "${RRSYNC}"
    printf -- "Installed %s\n" "${RRSYNC}"
fi

if id "${SYNC_USER}" > /dev/null 2>&1; then
    # Only an account made by this script (its mark): never take over the home folder and the keys of another
    # account, e.g. SYNC_USER=pi, web or root by mistake. Their home may belong to root too (root, daemon, bin...)
    [ "$(id -u "${SYNC_USER}")" -ne 0 ] && [ "$(getent passwd "${SYNC_USER}" | cut -d: -f5)" = "${MARK}" ] \
        || fail "Account '${SYNC_USER}' exists and was not made by this script: choose another SYNC_USER"
    printf -- "Account '%s' already exists: its key is replaced\n" "${SYNC_USER}"
else
    # Locked password: logins with the key only
    useradd --create-home --shell /bin/sh --comment "${MARK}" "${SYNC_USER}"
    printf -- "Account '%s' created\n" "${SYNC_USER}"
fi
for group in sudo adm administrators; do
    if id -nG "${SYNC_USER}" | tr ' ' '\n' | grep -q -x "${group}"; then
        printf -- "WARNING: '%s' is in group '%s': remove it, it must have no rights.\n" "${SYNC_USER}" "${group}"
    fi
done

SYNC_HOME=$(getent passwd "${SYNC_USER}" | cut -d: -f6)
chown root:root "${SYNC_HOME}"
chmod 755 "${SYNC_HOME}"
install -d -o root -g root -m 755 "${SYNC_HOME}/.ssh"
printf -- 'restrict%s,command="%s -ro %s" %s\n' "${FROM:+,from=\"${FROM}\"}" "${RRSYNC}" "${CAPTURES}" "${KEY}" \
    > "${SYNC_HOME}/.ssh/authorized_keys.tmp"
chmod 644 "${SYNC_HOME}/.ssh/authorized_keys.tmp"
mv -f "${SYNC_HOME}/.ssh/authorized_keys.tmp" "${SYNC_HOME}/.ssh/authorized_keys"
printf -- "Its ssh key may only read %s (%s -ro)%s\n" "${CAPTURES}" "${RRSYNC}" "${FROM:+, from ${FROM}}"

# The pictures belong to the collector user: the account reads them as 'others'
if ! su -s /bin/sh -c "test -r '${CAPTURES}' && test -x '${CAPTURES}'" "${SYNC_USER}"; then
    printf -- "WARNING: '%s' cannot read %s: give 'others' the x right on the folders leading to it\n" \
        "${SYNC_USER}" "${CAPTURES}"
    printf -- "(install.sh does 'chmod o+x' on the collector's home folder).\n"
fi

cat << EOF

On the master, in the [remote:<this station>] section of its collector's config:
    rsync_user = ${SYNC_USER}
    captures_folder = .
Check it from the master, as its collector user (lists the camera folders):
    rsync --list-only ${SYNC_USER}@<this station>:./
Once the master copies the pictures this way, remove its key from the web user of this station
(~web/.ssh/authorized_keys), which then needs no shell either: sudo usermod --shell /usr/sbin/nologin web
EOF
