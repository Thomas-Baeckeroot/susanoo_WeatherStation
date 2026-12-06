# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

Self-hosted weather station for Raspberry Pi. Sensor reading runs every minute via cron; a Python web server serves SVG graphs and webcam captures. Data is stored in MariaDB. The codebase is designed to also run a "master" web server on a separate host (e.g. a Synology NAS) that aggregates data from one or more remote Pis.

## Install / run

This project is intended to be deployed on a Raspberry Pi (or compatible Linux); there is no linter configured; only the web server has tests (see "Tests" below).

- Full install (run on the Pi after cloning to `~/meteo`):
  - `./install.sh`, as the data-collector user (not with sudo: it uses sudo itself, and refuses to run as root) — interactive; prompts for the web-server user (default `web`), the data-collector user (default current user), and the Python venv path (default `/usr/local/share/susanoo-py-venv`). Calls `install_python.sh` and `install_python_venv_and_libs.sh`, installs `mariadb-server`, `libmariadb-dev`, `gpac`, and creates `~/meteo/captures/`.
- Database schema / seed:
  - `mysql -u root weather_station < bin/db_initialization1_tables.sql`
  - `mysql -u root weather_station < bin/db_initialization2_data.sql`
- Database migrations (schema changes after the initial setup): `bin/db_migrate.sh` as the data-collector user, after each `git pull`, on the NAS and on each Pi; `--status` lists applied / pending ones. It applies `bin/db_migrations/NNN_description.sql` in order and records them in the `schema_migrations` table. Migrations must be idempotent (`IF NOT EXISTS`) and, on big tables, non-blocking (`ALGORITHM=INPLACE, LOCK=NONE`). DB credentials for shell scripts come from `bin/db_config.sh` (reads `[DATABASE]` of the config, like the Python code). Test with disposable `mariadb:10.11` (NAS) and `mariadb:10.3` (Raspberry Pis, e.g. grangette: 10.3.39) Docker containers: migrations must work on both.
- Public-html symlink layout (must be re-run after pulling if links change):
  - `./bin/create_server_pages.sh "${HOME}" "${WEB_USER}"`, as the data-collector user (owner of the repository; on the NAS `sudo -u meteo …`) — creates `~${WEB_USER}/public_html/` (owned by that user, read-only for `${WEB_USER}`; only its first creation needs sudo) with symlinks pointing at `src/main/py/public_html/*.py` (the `.py` files are CGI scripts; the symlinks drop the `.py` so the server serves them as `index.html`, `graph.svg`, `captures.json`, etc.).
- Web server database access: `bin/create_web_db_account.sh [COLLECTOR_USER] [WEB_USER]`, run by an admin (Synology: `MYSQL='/usr/local/mariadb10/bin/mariadb -u root -p'`), gives the web server a SELECT-only MariaDB account with a random password in its own config (600), then makes the collector's config private (600).
- Pictures of a remote Pi, copied by the master: on the Pi, `sudo FROM=<master's address> bin/create_capture_sync_account.sh <master collector's public key file>` creates the account `meteo-sync`, whose ssh key may only read `captures/` (`restrict`, `rrsync -ro`); then `rsync_user = meteo-sync` and `captures_folder = .` in the master's `[remote:<pi>]` section. Remotes without these keys are still reached as `web` with absolute paths (the old way: `web` then needs a shell).
- Security model (reasons in the comments of `bin/create_server_pages.sh`): the web user, exposed to the internet, only reads. It owns nothing it runs, has no password nor login shell, is in no admin / sudo group (Synology: not in `administrators`), reads the repository through a Read ACL (Synology) and the database through its SELECT-only account. Scripts run by root (rc.d launcher) are root-owned copies, never links to the repository. The master copies a remote Pi's pictures as a dedicated account that may only read them, never as the web user.
- Run the sensor loop (cron, once per minute): `src/main/py/periodical_sensor_reading.py`.
- Run the web server: `bin/susanoo_WeatherStation_startWebServer.sh {start|stop|restart|status}` — installed as the Synology rc.d script `/usr/local/etc/rc.d/weatherStationWeb.sh`; runs the venv's `python3 src/main/py/server3.py` as the `web` user from `~web/public_html/`, restarts it if it dies. A `git pull` is enough for CGI scripts (re-run per request), but changes to `server3.py` need a `restart`.
- Config files (per user): `~/.config/susanoo_WeatherStation.conf` — separate copies exist for the data-collector user and the web-server user. Templates live at `bin/susanoo_WeatherStation_template.conf` and `bin/susanoo_WeatherStation_Web_template.conf`.

## Tests

- `src/test/py/test_server3.py`: stdlib `unittest` integration tests of `server3.py` (Python 3.8 compatible, no extra dependency). Each test starts the real server in a temporary HOME with fake CGI scripts: parallel requests, HTTP `Range`, complete large CGI output, CGI scripts using the server's venv python, disconnection logging, exit on missing modules, SIGTERM.
- `src/test/py/test_chart.py`: graphs (`chart.py` buckets, chunks and sampling, scales, SVG) and the CGI scripts `graph.svg.py` / `measures.json.py` run in-process with a fake DB cursor (no MariaDB nor pymysql needed; the cursor checks that queries survive pymysql's `%` formatting); graph settings (colour bands, minimum height of the scale, a database without migration 004).
- `src/test/py/test_captures.py`: `captures.json.py` in a temporary web root (camera / year / day folders, Synology `@eaDir` folders skipped, paths refused as camera name).
- `src/test/py/test_index.py`: the home page `index.html.py` with a fake database module (values, pictures, thumbnails, escaping of what may come from a remote); skipped without the `cgi` module (Python 3.13+ without `legacy-cgi`).
- `src/test/py/test_picture_sync.py`: the rsync commands copying a remote's pictures (`picture_sync.py`: settings, refused paths). The account itself (`bin/create_capture_sync_account.sh`, rrsync) was checked in disposable Debian buster / bullseye / bookworm containers (copies OK; no command, shell, write, read outside nor port forwarding).
- `src/test/py/test_weatherlink.py`: the Davis station read from the WeatherLink cloud (`weatherlink.py`): sensor types, unit conversions, fields of a real `/current` answer, the API secret only in a header and never in an error or log, one insert per record (not due / same record / new record), a failing station, the lock; fake HTTP opener and DB cursor (no network nor database).
- Run with the venv's python, from the repository root: `/usr/local/share/susanoo-py-venv/bin/python3 -m unittest discover -s src/test/py -v` (~7 s). `SERVER3=<path>` tests another copy of `server3.py`.

## TODO

- Tests for the CGI scripts (`index.html.py`, `graph.svg.py`, `captures.json.py`, `capture.html.py`) against a disposable MariaDB test database seeded from `bin/db_initialization*.sql` (e.g. a Docker `mariadb` container).
- Tests for `bin/backup.sh` (reads `[DATABASE]` from the config; fake `mysqldump` in PATH) and `bin/susanoo_WeatherStation_startWebServer.sh` (start / auto-restart / stop with temporary paths).
- Tests for the data collector (`periodical_sensor_reading.py`, `consolidate_from_raw()`, `copy_values_from_server()`) with the test database; sensors mocked.
- GitHub Action running the tests on each push (Python 3.8 to match the Synology).
- `bin/db_check.sh` (read-only report, later an optional `--fix`) to find inconsistencies in the big tables: duplicate `(sensor, epochtimestamp)` rows in `raw_measures` (the remote sync prefers duplicates to losses), measures for unknown sensors, timestamps in the future or before the station existed, physically implausible values per sensor type, long gaps per sensor, remote rows still `synchronised = false` long after, `captures` pointing to missing files. Once cleaned, a migration adding a UNIQUE key on `(sensor, epochtimestamp)` (+ `INSERT IGNORE` in the sync) would prevent new duplicates.
- Study how to never insert duplicates (the original design intent): today the remote sync accepts a duplicate when marking rows `synchronised` on the remote fails after the local commit, and `failed_request.py` may replay an INSERT that actually succeeded. Options: a UNIQUE key on `(sensor, epochtimestamp)` with `INSERT IGNORE` / `ON DUPLICATE KEY UPDATE` everywhere measures are inserted (local reading, remote sync, failed-request replay) — needs `db_check.sh` cleanup first and a check of the index cost on the NAS; or a sync that skips rows already present locally (e.g. only copying epochs above the local max per sensor).

## Architecture

Two cooperating Python processes share a MariaDB database; the web layer is a CGI tree of executable `.py` files, exposed through symlinks.

### Data-collector process (`periodical_sensor_reading.py`)
- Triggered every minute by cron. Reads each enabled row of the `sensors` table, dispatches by `sensor_type` to a function in `sensors_functions.py` (e.g. `value_cpu_temp`, `value_ext_temperature`, `value_sealevelpressure`, `take_picture`), and inserts into `raw_measures` (and `captures` for camera rows).
- Consolidation tables (`consolidated_measures`, per-sensor `consolidated{period}_measures_*`) are produced by `consolidate_from_raw()` for downsampled history. The `period` column is in seconds (e.g. 900 = 15 min).
- Master/slave aggregation: `copy_values_from_server()` pulls rows from a remote Pi defined under a `[remote:<host>]` section in the config file into the local DB, so a single web UI can display several stations. `rsync_pictures_from_server()` copies the remote's pictures with the rsync commands of `picture_sync.py` (newest picture first, then the camera folder).
- Davis station read from the WeatherLink cloud (`weatherlink.py`, for a console without local access such as the WeatherLink Console 6313): rows of `sensors` with `sensor_type` `weatherlink:<station>:<field>[@<lsid>]` (example: `bin/db_weatherlink_sensors_example.sql`), the API key / secret and station id in the `[weatherlink:<station>]` section of the collector's config (never in the repository). After the local measures (a slow internet never delays them), at most one API v2 call per station and run (`/current/{station-id}`): from `record_interval` after the oldest record used by its sensors (900 s for a free Basic subscription) until the new record is published, once per interval when the station is silent or after a failed call (next call time in `~/.susanoo-sync-locks/weatherlink_<station>.json`); values converted to °C / hPa / km/h / mm and stored with their record's time, a record already stored is skipped (no duplicates). Basic has no history: a record missed while the master or the internet is down is lost.
- Sensor configuration is split between two places: the `sensors` table (label, decimals, unit, type, consolidation period) and `~/.config/susanoo_WeatherStation.conf` (GPIO pin numbers, camera params, DB credentials, `SensorKnownAltitude`). Pin assignments for the maintainer's hardware are documented in `README.md`.

### Web server (`server3.py` + `src/main/py/public_html/`)
- `http.server.ThreadingHTTPServer` with a `CGIHTTPRequestHandler` subclass (HTTP `Range` support for static files, request/duration logging, 120 s client idle timeout, socket made blocking before running a CGI script); `kill -USR1 <pid>` dumps all thread stacks to `~/susanoo-web.faults.log`; `cgi_directories = ["/"]` so every `.py` under `public_html/` is treated as a CGI script. Default port `8080`, overridable via `[DEFAULT] WebServerPort` in the config file.
- The server expects to be started from the working directory containing `index.html`. `check_working_dir()` will `chdir` and recreate missing `*.py` → unsuffixed symlinks (`graph.svg.py` → `graph.svg`, etc.) if needed; the canonical setup is via `bin/create_server_pages.sh`.
- `public_html/db_module.py` is the DB access layer for the CGI scripts. **It deliberately copies `epoch_now`, `get_home`, `get_config` from `utils.py` rather than importing them** because the web user's `public_html/` is populated by symlinks to individual files, not the package — see the `# FIXME Not working because files here are linked (ln)` comment. Keep the two implementations in sync if you change `utils.py`.
- DB driver is `pymysql` (selected at `db_module.py` top via the `db_module = pymysql` alias; alternatives like `mariadb`, `psycopg2`, `mysql.connector` are commented in place).
- Graphs, without third-party library: `public_html/chart.py` (imported by the CGI scripts, found through the symlinks' real directory) reduces a sensor's measures in SQL to one bucket (average, min, max) per pixel column (`epochtimestamp DIV step`, nice steps, whole days beyond 3 h: local days of the server's time zone, the UTC offset added in SQL and reads split where the clocks change), reads periods over 30 days in 30-day chunks (else MariaDB scans every index entry of the sensor) and samples one measure per 10 min for daily buckets; it draws the SVG. `graph.svg` = index thumbnails (width < 350: line only) and a large SVG kept for old links; `measures.json` feeds the static page `html/graph.html` + `html/graph.js` (periods, previous / next, mouse zoom, values under the cursor, drawn in the browser; times in the browser's time zone). Migration 003's covering index `(sensor, epochtimestamp, measure)` makes these queries index-only.
- Graph settings per sensor (migration 004), read by `chart.graph_settings()` for the thumbnails, the large SVG and the graph page: `sensors.graph_min_range` (smallest height of the value scale, in the sensor's unit: a calm day of pressure stays flat) and `sensors.graph_colour_scale`, the name of pale background bands by value in `graph_colour_bands` (e.g. `outdoor_temp` for `temp_ext`; per sensor, not per unit, as CPU temperatures are in °C too). Edited with SQL on the master (examples in the migration), not copied from the Pis by the remote sync; without the migration, graphs are drawn as before.
- New pages need their symlinks in the web root (re-run `bin/create_server_pages.sh` as the data-collector user, no root needed): `index.html.py` links thumbnails to `html/graph.html` only once it and `measures.json` exist there, else to the large `graph.svg`.

### Auxiliary processes
- `video_capture_on_motion.py` — separate daemon listening on the GPIO motion sensor; records video via `MP4Box`.
- `watchdog_gpio.py` — blinks the watchdog LED and handles the shutdown button (GPIO pins from `[GPIO]` section of the config).
- `start_cpu_fan.py` — relay control for the CPU fan.
- `bin/weather_station_notifier.sh` — email alerts via `msmtp`; needs `~/.msmtprc` (template at `bin/.msmtprc-template`).
- `bin/remove-oldest-captures.sh` — disk-pressure cleanup of `captures/`.

### Important shape constraints
- Sensor names are `VARBINARY(8)` in MariaDB. Code that reads the `sensors` table (e.g. `copy_values_from_server`) must `.decode('ascii')` before string use.
- The `raw_measures.synchronised` flag exists for master/slave replication: the slave inserts rows with `synchronised = false`, the master reads and flips them after import.
- Logs are written to `~/susanoo-data.log` (collector) and `~/susanoo-web.log` (web server). Both processes call `logging.basicConfig(filename=...)` at import time, so changing the log destination requires editing each entrypoint.

### Submodule
- `src/lib/Adafruit_Python_BMP` is a git submodule (BMP085 sensor library). Initialize with `git submodule update --init --recursive` after cloning.
