# Implementation Overview

This guide maps the firmware modules and data flow. Use the linked contracts
for record layouts, commands and compile-time settings.

Companion subsystem guides

- [Memory and telemetry budget](Memory_and_Telemetry_Budget.md)
- [EVSYS/TCB routing and shared-timeline projection](Capture_Timebase_Architecture.md)
- [Compile-time settings](Config_Defines_Guide.md)
- [Capture and host responsibilities](Acquisition_Guide.md)
- [Pendulum record interpretation](../Analysis/Pendulum_Data_Record_Guide.md)
- [PPS model, state machine and tuning](PPS_Discipliner_Guide.md)

## Document status

This document describes the capture, health monitoring and serial output pipeline.
The firmware emits five optical edges per period and PPS captures on one shared counter.
Hosts calculate durations and calibrate the clock from those boundaries.

`PeriodRecord` holds a sequence number and five TCB0 timestamps. No frequency
estimate changes these timestamps. The wire layout is defined in
[Protocol_Wire_Contract.md](Protocol_Wire_Contract.md).

## Module Ownership Overview

### Hardware capture and event transport

- **`CaptureInit.*`** configures EVSYS plus TCB0/TCB1/TCB2.
- **`PendulumCapture.*`** owns the ISR-fed edge/PPS rings, coherent TCB0 timestamp helpers, overflow bookkeeping, and shared capture diagnostics.
- **`PeriodAssembler.*`** drains captured IR edges in the main loop and converts them into period records.

### PPS validation and disciplined timebase

- **`PpsValidator.*`** classifies full 32-bit PPS intervals as `OK`, `GAP`, `DUP`, or `HARD_GLITCH` and seeds/reseeds the reference interval.
- **`FreqDiscipliner.*`** maintains fast/slow frequency estimates plus the `FREE_RUN`, `ACQUIRE`, `DISCIPLINED`, and `HOLDOVER` state machine.
- **`TimingReference.*`** handles D3 source selection, receiver admission and
  PPS UTC association on GNSS targets. **`GnssController.*`** configures the
  compiled receiver and checks native status.

### Runtime control, telemetry, and persistence

- **`SerialParser.*`** owns command tokenization, capture schema/record emission (`SCH`/`CSW`/`CPS`), and generic `STS` framing.
- **`TunableRegistry.*`** is the single source of truth for tunable names, parsing, validation, EEPROM mapping, and runtime help text.
- **`TunableCommands.*`** handles tunable reads/writes, default restoration, and EEPROM redundancy repair.
- **`TunablesRuntime.cpp`** stores live tunable values and normalizes dependent settings.
- **`StatusTelemetry.*`** emits retained boot/config `STS` records and optional restart/clock forensic records.
- **`EEPROMConfig.*`** loads/saves the active tunable schema with CRC protection.

### Top-level orchestration

- **`PendulumCore.*`** coordinates setup, invokes the capture/PPS/period/runtime modules, packages finished periods as capture records, and publishes results.
- **`Nano.Every.ino`** is only a sketch wrapper calling `pendulumSetup()` / `pendulumLoop()`.

## Timing and Data Flow

### 1. Shared timer base

`CaptureInit` sets up:
- **TCB0** as the free-running reference with a software-maintained high word
- **TCB1** as the IR capture timer
- **TCB2** as the PPS capture timer
- **EVSYS** routes PB0 to TCB1 and PD0 to TCB2 so edge detection happens in hardware

`PendulumCapture` exposes coherent TCB0 reads so both IR and PPS events can be projected into one monotonic timestamp space.

### 2. IR edge capture -> `PeriodAssembler`

The TCB1 ISR records each IR edge with minimal work:
- latch capture timing
- backdate onto the TCB0 timeline
- tag the edge type
- push into the edge ring
- arm the next expected polarity

Later, `periodAssemblerProcessEdges()` walks those edge events through a five-state reconstruction machine. Once both swings are complete, it publishes a `PeriodRecord` into a separate period ring for `PendulumCore` to consume.

### 3. PPS capture -> `PpsValidator` -> `FreqDiscipliner`

The TCB2 ISR mirrors the IR path by capturing PPS edges, projecting them onto the TCB0 timeline, and pushing compact `PpsCapture` records into the PPS ring.

In the main loop, `process_pps()` in `PendulumCore.cpp`:
1. drains queued PPS captures from `PendulumCapture`
2. attempts to publish each raw capture while startup output is ready
3. uses `PpsEdgeFilter` and `PpsValidator` to select plausible one-second intervals
4. applies source admission on GNSS targets and feeds observations into `FreqDiscipliner`
5. updates operational PPS state, including `gps_status` and holdover age

## PPS Runtime Behavior

### Validation stage

`PpsValidator` decides whether a new PPS interval should be trusted. It:
- learns a reference interval during startup/recovery seeding
- classifies intervals as `OK`, `GAP`, `DUP`, or `HARD_GLITCH`
- tracks health counters and ok-streaks for downstream lock logic

`PpsEdgeFilter` keeps the measurement candidate separate from raw capture.
Early rejected captures leave the candidate unchanged, so an extra capture
between genuine PPS edges does not spoil the following one-second interval.
Late rejected captures become recovery candidates; a subsequent acceptable
interval resumes estimation. Early extras bypass validator health and discipliner
updates, preserving lock/unlock streaks. Three consistent raw intervals
outside the learned window can replace a bad seed in either direction.
The reseeding interval enters health accounting as a rejection. The new
reference must qualify again before lock.
Freshness timeouts reset acquisition health. See the
[PPS guide](PPS_Discipliner_Guide.md#1-model-overview) for these distinctions.

Canonical `CPS` emission is attempted for every queued raw capture when output
is ready, including rejected intervals. Failed PPS sends are not retried.

### Disciplining stage

`FreqDiscipliner` maintains:
- **fast** estimate for quicker acquisition behavior
- **slow** estimate for quieter long-term behavior
- **R** = frequency error metric in ppm
- **MAD residual ticks** = the jitter/quality gate used for lock/unlock decisions
- transitions between `FREE_RUN`, `ACQUIRE`, `DISCIPLINED`, and `HOLDOVER`

Fast and slow filters retain Q16 fractional state internally and round only
when exposing integer-Hz estimates. Small positive and negative frequency errors
therefore accumulate instead of disappearing through integer shifts.

Offline `canonical_metrology` uses PPS phase regression and is deliberately
separate from firmware parity. `pendulum_analysis.pps.firmware_parity` provides
`FirmwareParity`, `FirmwareConfig`, and `DiscState` for replaying the current
Q16 discipliner:

```python
from pendulum_analysis.pps.firmware_parity import FirmwareParity, FirmwareConfig

replay = FirmwareParity(config=FirmwareConfig())
replay.observe("OK", True, 16_000_014, now_ms=1000)
print(replay.state, replay.fast, replay.slow, replay.applied)
```

Use the actual validator class, validity, foreground `now_ms`, anomaly flag,
reset events and effective tunables to replay the ordinary state path. PCPS
captures omit queue timing and timeout calls. The Python helper models ordinary
Q16 updates and transitions; it has no input for the GNSS next-edge holdover
recovery signal. On a reset, use `reset(pps_hz or nominal_hz)` with the
[checkpoint](Firmware_Updates.md#automatic-pps-frequency-checkpoint) in effect
at that reset. The startup `eep` line reports `pps_hz`. A later replay reports
the latest saved value, which can change during a run. Update `config` when
tunables change. Cross-language tests compare ordinary paths with C++.

The shared TCB0 counter continues free-running. The host calibrates period
measurements from captured PPS and optical edge timestamps.

## Period record assembly and output

`pendulumLoop()` processes commands, queued PPS captures and then
IR edges. `PeriodAssembler` groups alternating IR edges into period records with five edge timestamps each.
Consecutive periods share their terminal/initial edge. Each completed row contains
six uint32 values (24 bytes): the sequence number and five timestamps.

The foreground loop attaches cumulative drop counters and emits `CSW`. A failed
send leaves the oldest row pending for retry. A full period-record ring drops
the newly completed row and increments its drop counter. Queued raw PPS captures
are emitted as `CPS` before their health classification.

The stream contains `CFG` and `STS` metadata, full `SCH` declarations, and
`CSW`/`CPS` captures. See the [wire contract](Protocol_Wire_Contract.md).

## Serial Commands and Telemetry

### Command surface

`SerialParser` supports help, tunable reads/writes, `reset defaults`,
`repair eeprom`, `reference status|restart` and metadata replay
(`emit meta` / `emit startup`). The
[command contract](Command_Interface_Contract.md) owns the complete grammar,
argument checks, replies and mutation policy.

`CLI_ALLOW_MUTATIONS=0` disables `set`, `reset`, `repair` and `reference restart`.
Read-only commands and metadata replay remain available.

### Tunable handling

Responsibilities are intentionally split:
- `SerialParser` tokenizes input and routes commands
- `TunableCommands` performs command-specific flow
- `TunableRegistry` owns the authoritative list of tunables and runtime help text
- `TunablesRuntime.cpp` holds live values and normalization helpers

### Retained STS contract

Startup and `emit startup` include reset cause and boot sequence, `build_id`,
`settings`, `schema`, mirrored `cfg`, EEPROM slot health (`eep`) and active
capture schema declarations. `emit meta` replays build identity, effective
settings, CFG metadata and schemas.

Optional startup records are selected individually:

- `ENABLE_RESTART_BREADCRUMBS=1` enables `PREV_BOOT`, including retained loop,
  PPS and voltage-monitor context when available.
- `ENABLE_CLOCK_DIAG_STS=1` enables the clock register, oscillator calibration
  and device ID records. Also set `ENABLE_EXTCLK_HANDOFF_DIAG_STS=1` to report
  the external clock handoff snapshot.

`ENABLE_PERIODIC_SERIAL_DIAG_STS=1` enables periodic `serial_diag` reports,
which expose transport-loss counters including `fmt_acq_fail_required` and
`required_drop`. See the [compile-time controls](Config_Defines_Guide.md).

## Configuration and Persistence

### Compile-time defaults and supported modes

`Config.h` contains runtime defaults, supported mode controls, and some retained
or reserved flags (see [Config_Defines_Guide.md](Config_Defines_Guide.md)):
- semantic main clock configuration (`MAIN_CLOCK_HZ`, `USE_EXTCLK_MAIN`)
- timebase selection (`USE_ARDUINO_TIMEBASE`, `DISABLE_ARDUINO_TCB3_TIMEBASE`)
- forensic diagnostics (`ENABLE_RESTART_BREADCRUMBS`, `ENABLE_CLOCK_DIAG_STS`, `ENABLE_EXTCLK_HANDOFF_DIAG_STS`)
- serial diagnostics (`ENABLE_PERIODIC_SERIAL_DIAG_STS`, `SERIAL_DIAG_PERIOD_MS`)
- command mutability (`CLI_ALLOW_MUTATIONS`, where `0` locks `set`/`reset defaults`/`repair eeprom`)
- build metadata (`GIT_SHA`, `BUILD_DIRTY`)

Historical compile-time leftovers for deleted coherent-now checks and unused fixed-point conversion paths have been removed.

`MAIN_CLOCK_HZ` is the firmware's semantic nominal clock contract for runtime math, validation, and emitted `nhz`/`main_clock_hz` telemetry. It must match the board/toolchain `F_CPU`.

With the default `USE_EXTCLK_MAIN=1`, the early clock initialization performs a one-shot boot-time handoff to the ATmega4809 `EXTCLK` input on **PA0 / Arduino D2** before serial and timer initialization. It consumes D2/PA0 as the driven clock input and requires an external clock at boot matching `F_CPU`. Build with `USE_EXTCLK_MAIN=0` for the internal-clock path; do not switch dynamically after startup.

### Runtime tunables

See [persistent optical and receiver settings](Firmware_Updates.md#persistent-settings)
and the [PPS tunable reference](PPS_Discipliner_Guide.md#runtime-tunable-reference).
The registry retains readable `ppsMetrologyGraceMs` for EEPROM compatibility.

### EEPROM config path

`EEPROMConfig` stores tunables in two schema-versioned, CRC-protected slots.
Startup prefers the newest valid v7 record. When it finds an eligible v6 image,
it loads the saved settings and attempts migration into the v7 slot at address
128, preserving the original v6 records. Without valid settings it uses compiled
defaults. See [EEPROM recovery](Firmware_Updates.md#eeprom-layout-and-recovery)
for write protection and interrupted migration.

`set` validates the candidate against the same semantic rules as EEPROM loading.
`set` and `reset defaults` acknowledge success only after EEPROM readback verifies
the header, payload and final commit marker. A failed save returns an error and
restores the previous live settings, leaving the other valid slot untouched.
`reset defaults` resets PPS acquisition only after saving succeeds.

`repair eeprom` copies the newest valid saved configuration into an invalid slot
and verifies it without changing live tunables or PPS acquisition. It is a no-op
success when both slots are valid and fails without writing when neither is valid.
See the [command contract](Command_Interface_Contract.md#tunable-command-ack-payload-formats-emittunablecommandack)
for replies and the [PPS guide](PPS_Discipliner_Guide.md#eeprom-diagnosis-and-repair)
for slot diagnosis. A missing acknowledgement leaves the host uncertain whether a
command executed; it does not establish that the save failed.

## Practical Extension Points

For future work, the most natural insertion points are:
- **new capture/diagnostic counters** -> `PendulumCapture` / `PeriodAssembler`
- **new PPS validation logic** -> `PpsValidator`
- **new discipline / holdover behavior** -> `FreqDiscipliner`
- **new CLI tunables** -> `TunablesRuntime` + `TunableRegistry` + `TunableCommands`
- **new boot/status records** -> `StatusTelemetry`
- **new sample fields or CSV framing changes** -> `SerialParser` and `PendulumProtocol`

That modular split is the key architectural model for the current firmware.
