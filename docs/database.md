# Database

A MariaDB database (`weather_station` by default, `[DATABASE]` section of the config file), the same on each station: a Raspberry Pi or the master (e.g. a NAS). Its tables are created by `bin/db_initialization1_tables.sql` (with example sensors in `bin/db_initialization2_data.sql`), then changed by the migrations of `bin/db_migrations/`, which `bin/db_migrate.sh` applies and records in `schema_migrations`. `bin/db_check.sh` checks them (see below).

```mermaid
erDiagram
    sensors ||--o{ raw_measures : "measures"
    sensors ||--o| captures : "latest pictures"
    sensors }o--o{ graph_colour_bands : "graph_colour_scale = scale"
    sensors ||--o{ consolidated_measures : "unused"

    sensors {
        VARBINARY(10) name PK "short name, e.g. temp_ext"
        TINYINT priority "0 to 100, the higher the first"
        TEXT sensor_label "name shown on the pages"
        TINYINT decimals
        BOOLEAN cumulative "a running total, e.g. rain since midnight"
        TEXT unit
        TEXT consolidated "unused"
        TEXT sensor_type "how it is read"
        DOUBLE graph_min_range "004"
        VARCHAR(16) graph_colour_scale "004"
        VARCHAR(16) graph_kind "005: NULL for a line, direction"
        DOUBLE graph_floor "006"
        DOUBLE graph_ceiling "006"
        VARCHAR(32) home_group "008"
    }
    raw_measures {
        INTEGER epochtimestamp UK "seconds since 1970-01-01 UTC"
        REAL measure
        VARBINARY(10) sensor FK, UK "one measure per sensor and second (010)"
        BOOLEAN synchronised "copied by the master"
    }
    captures {
        VARBINARY(10) sensor_name "the camera"
        TINYTEXT filepath_last "latest picture"
        TINYTEXT filepath_data "latest picture with visible data"
    }
    graph_colour_bands {
        INT id PK
        VARCHAR(16) scale "e.g. outdoor_temp"
        DOUBLE from_value "NULL: no lower bound"
        DOUBLE to_value "NULL: no upper bound"
        VARCHAR(32) colour "CSS colour"
    }
    consolidated_measures {
        INTEGER minepochtime
        INTEGER maxepochtime
        INTEGER num_values
        REAL min_value
        REAL max_value
        REAL mean_value
        REAL total_values
        VARBINARY(10) sensor
        INTEGER period "seconds"
    }
    schema_migrations {
        VARCHAR(255) version PK "file name of the migration"
        TIMESTAMP applied_at
    }
```

The numbers 004 to 008 are the migrations that added the columns; 009 made the sensor names 10 bytes long and added the primary key of `sensors` and the foreign key of `raw_measures` where they were missing; 010 added the unique key `(sensor, epochtimestamp)` of `raw_measures`.

## Tables

- **`sensors`**: one row per sensor or camera, written by hand (SQL). The master's synchronisation only fills in a label, decimals, unit... that it is missing, from the station measuring the sensor.
  - `sensor_type`: how the data collector reads it, e.g. `temperature`, `camera`, `remote:<address>` (copied from another station), `weatherlink:<station>:<field>` (a Davis station read from the WeatherLink cloud).
  - `priority`: order of the home page's tiles, the higher the first. Above 70 in bold, a group whose sensors are all below 35 folded, hidden at 10 or below.
  - The `graph_*` columns: how the graphs draw it (smallest height of the scale, background colour bands, directions as dots, bottom and top of the scale). `home_group`: its group on the home page (`outdoor`, `sun`, `wind`, `rain`, `technical` or any other name).
- **`raw_measures`**: every measure (one a minute per sensor of a Raspberry Pi, one per record of the WeatherLink cloud: every 15 minutes with a free subscription), all the history kept: 17.6 million rows on the NAS for 2020 to 2026, one per sensor and second: the unique key of the migration 010 refuses a second one, whatever writes it. Before storing a measure, the collector reads the values already stored at its second (`src/main/py/measures_store.py`): the same value is not stored again, another value is kept in `conflicting_measures.tsv` (in the repository folder), both logged as errors. The pages reduce them in SQL when they read them (averages per pixel column of a graph, per line of an export). Indexes:
  - `sensor_epoch_unique (sensor, epochtimestamp)` (010): unique. A secondary index: the table has no primary key (adding one would rebuild it, hours on the NAS), and `sensor` and `epochtimestamp` may be NULL (a measure without time is never a duplicate);
  - `epoch_bindex (epochtimestamp)`;
  - `sensor_sync_epoch (sensor, synchronised, epochtimestamp)` (002): the rows a master has not copied yet;
  - `sensor_epoch_measure (sensor, epochtimestamp, measure)` (003): the graphs and the export read this index only, not the table.
- **`captures`**: the paths of the latest pictures of each camera (the pictures themselves are files).
- **`graph_colour_bands`**: the background bands of the graphs by value, by scale (`outdoor_temp`, `pressure`, `humidity`, `uv_index`, `battery`), chosen per sensor by `sensors.graph_colour_scale`.
- **`consolidated_measures`**: planned for downsampled history, unused (`consolidate_from_raw()` is unfinished and off): empty.
- **`schema_migrations`**: the migrations applied.

## Checks

`bin/db_check.sh`, run as the data-collector user, reports without changing anything:
- the keys of the tables and the migrations not applied yet;
- the measures of each sensor: of sensors missing from `sensors`, without time, before 2000 or in the future;
- the duplicates: a sensor measured more than once in the same second (not searched once the unique key of the migration 010 makes them impossible).

`bin/db_check.sh --fix` then keeps one measure per sensor and second: the value of identical duplicates, the average of different ones, whose rows it first writes to `~/db_check_merged_<date>.tsv`.

Run on 2026-12-09, before the migration 009 gave the stations the same tables. Older versions of these scripts had created them, some were changed by hand: names of 10 bytes, no primary key on grangette's `sensors`, the foreign key on tilleul only.

| | NAS (master) | tilleul | grangette |
|---|---|---|---|
| Measures | 21.3 million | 3.0 million | 5.3 million |
| Duplicates removed | 3 653 811 | 754 | 119 |
| Seconds averaged (different values) | 303 | 39 | 72 |

- **NAS:** its synchronisation had copied again measures of the Raspberry Pis (none since 2026-11-27). There, the merge took 96 minutes (with `PAUSE=2`) and the migration 009 31 minutes (an index rebuild on MariaDB 10.11), the pages slow meanwhile.
- **tilleul:** around its daily restart (07:04).
- **Different values:** some include a faulty reading (e.g. 630.69 and 1087.68 hPa in the same second), whose average is no more plausible.

Run again on 2026-12-13, before the migration 010, the collectors of the three stations storing through `measures_store.py`: keys aligned, no duplicate (NAS: 17.7 million measures, 11 minutes; grangette: 5.3 million, 1 minute; tilleul: 3.0 million, 51 seconds).

The NAS also has a view `raw_measures_last` that nothing uses.
