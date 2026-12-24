# Release notes

Newest first. `update.sh` shows the entries that are new to a station when it updates it: each one says what changed
for the users and, when there is one, what to do by hand.

---

### Version 1.1.0 (not released yet)

- A health page (`html/health.html`, linked at the bottom of the home page): the database, the latest measure of
  each sensor and the newest picture of each camera (more than an hour old: a problem), the disk of the pictures,
  the processor's temperature and load, the time since the system started.
- Raspberry Pi OS Bookworm and Trixie (the current one, 64-bit): the camera takes its pictures with `rpicam-still`
  (installed by `install.sh`; the settings of its `[CAMERA:...]` section are kept), and the BMP085 / BMP180 and
  TSL2561 sensors find their I2C bus. The camera trap (`video_capture_on_motion.py`) still needs the older systems.
- A station's database restored from a backup (e.g. on a new microSD card): `bin/restore.sh <dump of backup.sh>`,
  without losing the measures already there.
- A master reading the measures of a remote station: `bin/create_master_db_account.sh <master's address>`, run on
  the remote station, gives it a read-only account and prints what to copy into the master's config (instead of
  instructions to follow by hand).
- `update.sh` on a station with Python 3.12 or older (Raspberry Pi OS 10 "buster": 3.7): the Python libraries no
  longer fail on `legacy-cgi`, only needed from Python 3.13; and the libraries already installed are no longer all
  upgraded (that compiled some, and failed, on older systems).

### Version 1.0.0 (2026-12-19)

The first version for stations other than the author's: installed by `install.sh`, updated by `update.sh`, its measures
never lost nor stored twice, its web site in 9 languages.

###### Features

- `update.sh`: a station updated in one command. It gets the new version, shows what changed (these notes), backs up
  the database before its migrations, links the new pages, and ends with what is left to do by hand, if anything.
- The repository may be cloned into any folder (git's default: `~/susanoo_WeatherStation`): nothing expects `~/meteo`
  nor `/home/pi` any more.
- Home page of tiles (latest value, 24 h graph) in groups, with the latest pictures of the cameras: each visitor may
  reorder, fold, hide and regroup them in their own browser.
- Interactive graphs (periods, zoom with the mouse, values under the cursor), pale colour bands by value, scales with a
  minimum height, a floor and a ceiling; wind directions as dots on a compass scale.
- Export of the measures as an Excel or CSV file: any sensors, any days, every minute, 10 minutes, hour or day.
- Pages in 9 languages (English, French, German, Spanish, Italian, Portuguese, Chinese, Japanese, Hindi): the site's
  language and title in the web server's config, each visitor may choose another language.
- A Davis station read from the WeatherLink cloud (e.g. a WeatherLink Console without local access).
- The level of a rainwater tank with an HC-SR04 distance sensor (the speed of sound from the temperature).
- Several stations together: a master (a Raspberry Pi or a Synology NAS) copies the measures and pictures of the
  others, and shows them all.
- Measures never lost nor stored twice: those the database cannot take wait in `failed_request.sql` and are stored
  later; a second value at the same second is kept apart, in `conflicting_measures.tsv`; both are logged as errors.
- Database: migrations (`bin/db_migrate.sh`), a check that changes nothing (`bin/db_check.sh`; `--fix` merges
  duplicates), backups (`bin/backup.sh`).
- Pictures: the day's pictures played in a loop, previous / next with the arrow keys; the oldest ones removed when the
  disk is more than 80 % full (`bin/remove-oldest-captures.sh`), never in vain: an error when something else fills it.

###### Bug Fixes

- `install.sh`: MariaDB is installed (it never was), the web server starts at boot as a systemd service (the copied
  start script did not work on a Raspberry Pi), the collector is added to the crontab, and an error stops the
  installation instead of being ignored. A new station reads its CPU temperature; its other sensors are examples to
  turn on (`bin/db_initialization2_data.sql`).
- Python 3.13 (Debian 13 "trixie", Raspberry Pi OS since 2025): the web server starts (legacy-cgi) and the BMP085
  library installs (from PyPI).
- Web server: requests served in parallel, pages much faster (indexes of the database, no chart library), no SQL
  injection nor path traversal.
- MariaDB 11.6 and later (11.8 on Debian 13 and Raspberry Pi OS Trixie): a measure stored meanwhile by another run of
  the collector no longer makes MariaDB refuse the whole batch (stored a minute later instead).

###### Security

- The web server, exposed to the internet, only reads: a read-only database account of its own, a user without
  password nor shell, pages owned by the collector's user.
- A master copies the pictures of a remote station through an account that may only read them.

###### Updating a station of version 0.0.9

1. `git pull` once, then `./update.sh` (it comes with that pull). It backs up the database and applies the migrations
   001 to 010: on a big database, from minutes to an hour or more. 009 refuses measures of sensors missing from the
   table `sensors`, 010 two measures of a sensor in the same second: `bin/db_check.sh` lists them,
   `bin/db_check.sh --fix` merges the duplicates; then `./update.sh` again.
2. As an administrator, the web server's read-only database account: `bin/create_web_db_account.sh`.
3. The web server's user no longer needs a shell: `sudo usermod --shell /usr/sbin/nologin web`. On a remote station
   whose pictures a master copies: `bin/create_capture_sync_account.sh` (instructions in it), then `rsync_user` and
   `captures_folder` in the station's section of the master's config.
4. If `/etc/rc.local` runs `watchdog_gpio.py` from the repository as root: run root-owned copies instead, as
   `install.sh` prints (`update.sh` then says when they need copying again).
5. Optional: `Language` and `Title` in `[DEFAULT]` of the web server's config.
6. No longer used: `svg.charts`, `pydevd` (`pip install pydevd` in the venv to debug), the `MeteoFolder` key of the
   config.

###### Known limitations

- Cameras: the `picamera` library only exists for Raspberry Pi OS Bullseye or older (32-bit, legacy camera stack): on
  Bookworm and later, the pictures fail, the rest works.
- Raspberry Pi OS 64-bit: the BMP085 and TSL2561 libraries may not find the I2C bus by themselves (not tested yet).
- Tested on the author's stations, Raspberry Pi OS (Raspbian) 10 "buster" on a Raspberry Pi 3 B+ and 4, and Synology
  DSM 7 (MariaDB 10.11); the automatic tests run on Debian 13 with MariaDB 10.11 and 10.3, the installation in a
  Debian 13 container.

---

### Version 0.0.9 (2023-11-18)

###### Features

- First version to be tagged
- camera parameters in config file

###### Bug Fixes

- Minor changes in installation script

###### Breaking Changes

- Server pages should be in folder `~/public_html/` now
  (Use `./bin/create_server_pages.sh "${HOME}" "${WEB_USER}"` to create required links, Eg. for Raspberry Pi install: `./bin/create_server_pages /home/pi web`)
- Config file name changed to susanoo_WeatherStation.conf . Use the below to rename it:

      mv ${HOME}/.config/meteo.conf ${HOME}/.config/susanoo_WeatherStation.conf
      WEB_USER=web
      sudo mv "${HOME}/../${WEB_USER}/.config/meteo.conf" "${HOME}/../${WEB_USER}/.config/susanoo_WeatherStation.conf"
