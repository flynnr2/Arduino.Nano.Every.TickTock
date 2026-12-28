# Pendulum Pi services and data flow

The Pi supports three independent recorders. **Raw Nano capture** saves the serial
stream, **environmental capture** samples the air around the clock, and
**case motion** measures vibration of the case. An update to the dashboard,
display or calculations can leave all three collecting evidence.

[Service index](#what-runs-on-the-pi) ·
[Full release impact](#which-changes-require-a-full-release) ·
[Selective updates](#changes-that-can-use-a-smaller-release) ·
[Restart effects](#what-a-restart-interrupts) ·
[Check a plan](#how-to-check-a-proposed-release)

## Process map

PPS means pulse per second. Solid arrows show measurements and saved data. Dotted arrows show
monitoring and hardware support. The three green boxes are the recorders.

```mermaid
flowchart TD
    Nano["Nano Every · PPS and optical swing measurements"] --> Raw["pendulum-raw<br/>Timestamp the USB stream"]
    Raw --> Inbox[("Durable Nano inbox<br/>nano-inbox.sqlite3")]
    Env["SHT4x and BMP280"] --> Sensors["pendulum-sensors<br/>Temperature, humidity and pressure"]
    Sensors --> Weather[("Timestamped sensor history")]
    Accel["SEN0405 accelerometer · I²C-0 or I²C-1"] --> Motion["pendulum-motion<br/>Case movement and vibration"]
    Motion --> Chunks[("Motion files<br/>Samples, minute summaries and events")]

    Inbox --> Acquire["pendulum-acquire<br/>Validate and enrich in receipt order"]
    GPSReport["GPS fix and satellite diagnostics"] -.-> Acquire
    Weather --> Acquire
    Acquire --> Files[("Recording segments<br/>RAW.jsonl, PCPS.CSV, PCSW.CSV")]
    Acquire --> Journal[("Analysis input<br/>ANALYSIS.jsonl")]
    Journal --> Analyze["pendulum-analyze<br/>Timing, means and forecasts"]
    Analyze --> Results[("Saved results and history")]
    Files --> Storage["pendulum-storage<br/>Compression, archives and retention"]
    Analyze -.->|Processed position| Storage

    Results --> Web["pendulum-web<br/>Dashboard and controls"]
    Results --> OLED["pendulum-oled<br/>Local display"]
    Results --> TS["pendulum-thingspeak<br/>Scheduled clock diary"]
    Status["systemd and worker status"] -.->|Health tab| Web
    Host["pendulum-health<br/>Host and reboot diagnostics"] -.-> Status
    Bus["pendulum-i2c-recovery<br/>I²C recovery"] -.-> Sensors
    Bus -.->|Monitor · I²C-0 clear optional| Motion
    Bus -.-> OLED

    classDef recorder fill:#d8f3e4,stroke:#177245,color:#103a27,stroke-width:2px
    class Raw,Sensors,Motion recorder
```

The diagram shows the main data paths. A command travels back through
enrichment to the serial owner, which checks that it still has the expected
connection. Commands are never replayed with saved measurements.

### Time reference

The Pi timestamps serial receipts with its own clock. The Nano measures swing
and PPS timing in hardware. Keeping those roles separate means a change to the
Pi's clock cannot rewrite the Nano's captured intervals.

```mermaid
flowchart LR
    GPS["GNSS receiver"] -->|Serial time messages| GPSD["gpsd"]
    GPSD --> Chrony["chrony"]
    GPS -->|GPIO pulse per second| Chrony
    NTP["Network time fallback"] --> Chrony
    Chrony --> UTC["Pi system clock"]
    UTC -.->|Receipt times| Raw["pendulum-raw"]
    UTC -.-> Save["pendulum-clock-save<br/>Save validated time for next boot"]
```

## What runs on the Pi

Check **Health → Pi services** for live state, installed revision and uptime.
Use the rows that apply to your station.

- Full activation uses `sensors_enabled`, `motion_enabled` and `oled_enabled`
  to select the fitted peripherals. All three settings default to true.
- [Host diagnostics](REBOOT_DIAGNOSTICS.md) include `pendulum-health` and
  clock-save. [ThingSpeak](THINGSPEAK.md) and [GNSS time](TIMEKEEPING.md)
  also have separate setup steps. The two scheduled jobs, clock-save and
  ThingSpeak, normally sit idle between timer runs.

| Service                 | What it does                                                              | During a full Pi application release          |
| ----------------------- | ------------------------------------------------------------------------- | --------------------------------------------- |
| `pendulum-raw`          | Owns the Nano serial port and saves timestamped bytes and fragments.      | Preserved unless its inputs change            |
| `pendulum-sensors`      | Records SHT4x temperature and humidity and BMP280 pressure.               | Preserved unless its inputs change            |
| `pendulum-motion`       | Records SEN0405 samples, minute summaries and events.                     | Preserved unless its inputs change            |
| `pendulum-acquire`      | Validates Nano data, joins sensor readings and writes recording segments. | Restarts and replays pending receipts         |
| `pendulum-analyze`      | Saves PPS timing, the 300-period mean, forecasts and history.             | Restarts and catches up from disk             |
| `pendulum-web`          | Serves the dashboard, Health tab, logbook, controls and downloads.        | Restarts                                      |
| `pendulum-oled`         | Displays saved measurements and station health locally.                   | Restarts if enabled                           |
| `pendulum-storage`      | Compresses, archives and retires completed segments after analysis.       | Finishes its current pass, then restarts      |
| `pendulum-i2c-recovery` | Monitors both buses and clears I²C-1. I²C-0 clear needs opt-in.           | Restarts                                      |
| `pendulum-health`       | Records host and reboot diagnostics.                                      | Managed separately                            |
| `pendulum-thingspeak`   | Publishes the latest eligible saved point approximately hourly.           | Pauses, then resumes if enabled and validated |
| `pendulum-clock-save`   | Saves a minimum time for the next boot every 15 minutes.                  | Managed separately                            |
| `gpsd`                  | Reads the GNSS receiver's time messages.                                  | Managed separately                            |
| `chrony`                | Keeps Pi time using GNSS and GPIO PPS with network time as fallback.      | Managed separately                            |

The Nano measures optical swings. The accelerometer measures movement of
the clock case. They produce separate recordings. With logging enabled,
`pendulum-raw` writes to a durable inbox. Enrichment uses the latest eligible
reading in `sensor-history.sqlite3` from the same boot at or before each
receipt. It acknowledges inbox entries only after committing the corresponding
output. Analysis saves its input position alongside its results.

The web service takes a cached, read-only inventory when Health is open.
The separate `pendulum-health` service records host diagnostics. Storage
maintenance and [off-device recovery backups](BACKUP.md) also run separately.
GPS diagnostics are collected by the existing enrichment process. The selective
deployment routes below reuse these services and the existing Health probe.
This follows [design principle 17 on deployment boundaries](../Development/Raspberry_Pi_Design_Principles.md).
For the independent system clock setup, see [timekeeping](TIMEKEEPING.md).

## Which changes require a full release?

**A full release replaces the shared application. Each recorder has a separate
restart decision.** Even a full release can leave all three streams running.
The dashboard can briefly disappear and calculated values can lag while
enrichment and analysis catch up.

The following examples assume one change at a time, all three recorders
running and no other differences in their installed code, dependencies, units
or settings. **Restart** means the running service would be interrupted if
approved. Plan for possible missing samples. **Keep** means the installer
leaves that process running. File names refer to
[`Raspberry.Pi/pendulum_pi`](../../Raspberry.Pi/pendulum_pi) unless stated otherwise.

| Change requiring the full installer                                                                                           | Raw Nano | Environment | Case motion |
| ----------------------------------------------------------------------------------------------------------------------------- | -------- | ----------- | ----------- |
| Receipt acknowledgement, session boundaries or output formats, e.g. `journal_reader.py`, `recording.py`, `measurement_csv.py` | Keep     | Keep        | Keep        |
| Calculations outside the selective rules, e.g. `analysis.py`, `forecast.py`, `results.py`, `pendulum_analysis/air_density.py` | Keep     | Keep        | Keep        |
| Retention/deletion, archive integrity, export formats or publisher transport/credentials                                      | Keep     | Keep        | Keep        |
| Shared time diagnostics, GPS transport or bus recovery, e.g. `time_health.py`, `i2c_recovery.py`                              | Keep     | Keep        | Keep        |
| Non-recorder application units, the ThingSpeak timer or a web dependency such as Flask                                        | Keep     | Keep        | Keep        |
| `raw_capture.py`, `transport.py`, `protocol.py`, `commands.py`, `acquisition_diagnostics.py`, pyserial or the raw unit        | Restart  | Keep        | Keep        |
| `sensor_history.py`, `rating.py`, BMP280 or SHT4x driver code, or the sensors unit                                            | Keep     | Restart     | Keep        |
| Shared `peripherals.py` changes outside the selective rules, or `oled.py` changes outside display function bodies             | Keep     | Restart     | Keep        |
| Motion service unit, or a changed motion recorder bundled with a full release                                                 | Keep     | Keep        | Restart     |
| `__main__.py`, `i2c_bus.py`, `i2c_diagnostics.py` or shared bus driver code such as Blinka                                    | Keep     | Restart     | Restart     |
| `__init__.py`, `common.py`, `config.py` or the recorded Python interpreter/version                                            | Restart  | Restart     | Restart     |

The installer compares files and interpreter metadata. Even a comment-only
edit in a shared file such as `common.py` can therefore affect all three.
For a mixed release, combine the affected recorders. A retention change
plus a motion logger change uses the full installer and can interrupt motion.
A helper restart leaves the recording processes running. A change to the
motion client's existing `i2c_motion.py` requires a motion restart even on
a monitor-only station. Check the installed motion release before
[commissioning I²C-0 recovery](I2C_RECOVERY.md#dedicated-motion-recovery).

Changes to packaged dependencies, incompatible platform changes, unclassified
packaged files or a rejected selective compatibility check also require a
full plan. The recorder comparison determines the actual interruption in
each case. Missing or inconsistent installation evidence can block deployment
entirely. A full installation requires no Pi reboot.

### Changes that can use a smaller release

| Compatible change                                                                                          | Planned route  | Recording interruption |
| ---------------------------------------------------------------------------------------------------------- | -------------- | ---------------------- |
| Documentation or tests alone, with identical packaged inputs                                               | `none`         | None                   |
| Dashboard assets, `web.py`, `service_health.py` or `history.py`                                            | `web`          | None                   |
| OLED fonts or display function bodies, including verified display-only changes in `peripherals.py`         | `oled`         | None                   |
| GPS fix/satellite diagnostics or calculation within environmental enrichment, within the checked functions | `acquire`      | None                   |
| Storage live-input detection or bounded reconciliation interval                                            | `storage`      | None                   |
| Existing ThingSpeak payload precision or an additional eligibility check                                   | `thingspeak`   | None                   |
| Analysis discovery hint, bounded idle/reconciliation intervals or the supported logbook observer addition  | `analyze`      | None                   |
| `logbook.py` or approved report helpers in `pendulum_analysis/operator_context.py`                         | `analysis-web` | None                   |
| Sensor factory, sampling loop, channel polling or BMP280 settling delay in `peripherals.py`                | `sensors`      | Environment only       |
| `motion_logger.py` or `motion_recording.py`                                                                | `motion`       | Case motion only       |

Compatible routes can combine. The `web-sensors-motion` route replaces the
dashboard and both I²C recorders while Nano capture continues. The route
explicitly names the workers being replaced. For a change to acquisition,
each recording service must remain protected. The selective acquisition route
requires an independent raw recorder and excludes routes that would replace
environmental or motion recording in the same cutover. A storage update waits
for its current pass to finish. A publisher update changes the next scheduled
invocation without triggering an upload.

Three files with similar names have different effects.

- `static/motion.js` changes a dashboard chart. Only web needs to restart.
- `motion.py` calculates optical motion from Nano measurements. It requires
  the full installer and can keep all three recorders running.
- `motion_logger.py` records the accelerometer. A selective update restarts
  case motion alone.

Similarly, `environmental.py` performs analysis and can use the full
installer with all recorders preserved. Changing `sensor_history.py` affects
the environmental recorder itself.

**Check the backup policy separately.** A `history.py` update can require a
full recovery backup while restarting only web. Selective sensor and motion
updates, storage changes and analysis discovery or scheduling changes also
require full recovery evidence. See the
[release and backup rules](DEPLOYMENT.md#backup-rules).

### Settings and work outside a release

Editing the station's `config.json` and changing the packaged `config.py`
module have different effects. On a full activation the installer compares
each I²C recorder's previous release settings with the candidate settings.

- **Environment** checks enablement, bus, sampling interval and both sensor addresses.
- **Case motion** checks enablement, bus, accelerometer address, archive directory and free-space reserve.
- **Both** check the data and runtime directories. Moving shared directories
  also requires coordinating all users, including the raw recorder.

The Nano release comparison checks its packaged runtime and unit. Follow
the [configuration guide](CONFIGURATION.md) for startup-only settings such
as the serial port. A port change, unplugging or flashing the Nano, disabling
logging or rebooting the Pi can interrupt recording outside the release process.

## What a restart interrupts

These are the effects of restarting the named service alone on a healthy Pi
with logging enabled. Hardware faults, a full disk and power loss can still
affect several services at once.

| Restarted component       | Nano feed    | Environment  | Case motion  | What to expect                                    |
| ------------------------- | ------------ | ------------ | ------------ | ------------------------------------------------- |
| Raw serial owner          | Gap possible | Continues    | Continues    | A reconnect can reset Nano sequence numbers.      |
| Environmental worker      | Continues    | Gap possible | Continues    | Missing or stale readings may leave fields empty. |
| Motion worker             | Continues    | Continues    | Gap possible | Missed accelerometer samples cannot be replayed.  |
| Enrichment                | Continues    | Continues    | Continues    | The inbox grows until enrichment catches up.      |
| Analysis                  | Continues    | Continues    | Continues    | Calculated results lag until replay catches up.   |
| Dashboard or OLED         | Continues    | Continues    | Continues    | That display is temporarily unavailable.          |
| Storage                   | Continues    | Continues    | Continues    | Archiving and cleanup pause.                      |
| Bus recovery helper       | Continues    | Continues    | Continues    | Recovery is unavailable during the restart.       |
| Diagnostics or timed jobs | Continues    | Continues    | Continues    | A check, saved time or upload can be missed.      |
| GPS or time service       | Continues    | Continues    | Continues    | Verify the Pi's time reference afterwards.        |
| Pi reboot or power loss   | Stops        | Stops        | Stops        | Recording resumes after startup.                  |

With a valid saved position on the same boot and connection, enrichment
restarts in a new segment of the same session and replays pending receipts. A segment
boundary alone does not indicate a lost swing. Check the sequence numbers and
loss counters on either side. The inbox has a 128 MiB database limit plus
SQLite support files. A long outage can exhaust that limit or the disk reserve.
Sensor history is bounded by both time and size, so an old reading may no
longer be available when replay reaches it.

After a failure, systemd waits 3 seconds before restarting continuous
application services, except for motion (15 seconds). The separate host
diagnostics service waits 10 seconds. Raw capture, enrichment, sensors,
motion, OLED and I²C recovery have 30-second process watchdogs. Analysis
has a 60-second watchdog. Web and storage have no systemd watchdog.

## How to check a proposed release

After preparing a release from merged Git source, run this read-only command
from the repository root on the Pi. Substitute the prepared release ID and the
reviewed Git revision. Pulling source or preparing a release leaves the
installed services running.

```sh
sudo python3 Raspberry.Pi/deploy/deploy-components.py \
  --release RELEASE_ID --revision REVIEWED_COMMIT --plan
```

1. Read `route` and `full_reasons`. The live plan compares verified files with
   **each service's installed release**. A Git diff alone misses previous
   selective updates. The offline planner cannot separate shared sensor and
   OLED code from file hashes alone.
2. Read `actions` by service. A publisher can be targeted for its next scheduled
   run without entering the restart list. Compare `restart_services` and
   `protected_services`. The
   `affected_services` list describes code ownership. A full installer also
   restarts supporting services. On selective routes, check for `motion`
   and `sensors` in the restart list.
3. On a full plan, check all three rows below. **`capture_interruption`
   covers the Nano only.** It can be false while motion or environmental
   recording will pause.

| Recorder    | Live plan field          | Value requiring gap approval   | Full activation option |
| ----------- | ------------------------ | ------------------------------ | ---------------------- |
| Raw Nano    | `capture_mode`           | `restart` or legacy `handover` | `--allow-capture-gap`  |
| Environment | `recorder_modes.sensors` | `restart`                      | `--allow-sensors-gap`  |
| Case motion | `recorder_modes.motion`  | `restart`                      | `--allow-motion-gap`   |

`preserve` keeps a recorder on its verified release through activation and
rollback. `start` brings up a recorder that was not running. `disabled`
leaves an inactive I²C recorder off. Each full-activation option authorises
only its named interruption. Selective activations use the reviewed route
to authorise replacement of the named workers.

The installers verify preserved recorders by PID and systemd invocation.
They check Nano journal progress and drop counters, fresh committed readings
from both environmental devices, and completed motion minutes for continuity,
read failures and FIFO overruns. Allow the minute covering the change to close.
The check also runs during rollback. It detects a gap but cannot replace lost data.

Check the [recovery worker](I2C_RECOVERY.md#monitor-both-buses) for each
affected bus. Resolve any reported problem before retrying.

- **Full update** — when peripherals are enabled, check that I²C-1 recovery
  is healthy and idle. I²C-0 recovery must be idle if its status exists. A
  dedicated BSC0 reservation requires that status to be present. With all three
  peripheral workers disabled, the installer leaves recovery off and checks
  for unfinished restoration before the cutover.
- **Selective update** — check only the buses used by the enabled workers
  being replaced. An I²C-0 motion-only update checks dedicated recovery
  independently of I²C-1.

After activation, check the three recorder uptimes, consecutive PPS and
swing sequences, fresh environmental samples and the latest motion minute
summary. A dashboard-only update should change only the web revision and
uptime. See the [activation checklist](INSTALL.md) and
[rollback reference](DEPLOYMENT.md#release-provenance-and-rollback).

The implementation lives in the [component registry](../../scripts/components.py),
[live planner](../../Raspberry.Pi/deploy/deploy-components.py),
[Nano release checks](../../Raspberry.Pi/deploy/raw_release.py) and
[I²C recorder checks](../../Raspberry.Pi/deploy/recorder_release.py).

<a id="pi-service-health"></a>

## Reading Health → Pi services

Open **Health** and select **Refresh** for a recent sample. The table updates
while this tab is visible. A scheduled job normally sits idle between runs.

- **State and installed revision** identify each service and its selected
  release. Different revisions are expected after a selective update. A dash
  means a value is inapplicable or unavailable, including Git revisions for
  operating-system services.
  For idle ThingSpeak and clock-save jobs the revision identifies the next
  configured run. Host diagnostics show the verified running revision.
- **I²C recovery** shows each bus's mode, state and counters separately from
  the watchdog heartbeat. After a clear, check for fresh samples from the
  affected recorder. An idle state can persist for days between updates.
- **Recent deployments** shows the last attempt and expands to recent outcomes.
  An attempt records its candidate revision, including after rollback. Read the
  installed revision in the service row to establish which release is selected.
- **Uptime and restarts** help identify interruptions. The counter covers
  automatic systemd restarts. A deliberate restart can reset uptime with no
  increase in that counter.
- **Last successful operation** names the evidence behind the timestamp.
  A running process with an old measurement or file time deserves attention.
- **Backlog** shows queued events for raw capture, unprocessed receipts for
  enrichment, seconds of lag for analysis and pending segments for storage.
  A few receipts between commits are normal. If the count keeps growing,
  check enrichment, storage and free space.

For implementation details see the [capture architecture](../Development/Raspberry_Pi_Architecture.md),
[recording formats](DATA_FORMAT.md) and [service inventory API](HTTP_API.md#service-inventory).
