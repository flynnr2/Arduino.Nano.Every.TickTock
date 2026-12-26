# Pendulum Pi services and data flow

The Pi has three independent recorders. **Raw Nano capture** saves the serial
stream, **environmental capture** samples the air around the clock, and
**case motion** measures vibration of the case. An update to the dashboard,
display or calculations can leave all three collecting evidence.

## Process map

Solid arrows show measurements and saved data. Dotted arrows show
monitoring and hardware support. The three green boxes are the recorders.

```mermaid
flowchart TD
    Nano["Nano Every · PPS and optical swing measurements"] --> Raw["pendulum-raw<br/>Timestamp the USB stream"]
    Raw --> Inbox[("Durable Nano inbox<br/>nano-inbox.sqlite3")]
    Env["SHT4x and BMP280"] --> Sensors["pendulum-sensors<br/>Temperature, humidity and pressure"]
    Sensors --> Weather[("Timestamped sensor history")]
    Accel["SEN0405 accelerometer"] --> Motion["pendulum-motion<br/>Case movement and vibration"]
    Motion --> Chunks[("Motion files<br/>Samples, minute summaries and clips")]

    Inbox --> Acquire["pendulum-acquire<br/>Validate and enrich in receipt order"]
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
    Bus["pendulum-i2c-recovery<br/>Shared bus recovery"] -.-> Sensors
    Bus -.-> Motion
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

The standard station has ten continuous Pendulum services, two scheduled jobs
and two supporting time services. Motion, sensors, the display and publishing
depend on station configuration.

### Recording and processing

- **`pendulum-raw`** owns the Nano serial port. With logging enabled, it
  timestamps incoming lines and fragments and commits them to a local SQLite
  inbox. It runs from an independently selected release.
- **`pendulum-sensors`** records SHT4x temperature and humidity and BMP280
  pressure in `sensor-history.sqlite3`. Each reading carries a timestamp so an
  enrichment delay does not attach a later reading to an earlier observation.
- **`pendulum-motion`** records the SEN0405 accelerometer separately. Its
  compressed sample files, minute summaries and triggered clips describe
  movement of the case. The Nano's optical measurements describe the pendulum.
- **`pendulum-acquire`** validates the Nano protocol and sequence numbers,
  handles command acknowledgements and joins the most recent eligible sensor
  readings from the same boot at or before receipt. It writes coordinated raw,
  pulse-per-second (PPS), swing and analysis files. The saved position advances
  only after the output files are committed.
- **`pendulum-analyze`** processes committed analysis input in order. It saves
  the PPS clock estimate, 300-period mean, forecast, sampled history and its
  position in the input so it can catch up after a restart.

### Display, maintenance and diagnostics

- **`pendulum-web`** serves the dashboard, history, logbook, configuration,
  Nano controls, downloads and Health tab. It reads saved calculations and
  current status. Viewing Health triggers a cached, read-only service check.
- **`pendulum-oled`** shows the saved measurements and current health on the
  clock's local display.
- **`pendulum-storage`** compresses, archives and retires completed recording
  segments after analysis has consumed the relevant input. An off-device
  [recovery backup](BACKUP.md) is a separate operation.
- **`pendulum-i2c-recovery`** coordinates recovery of the shared bus used by
  environmental sensors, the accelerometer and the OLED. A physical bus fault
  can affect multiple devices even when their processes stay up.
- **`pendulum-health`** saves host diagnostics to investigate stalls and
  reboots. The web service builds the Health tab's service inventory.

### Scheduled jobs and timekeeping

- **`pendulum-thingspeak.timer`** starts the optional **`pendulum-thingspeak`**
  job approximately hourly. It publishes the latest eligible saved point.
  The next invocation tries the latest point if an upload fails.
- **`pendulum-clock-save.timer`** starts **`pendulum-clock-save`** shortly
  after boot and every 15 minutes. It saves a validated lower bound for the
  next boot's system clock.
- **`gpsd`** receives GNSS time messages. **`chrony`** synchronises the Pi
  clock using GNSS time and GPIO PPS, with network time as fallback. These
  services affect host timestamps. The Nano retains its own measurement
  counters. See [timekeeping](TIMEKEEPING.md).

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

After enrichment restarts on the same boot and connection, it opens a new
segment in the same recording session and replays pending receipts. A segment
boundary alone does not indicate a lost swing. Check the sequence numbers and
loss counters on either side. The inbox has a 128 MiB database limit plus
SQLite support files. A long outage can exhaust that limit or the disk reserve.
Sensor history is bounded by both time and size, so an old reading may no
longer be available when replay reaches it.

## What changes during a release

1. **Prepare from merged Git source.** Preparation builds and verifies a new
   release while the existing services run. Pulling the source on its own
   leaves the installed services unchanged.
2. **Review the live plan.** Compare `affected_services`, `restart_services`
   and `protected_services`. Compatible changes can target web, analysis, OLED,
   sensors or motion individually or in combinations. The planner checks
   shared peripheral code to distinguish OLED drawing from sensor sampling.
   Shared or unrecognised changes can require a full installation.
3. **Check each recorder.** The live plan reports `capture_mode` for the Nano
   and, on full installs, `recorder_modes` for sensors and motion. Unchanged
   recorders stay on their verified releases through activation and rollback.
   Explicitly approved full-install interruptions use `--allow-capture-gap`,
   `--allow-sensors-gap` and `--allow-motion-gap` independently. A targeted
   route names the workers being replaced. Recovery evidence is a separate
   requirement. Follow the [installation guide](INSTALL.md#select-a-component-deployment).
4. **Verify the result.** A dashboard-only release should change the web
   service's revision and uptime. Raw capture, environmental sampling and
   motion recording should keep their original start times. Check advancing
   PPS and swing sequences, fresh sensor readings and new motion files.

## Reading Health → Pi services

Open **Health** and select **Refresh** for a recent sample. The table updates
while this tab is visible. A scheduled job normally sits idle between runs.

- **State and installed revision** identify each service and its selected
  release. Different revisions are expected after a selective update. A dash
  means a value is inapplicable or unavailable, including Git revisions for
  operating-system services.
- **Uptime and restarts** help identify interruptions. The counter covers
  automatic systemd restarts. A deliberate restart can reset uptime with no
  increase in that counter.
- **Last successful operation** names the evidence behind the timestamp.
  A running process with an old measurement or file time deserves attention.
- **Backlog** uses the unit shown in each row. A few unprocessed receipts
  between commits are normal. A steadily growing count warrants checking
  enrichment, storage and free space. Analysis lag is measured in seconds.

For implementation details see the [capture architecture](../Development/Raspberry_Pi_Architecture.md),
[recording formats](DATA_FORMAT.md) and [service inventory API](HTTP_API.md#service-inventory).
