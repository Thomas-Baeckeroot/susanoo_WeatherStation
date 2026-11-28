# -*- coding: utf-8 -*-
"""
Commands copying the pictures of a remote station (a Raspberry Pi) to the master, with rsync over ssh.

The master logs into the remote with its ssh key, as the account `rsync_user` of the remote's [remote:<host>]
section in its config. On the remote, that account is dedicated to this copy (bin/create_capture_sync_account.sh):
its key only lets rsync read the captures folder (rrsync -ro). So a stolen key, or a flaw on the master, can
neither write on the remote nor read anything else there, nor open a shell. Under rrsync, paths are relative to
the folder it allows: `captures_folder = .`.

Older stations: the master logged in as the remote's web user, which then needed a shell (the web user, exposed
to the internet, must have none), with absolute paths. Still the default below, until every remote has its
dedicated account.

Kept free of the sensors' modules: tested in src/test/py/test_picture_sync.py.
"""

LEGACY_USER = "web"
LEGACY_CAPTURES_FOLDER = "/home/pi/meteo/captures"
# Run from cron: never prompt, and give up on a dead link (WiFi loss) within ~1 min instead of hanging until the
# TCP keepalive (2 h by default)
SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
               "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]
# rsync gives up after this long without any transfer: on a bad link, the next run (a minute later) goes on
IO_TIMEOUT_SECONDS = 60


def remote_settings(config, host):
    """(user, ssh port, captures folder as seen by that user) to copy the pictures of remote `host`."""
    section = "remote:" + host
    folder = config.get(section, "captures_folder", fallback=LEGACY_CAPTURES_FOLDER).strip()
    return (config.get(section, "rsync_user", fallback=LEGACY_USER).strip(),
            config.getint(section, "ssh_port", fallback=22),
            folder.rstrip("/") or ("/" if folder.startswith("/") else "."))


def relative_path(path):
    """`path` if it is a plain relative path (e.g. 'cam1/2026/11-28/cam1_2026-11-28Z12-34-56.jpg'), else None.

    The paths of the pictures come from the remote's database: a remote must not make the master write outside
    its captures folder ('../../.ssh/authorized_keys'), nor read outside the remote's one."""
    if not path or path.startswith("/") or "\\" in path:
        return None
    if any(part in ("", ".", "..") for part in path.split("/")):
        return None
    return path


def rsync_command(settings, host, source, destination, options):
    user, ssh_port, folder = settings
    return (["rsync"] + list(options) +
            ["--rsh", " ".join(["ssh", "-p", str(ssh_port)] + SSH_OPTIONS),
             "--timeout", str(IO_TIMEOUT_SECONDS),
             "%s@%s:%s/%s" % (user, host, "" if folder == "/" else folder, source),
             destination])


def last_picture_command(settings, host, picture, destination_file):
    """Copy of the newest picture alone (`picture` relative to the captures folder): shown at once on the index
    page, while the whole folder may take long to catch up after an outage."""
    return rsync_command(settings, host, picture, destination_file, ["--archive"])


def camera_folder_command(settings, host, camera, destination_folder):
    """Copy of the pictures of a camera that are missing on the master (size only: pictures never change).

    No overall time limit: catching up after a long outage may take hours (the values of the remotes are still
    synchronised meanwhile, see remote_sync_lock() in periodical_sensor_reading.py)."""
    return rsync_command(settings, host, camera + "/", destination_folder.rstrip("/") + "/",
                         ["--recursive", "--archive", "--verbose", "--compress", "--size-only", "--perms"])
