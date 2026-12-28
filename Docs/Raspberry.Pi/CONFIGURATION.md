# Pi configuration reference

Use this reference for the Pi receiver's JSON configuration.
[Validator](../../Raspberry.Pi/pendulum_pi/config.py) ·
[First installation](SETUP_CHECKLIST.md) · [Updates](INSTALL.md) · [ThingSpeak settings](THINGSPEAK.md) ·
[Nano tunables](../Development/Command_Interface_Contract.md)

## Loading, validation and application

Every command except `init` requires `--config PATH`. Missing keys receive the
`Settings` defaults below; unknown keys fail validation. The sole file-load
migration exception is retired `short_minutes` and `long_minutes`: they are
ignored, are absent from serialized settings and are rejected in current API
patches. No period EWMA state is retained. JSON booleans must be
`true` or `false`, integers must be integers rather than floats or booleans, and
numbers must be finite. Bounds below are inclusive. Numeric strings are not
coerced. The file must contain one JSON object.

`data_dir`, `runtime_dir` and non-null `archive_dir` accept nonempty paths. `~` is
expanded and relative paths resolve against the **configuration file's parent**,
not the process working directory. Loading resolves these paths; API saves based
on loaded settings retain resolved paths. `init` writes relative defaults.
Data and runtime must resolve to different directories. Archive must neither equal,
contain nor be contained by either data or runtime. Validation does not provision
hardware, verify a serial device, create an archive mount or test permissions.

Run `pendulum-pi check-config --config PATH` to validate and print the resolved
configuration without the administrator token. `GET /api/config` similarly omits
the token. Its `editable` array identifies the live fields; `nano_parameters`
lists the firmware tunable names, limits and descriptions. Nano current values
are read automatically after a validated connection and shown without a token;
the metadata defaults are not substituted for device readings. The dashboard
also shows commissioning values from the Nano's settings report, including
optical polarity and GNSS receiver settings. Change them through the
[Nano commissioning workflow](../Development/Firmware_Updates.md#persistent-settings).
An authenticated `POST /api/config` accepts only a nonempty patch of live Pi
settings. See the
[HTTP reference](HTTP_API.md#configuration).

**Live** fields can be changed through the dashboard. `pendulum-raw` checks
settings about twice a second, including logging, free-space reserve and
measurement settings saved with receipts. Enrichment checks about once a
second and reports `config_error` on failure. Both keep the last valid
settings. Storage reloads at each pass. Web requests read current settings,
including the token. Rotation and retention changes apply at the next
relevant check.

For **Restart** fields, [edit and validate the file](INSTALL.md#check-and-adjust-configuration)
first. Check [recording impact](SERVICES.md#what-a-restart-interrupts) before restarting.

- Restart `pendulum-raw` for the Nano port. Both `pendulum-raw` and
  `pendulum-acquire` read `queue_capacity` at startup.
- Restart `pendulum-web` for the listener address or port.
- Restart the affected `pendulum-sensors`, `pendulum-oled` or `pendulum-motion`
  worker for device settings. Enable flags require **Full activation**.
- Coordinate shared path changes across all services. Check mount availability,
  ownership and systemd write permissions, including for the archive.

## Connection, paths and web access

| Field         | JSON type | Default        | Allowed values / meaning                                 | Apply        |
| ------------- | --------- | -------------- | -------------------------------------------------------- | ------------ |
| `serial_port` | string    | `/dev/serial0` | Nonempty serial device path, maximum 512 characters      | Restart      |
| `baudrate`    | integer   | 115200         | Exactly 115200 baud                                      | Restart      |
| `data_dir`    | string    | `data`         | Recording and display-history root                       | Restart      |
| `runtime_dir` | string    | `runtime`      | Status snapshots, command queue/results and worker locks | Restart      |
| `web_host`    | string    | `127.0.0.1`    | Nonempty listener host/address, maximum 512 characters   | Restart      |
| `web_port`    | integer   | 8080           | 1024–65535                                               | Restart      |
| `api_token`   | string    | empty string   | 24–512 characters or empty to disable admin writes       | Next request |

`serial_port`, `web_host` and `api_token` reject characters with code points below
32. The installer enables LAN access by default.

For Nano USB capture, replace `/dev/serial0` with the Nano's observed
`/dev/serial/by-id/...` path. On the documented Pi wiring, gpsd uses
`/dev/serial0`. [Wiring](WIRING.md)

## Administrator token and network access

Anyone who can reach the server can monitor, download and add logbook entries.
Configuration changes and Nano control require the administrator token.
Read it privately in your SSH terminal and paste it into the dashboard’s
administrator field. The page keeps it in memory.

```sh
sudo python3 -c 'import json; print(json.load(open("/var/lib/pendulum/config.json"))["api_token"])'
```

Set `api_token` to an empty string to disable administrative changes.
Permitted Nano reads and same-origin logbook entries remain available.

HTTP sends recordings and the token unencrypted. Use a trusted network and
keep port 8080 off the public internet. For an encrypted SSH tunnel, set
`web_host` to `127.0.0.1`, restart `pendulum-web` and run this on your Mac.

```sh
ssh -N -L 8080:127.0.0.1:8080 USER@pendulum.local
```

Keep the terminal open and browse to `http://127.0.0.1:8080/`.

## Recording and storage

All `_mb` values below are **MiB** (multiples of 1,048,576 bytes). Byte thresholds
are bytes, and durations marked days are elapsed days. See
[STORAGE.md](STORAGE.md) for coordinated rotation, verified archive expiry,
pressure handling and archive provisioning.

| Field                        | JSON type      | Default   | Allowed values / meaning                                          | Apply   |
| ---------------------------- | -------------- | --------- | ----------------------------------------------------------------- | ------- |
| `logging_enabled`            | boolean        | true      | Enables recording; reception and loss accounting continue if off  | Live    |
| `flush_seconds`              | number         | 2.0       | 0.1–60 seconds between periodic syncs                             | Live    |
| `segment_bytes`              | integer        | 268435456 | 4096–4294967296; rotate at combined recording byte threshold      | Live    |
| `file_bytes`                 | integer        | 134217728 | 4096–1073741824; rotate when any recording file reaches threshold | Live    |
| `segment_seconds`            | number         | 604800.0  | 60–31536000 seconds; monotonic segment duration                   | Live    |
| `min_free_mb`                | integer        | 1024      | 0–1048576 MiB; filesystem reserve                                 | Live    |
| `storage_budget_mb`          | integer        | 8192      | 1–1048576 MiB; local data-root budget                             | Live    |
| `measurement_retention_days` | integer        | 90        | 1–36500 days after closure; PCSW/PCPS retention target            | Live    |
| `diagnostic_retention_days`  | integer        | 14        | 1–36500 days after closure; RAW/STS/PI retention target           | Live    |
| `summary_retention_days`     | integer        | 1825      | 1–36500 days after closure; SUMMARY retention target              | Live    |
| `replay_retention_days`      | integer        | 7         | 7–36500 days after closure; minimum replay archive age to expire  | Live    |
| `replay_expiry_enabled`      | boolean        | false     | Enable split replay expiry after live and restore verification    | File    |
| `archive_dir`                | string or null | null      | Existing writable archive root; null disables archive offload     | Restart |
| `storage_interval_seconds`   | number         | 60.0      | 1–86400 seconds between maintenance passes                        | Live    |
| `export_max_mb`              | integer        | 256       | 1–4096 MiB; conservative date-range export size ceiling           | Live    |
| `compression_enabled`        | boolean        | true      | Compress eligible closed recording files                          | Live    |
| `queue_capacity`             | integer        | 8192      | 32–65536 received events; bounded in-memory queue                 | Restart |

There is no validator requirement ordering `file_bytes` and `segment_bytes`, or
ordering retention horizons. Whichever rotation condition is met first rotates
the whole set. Size limits are application checks, not filesystem quotas.
Changing `compression_enabled` does not change an already verified archive's
file representation. Local recording retention requires a verified archive.
Storage reads `replay_expiry_enabled` from the configuration file each pass.
Replay expiry also requires approval from a verified full off-device backup.

## Display and derived history

| Field                    | JSON type      | Default | Allowed values / meaning                                          | Apply |
| ------------------------ | -------------- | ------- | ----------------------------------------------------------------- | ----- |
| `forecast_cycle_length`  | integer        | 0       | 0–120 periods; optional next-period repeating pattern             | Live  |
| `pps_holdover_seconds`   | integer        | 180     | 5–86400 seconds; maximum age for display PPS calibration holdover | Live  |
| `target_period_s`        | number or null | null    | 0.1–120 seconds; target used for displayed clock-rate comparison  | Live  |
| `optical_path_mm`        | number or null | null    | 0.001–100000 mm; effective travel while the beam is blocked       | Live  |
| `pivot_to_beam_mm`       | number or null | null    | 0.001–100000 mm; distance from the pivot to the optical crossing  | Live  |
| `history_retention_days` | integer        | 30      | 1–3650 days; derived display-history retention                    | Live  |
| `history_max_mb`         | integer        | 256     | 8–4096 MiB; derived history budget                                | Live  |

The dashboard, OLED and publisher use the same PPS-calibrated
300-period mean. The window length is fixed. See the
[display timebase](OBSERVATORY.md#period-rate-and-display-timebase) for filling,
holdover and recovery.

`forecast_cycle_length=0` disables the individual-period diagnostic in
`GET /api/status`. Set `1` for mean-only next-period prediction on a uniform
pendulum. For a repeating impulse pattern, use the measured number of full
periods in the pattern, up to 120. Pattern adaptation
uses a fixed 600-second half-life. Each forecast is frozen before the next period
arrives, then scored before learning from that observation. Changing cycle length
resets only the forecast. It never changes the primary mean or published rate.

A null target leaves gain/loss comparison unavailable. Under **Configuration →
Optical geometry**, enter effective blocked travel to estimate speed. Measure
entry-to-exit travel directly, or estimate it from the rod or flag width at the
beam plus the effective slit width. Enter the pivot-to-beam distance for
semi-amplitude as well, then select **Save optical geometry**. A station with
both fields blank retains the original seconds-pendulum model. The dashboard
saves revisions in `analysis-optical-calibration.sqlite3` in the data directory.
Each takes effect after the Nano journal's committed receipt frontier at the
save. The analysis-input writer attaches the applicable geometry to each
accepted capture, including captures processed later from the backlog. The
motion window starts fresh at the change. The raw Nano service continues
recording.

Stations with geometry already in `config.json` keep those dimensions as a
legacy fallback for captures that precede their first calibration revision.
[DATA_FORMAT.md](DATA_FORMAT.md#observatory-display-history)
owns history sampling, continuity and statistical semantics.

## Sensors and OLED

I²C addresses are **integers in JSON**, so enter decimal values rather than
hexadecimal literals or strings. For example `0x77` is 119 and `0x3D` is 61.

| Field                     | JSON type | Default | Allowed values / meaning                                | Apply           |
| ------------------------- | --------- | ------- | ------------------------------------------------------- | --------------- |
| `sensor_interval_seconds` | number    | 1.0     | 0.2–60 seconds; worker sampling interval                | Restart         |
| `sensor_stale_seconds`    | number    | 10.0    | 1–300 seconds; maximum age of last-good sensor readings | Restart         |
| `sensors_enabled`         | boolean   | true    | Enable the environmental sensor service                 | Full activation |
| `oled_enabled`            | boolean   | true    | Enable the OLED service                                 | Full activation |
| `motion_enabled`          | boolean   | true    | Enable the SEN0405 logger                               | Full activation |
| `motion_bus`              | integer   | 1       | 0–255. A value other than 1 selects a separate bus      | Restart         |
| `motion_address`          | integer   | 25      | 24 or 25 (`0x18` or `0x19`)                             | Restart         |
| `sensor_bus`              | integer   | 1       | 0–255; sensor I²C bus number                            | Restart         |
| `oled_bus`                | integer   | 1       | 0–255; OLED I²C bus number                              | Restart         |
| `bmp280_address`          | integer   | 119     | 118–119 (`0x76`–`0x77`)                                 | Restart         |
| `sht4x_address`           | integer   | 68      | 68–70 (`0x44`–`0x46`)                                   | Restart         |
| `oled_address`            | integer   | 61      | 60–61 (`0x3C`–`0x3D`)                                   | Restart         |
| `oled_contrast`           | integer   | 128     | 0–255; display contrast                                 | Restart         |

Full activation sets the enabled state of the sensor, OLED and motion
services from these flags and enables I²C recovery if any of them is `true`.
For a receiver with all three flags `false`, I²C-1 is optional. Enable I²C-1
before using full activation to add a peripheral later.
Keep `sensor_bus` and `oled_bus` at `1` for the
documented wiring. Set `motion_bus` to `0` only for [dedicated motion](MOTION_LOGGER.md).
[Hardware recovery on I²C-0](I2C_RECOVERY.md#dedicated-motion-recovery) is a separate opt-in.

`sensor_stale_seconds` must be at least `sensor_interval_seconds`. Valid address
ranges do not prove that the fitted device responds there. Per-device freshness
and missing-reading semantics are documented in
[measurement CSVs](DATA_FORMAT.md#measurement-csvs).

## Defaults versus generated installations

`pendulum-pi init --config PATH` refuses to overwrite an existing file. It writes
the defaults above but generates a random administrator token; `--lan` also sets
`web_host` to `0.0.0.0`. The generated relative `data` and `runtime` paths subsequently
resolve beside that configuration file.

The supplied [installer](../../Raspberry.Pi/deploy/install.sh) creates a missing configuration with
`data_dir=/var/lib/pendulum/data`, `runtime_dir=/run/pendulum`,
`web_host=0.0.0.0` and a generated administrator token. Its other shared settings
start at the defaults above, including `serial_port=/dev/serial0`. Existing
configuration is preserved. On first install,
[select the Nano USB port before activation](SETUP_CHECKLIST.md#4-set-the-usb-port-and-start-recording).
If you move the data or runtime directories, update the service units’ writable
paths and ownership as well.

A successful configuration save means the Pi file was validated and durably
replaced. It is distinct from a Nano command, its acknowledgement, and EEPROM
persistence; those are covered by [HTTP command handling](HTTP_API.md#nano-commands).


### Seven-day chart capacity

The history budget is disk storage, not a RAM allocation. The smaller of the
retention horizon and available cache space determines actual coverage. Measure
the cache growth rate on the intended installation and allow headroom for the
requested chart duration, retained motion fields and other disk users. Increasing
the budget does not guarantee a particular duration. The browser requests at
most 1,200 reduced observations per range.

Change `history_max_mb` live through configuration, or explicitly during
installation with `--history-max-mb 2048`. The installer preserves the existing
budget unless that option is supplied. Increasing it does not restore already
pruned observations; the existing history rebuild can recover derivable values
when the original inputs remain retained or archived. The chart reports when
its selected range extends before the oldest retained observation.
