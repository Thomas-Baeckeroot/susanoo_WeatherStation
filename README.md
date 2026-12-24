# Susanoo weather station

A self-hosted weather station: Raspberry Pis (possibly a Pi Zero) with weather sensors and cameras, and a web site showing their values, graphs and pictures:
- the history of all the measures (a value per minute for each sensor);
- a home page of tiles (latest value and a 24 h graph) in groups, that each visitor may reorder, fold or hide in their own browser;
- interactive graphs (periods, zoom, values under the cursor);
- the latest pictures of the cameras;
- an export of the measures as an Excel or CSV file;
- a health page: the database, the latest measures and pictures, the disk, the processor;
- pages in 9 languages.

*Susanoo* (スサノオ) is the Shinto god of storms.

![WebServer capture](images/webserver-simple.jpg)

# Installation

With Raspberry Pi OS Lite, the current one advised (64-bit, Debian 13 "trixie"; older ones work too; the automatic tests run on Debian 13):
1. write it on a microSD card with [Raspberry Pi Imager](https://www.raspberrypi.com/software/) (in its settings: the station's name, your user, SSH), start the Raspberry Pi with it and log in to a console (or with SSH);
2. install git: `sudo apt install git`;
3. clone this repository: `git clone https://github.com/Thomas-Baeckeroot/susanoo_WeatherStation.git` (into `~/susanoo_WeatherStation`; any other folder works too);
4. run `~/susanoo_WeatherStation/install.sh` as that user (not with sudo: it uses sudo itself) and follow the instructions.

# Update

Run `~/susanoo_WeatherStation/update.sh` as the user who installed the station. It gets the new version, shows what changed ([release notes](CHANGELOG.md)), backs up the database before changing it, and ends with what is left to do by hand, if anything.

A station installed before version 1.0.0 gets `update.sh` with a first `git pull`: `cd <its folder> && git pull && ./update.sh`.

# Backup and restore

`bin/backup.sh` writes the database to a compressed file (`mysqldump_<database>_<date>.sql.gz`, in the home folder or the `BackupFolder` of the config): run it regularly (e.g. every night in the crontab) and keep the files on another disk. `bin/restore.sh <that file>`, as the user who installed the station, restores it, e.g. on a new microSD card after `install.sh`.

# Technical details

Sensor reading is written in **Python 3**, triggered every minute by **cron**.
The web server is **Python 3**, without third-party library for the graphs: SVG thumbnails drawn by the server,
interactive graph page (periods, zoom, values under the cursor) drawn in the browser.
Data is stored in a **MariaDB** database: [its tables](docs/database.md), checked by `bin/db_check.sh`.

![Temperature graph](images/graph.png)

Several Raspberry Pis can work together: a "master" copies the measures and pictures of the others,
e.g. to show the data of a remote Pi Zero on a Pi 4.
As much as possible, things have been kept simple so that the master can also be a NAS
(Synology DSxxx, etc.), getting values and pictures from remote Raspberry Pis.
On each remote station, `bin/create_master_db_account.sh <master's address>` and `bin/create_capture_sync_account.sh`
(instructions at their top) let the master read its measures and copy its pictures, and nothing else:

![WebServer 'advanced'](images/webserver-master.jpg)

A Davis station whose console gives no local access (e.g. the WeatherLink Console 6313) can also be read
from the WeatherLink cloud (example: `bin/db_weatherlink_sensors_example.sql`).

# GPIO pins used for my personal configuration...

Configuration is in `~/.config/susanoo_WeatherStation.conf` (section `[GPIO]`: watchdog LED, shutdown button),
in the scripts (constants at their top) or in table *sensors* of the database: each station may differ.

|                     |                         |     |     |                         |                   |
|--------------------:| -----------------------:|:---:|:---:|:----------------------- |:------------------|
|                     |                   3.3V  | ` 1`| ` 2`|  5V                     |                   |
|             Sensors |**SDA < I2C** /~~GPIO 2~~| ` 3`| ` 4`|  5V                     |                   |
|  Temp./humidity/... |**SCL < I2C** /~~GPIO 3~~| ` 5`| ` 6`|  GND                    |                   |
|                     |               **GPIO 4**| ` 7`| ` 8`|**GPIO 14** / UART > TXD |                   |
|                     |                    GND  | ` 9`| `10`|**GPIO 15** / UART > RXD |                   |
|                     |              **GPIO 17**| `11`| `12`|**GPIO 18** / PCM > CLK  | Mvt detector (in) |
|                     |              **GPIO 27**| `13`| `14`|  GND                    |                   |
|                     |              **GPIO 22**| `15`| `16`|**GPIO 23**              |                   |
|                     |                   3.3V  | `17`| `18`|**GPIO 24**              |                   |
|                     | MOSI < SPI / **GPIO 10**| `19`| `20`|  GND                    |                   |
|                     | MISO < SPI /  **GPIO 9**| `21`| `22`|**GPIO 25**              | Watchdog LED - green blink (out)   |
|                     | SCLK < SPI / **GPIO 11**| `23`| `24`|**GPIO 7**               |                   |
|                     |                    GND  | `25`| `26`|**GPIO 8**               |                   |
|                     |                   ID SD | `27`| `28`|  ID SC                  |                   |
|                     |               **GPIO 5**| `29`| `30`|  GND                    |                   |
|         relay (out) |               **GPIO 6**| `31`| `32`|**GPIO 12**              | btn (in)          |
| relay (out) / distance sensor echo (in) |              **GPIO 13**| `33`| `34`|  GND                    |                   |
| CPU fan relay (out) / distance sensor trigger (out) |   FS < PCM / **GPIO 19**| `35`| `36`|**GPIO 16**              | btn (in)          |
|  IR lights relay (out) |              **GPIO 26**| `37`| `38`|**GPIO 20** / PCM > DIN  | btn (in)          |
|                     |                    GND  | `39`| `40`|**GPIO 21** / PCM > DOUT | Shutdown btn (in) |


The distance sensor (HC-SR04, level of the rainwater tank) is read by `src/main/py/hc_sr04.py` (RPi.GPIO, the mean of 20 pings).
The speed of sound depends on the air's temperature: without a temperature sensor on the station, 15 °C is assumed
(at 1 m, up to about 2.7 cm off between 0 and 30 °C).

# Licence

GNU General Public License v3: see [LICENSE](LICENSE).
