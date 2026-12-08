# Database

A MariaDB database (`weather_station` by default, `[DATABASE]` section of the config file), the same on each station: a Raspberry Pi or the master (e.g. a NAS). Its tables are created by `bin/db_initialization1_tables.sql` (with example sensors in `bin/db_initialization2_data.sql`), then changed by the migrations of `bin/db_migrations/`, which `bin/db_migrate.sh` applies and records in `schema_migrations`.

```mermaid
erDiagram
    sensors ||--o{ raw_measures : "measures"
    sensors ||--o| captures : "latest pictures"
    sensors }o--o{ graph_colour_bands : "graph_colour_scale = scale"
    sensors ||--o{ consolidated_measures : "unused"

    sensors {
        VARBINARY(8) name PK "short name, e.g. temp_ext"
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
        INTEGER epochtimestamp "seconds since 1970-01-01 UTC"
        REAL measure
        VARBINARY(8) sensor FK
        BOOLEAN synchronised "copied by the master"
    }
    captures {
        VARBINARY(8) sensor_name "the camera"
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
        VARBINARY(8) sensor
        INTEGER period "seconds"
    }
    schema_migrations {
        VARCHAR(255) version PK "file name of the migration"
        TIMESTAMP applied_at
    }
```

The numbers 004 to 008 are the migrations that added the columns.

## Tables

- **`sensors`**: one row per sensor or camera, written by hand (SQL). The master's synchronisation only fills in a label, decimals, unit... that it is missing, from the station measuring the sensor.
  - `sensor_type`: how the data collector reads it, e.g. `temperature`, `camera`, `remote:<address>` (copied from another station), `weatherlink:<station>:<field>` (a Davis station read from the WeatherLink cloud).
  - `priority`: order of the home page's tiles, the higher the first. Above 70 in bold, a group whose sensors are all below 35 folded, hidden at 10 or below.
  - The `graph_*` columns: how the graphs draw it (smallest height of the scale, background colour bands, directions as dots, bottom and top of the scale). `home_group`: its group on the home page (`outdoor`, `sun`, `wind`, `rain`, `technical` or any other name).
- **`raw_measures`**: every measure (one a minute per sensor of a Raspberry Pi, one per record of the WeatherLink cloud: every 15 minutes with a free subscription), all the history kept: 14 million rows on the NAS for 2020 to 2026. The pages reduce them in SQL when they read them (averages per pixel column of a graph, per line of an export). Indexes:
  - `epoch_bindex (epochtimestamp)`;
  - `sensor_sync_epoch (sensor, synchronised, epochtimestamp)` (002): the rows a master has not copied yet;
  - `sensor_epoch_measure (sensor, epochtimestamp, measure)` (003): the graphs and the export read this index only, not the table.
- **`captures`**: the paths of the latest pictures of each camera (the pictures themselves are files).
- **`graph_colour_bands`**: the background bands of the graphs by value, by scale (`outdoor_temp`, `pressure`, `humidity`, `uv_index`, `battery`), chosen per sensor by `sensors.graph_colour_scale`.
- **`consolidated_measures`**: planned for downsampled history, unused (`consolidate_from_raw()` is unfinished and off): empty.
- **`schema_migrations`**: the migrations applied.

## On the existing stations

Their tables were created by older versions of these scripts, or changed by hand. As checked on 2026-12-08:

| | SQL files | NAS (master) | tilleul | grangette |
|---|---|---|---|---|
| `sensors.name` | `VARBINARY(8)`, primary key | `VARBINARY(10)`, primary key | `VARBINARY(10)`, primary key | `VARBINARY(10)`, **no primary key** |
| `captures.sensor_name` | `VARBINARY(8)` | `VARBINARY(10)` | `VARBINARY(10)` | `VARBINARY(10)` |
| `sensors.priority`, `decimals` | `TINYINT` | `INT` | `TINYINT` | `INT` |
| Foreign key `raw_measures.sensor` → `sensors.name` | yes | no | yes | no |
| Other | | view `raw_measures_last` (unused) | | |

The names were widened for the camera `grangette` (9 characters).
