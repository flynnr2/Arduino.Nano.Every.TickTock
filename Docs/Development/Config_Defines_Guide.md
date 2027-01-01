# Config.h Define Reference

This file documents the compile-time `#define` controls in `Nano.Every/src/Config.h`
and its included configuration headers.
The code remains the source of truth; this guide is a human-readable map.

## Clock and timebase selection

### `USE_ARDUINO_TIMEBASE` (default: `0`)
Selects the runtime clock for `PlatformTime` deadlines and delays.

- `0` uses the firmware-owned, extended TCB0 counter.
- `1` uses the Nano Every Arduino core's TCB3-backed `millis()`, `micros()` and `delay()`.

Optical and PPS capture timestamps use the TCB0 counter domain in both modes.
Allowed values are `0` and `1`.

### `USE_EXTCLK_MAIN` (default: `1`)
ATmega4809/Nano Every boot-time mode switch:
- `0`: stay on normal internal/main board clock behavior
- `1`: perform one-shot boot handoff to driven `EXTCLK` on `PA0` (`D2`)

Allowed values are only `0` or `1`.

### `EXTCLK_PRESWITCH_DELAY_MS` (default: `25U`)
Deterministic early-boot delay (milliseconds) before switching to `EXTCLK`.
Used to allow external clock drivers to settle before `CLK_MAIN` handoff.

### `EXTCLK_SOSC_CLEAR_POLL_ITERATIONS` (default: `60000U`)
Bounded loop count used while polling `MCLKSTATUS.SOSC` clear after selecting `EXTCLK`.
This is a fixed-loop bound (no `millis()` dependency) to keep startup deterministic.

### `ENABLE_EXTCLK_HANDOFF_DIAG_STS` (default: `0`)
Adds the `clkdiag_extclk` handoff snapshot to boot and startup replay when
`ENABLE_CLOCK_DIAG_STS=1`. Set both selectors for this report.
Allowed values are only `0` or `1`.

### `MAIN_CLOCK_HZ` (default: `F_CPU`)
Firmware semantic nominal clock rate used by runtime math and telemetry.
A compile-time `static_assert` requires `MAIN_CLOCK_HZ == F_CPU`.

### `DISABLE_ARDUINO_TCB3_TIMEBASE` (default: `((USE_ARDUINO_TIMEBASE) ? 0 : 1)`)
Controls whether Arduino core TCB3 timebase interrupt use is disabled in custom-timebase mode.

Constraints enforced by `Config.h`:
- Value must be `0` or `1`
- It cannot be `1` when `USE_ARDUINO_TIMEBASE=1`

## Optional telemetry / diagnostics surface

### Runtime diagnostic verbosity

Use `get verbosity` to read the current level or `set verbosity <level>` to
change it until the next reset or power cycle. Every boot starts at Full (`2`).

- **Quiet (`0`)** keeps measurements, metadata, command replies, warnings,
  errors, and requested `reference status` output, plus transition records
  (`REF_EVT` and `PPS_EVT`) where available.
- **Normal (`1`)** adds periodic `ref` and `PPS_DIAG` status snapshots.
- **Full (`2`)** also emits build-enabled latency traces and summaries
  (`LT` and `LTS`), `stack_canary`, `BUF` and periodic `serial_diag` reports.

Dedicated `RMC_FRAC` records from builds with RMC statistics are available at
every level. The build selects eligible diagnostics and the capture record
schemas. The runtime level controls diagnostic emission.
See the [verbosity command contract](Command_Interface_Contract.md#runtime-diagnostic-verbosity).

### Diagnostic inventory by build profile

The inventory below describes Full verbosity. Verify the installed profile
through the reported build identity. The
`production` and `spike-only` profiles emit five-second latency summaries
and trace retained optical tick, optical tock and PPS events at or above
the spike threshold. `every-event` traces every retained event and includes
a capture-latency cross-check in each PPS record. `latency-trace` remains
an alias for `every-event`. The other profiles use compact PPS records.
`capture-only` and `gnss-stats` disable LT and LTS. All profiles include
stack watermark reporting and compile the selected GNSS target. GNSS
targets with UART support include RMC recovery and PPS UTC association.
Build with the
[identity-stamping wrapper](Development_and_Validation.md#nano-board-build).

| Output / control                                       | What it helps diagnose                                              | Production / spike-only | Capture-only          | Every-event           | GNSS stats            |
| ------------------------------------------------------ | ------------------------------------------------------------------- | ----------------------- | --------------------- | --------------------- | --------------------- |
| `CSW`, `CPS`                                           | Corrected captures, continuity and capture drops                    | On                      | On                    | On                    | On                    |
| `CFG`, `SCH`, schema/config STS                        | Host parsing, compatibility and recovery                            | On                      | On                    | On                    | On                    |
| `build_id`                                             | Git revision, dirty source and compiled feature mask                | Boot / `emit startup`   | Boot / `emit startup` | Boot / `emit startup` | Boot / `emit startup` |
| `rstfr`, boot sequence, conditional `setup_entry_none` | Reset causes and unexpected restarts                                | On                      | On                    | On                    | On                    |
| `eep`                                                  | Saved slots, schema, sequence, migration and protection             | Boot/replay/repair      | Boot/replay/repair    | Boot/replay/repair    | Boot/replay/repair    |
| Command replies, errors and basic help                 | Inspect/change settings and confirm results                         | On, compact             | On, compact           | On, compact           | On, compact           |
| `REF_EVT`, `ref`                                       | GNSS builds: reference transitions, periodic or requested status    | Event / 5 s / request   | Event / 5 s / request | Event / 5 s / request | Event / 5 s / request |
| `PPS_EVT`, `PPS_DIAG`                                  | PPS transitions and periodic failure-mask snapshots                 | Event / 5 s             | Event / 5 s           | Event / 5 s           | Event / 5 s           |
| `PPS_UTC`                                              | Qualified RMC-to-PPS labels on GNSS targets; provisional 40–850 ms  | On when eligible        | On when eligible      | On when eligible      | On when eligible      |
| `stack_canary`                                         | Painted SRAM, minimum untouched bytes and heap movement             | Every 10 s              | Every 10 s            | Every 10 s            | Every 10 s            |
| `RMC_FRAC`, `ref` counters                             | Parsed RMC timestamp fractions and queue loss                       | Off                     | Off                   | Off                   | Per fraction / 5 s    |
| `BUF`                                                  | UART receive errors and peak buffer occupancy                       | Every 10 s              | Every 10 s            | Every 10 s            | Every 10 s            |
| `LT`                                                   | Individual optical/PPS capture-service latency                      | At or above threshold   | Off                   | Every retained event  | Off                   |
| `LTS`                                                  | Optical tick/tock and PPS latency statistics and shared trace drops | Every 5 s               | Off                   | Every 5 s             | Off                   |
| Restart breadcrumbs, `PREV_BOOT`, VLM tracking         | Retained pre-reset and supply-warning context                       | Off                     | Off                   | Off                   | Off                   |
| Clock/register and EXTCLK handoff diagnostics          | Clock source, calibration and switch investigation                  | Off                     | Off                   | Off                   | Off                   |
| `serial_diag` periodic reports                         | Queue, write, formatting and output-drop counters                   | No report               | No report             | No report             | No report             |

Restart breadcrumbs and clock diagnostics are individually selectable for
forensics. The default profiles leave them off. Serial transport-loss counters
remain active and can be reported through the optional periodic serial summary.

Guarded code uses numeric `#if ENABLE_...`: a false condition removes that block,
including any buffers inside it. `#ifdef` tests whether a name exists, including
a flag defined as `0`. Unreferenced helpers may additionally be removed by LTO
and linker garbage collection. `ENABLE_TCB_LATENCY_TRACE_ALL=0` reduces emitted
records, but the enabled latency ring still receives all capture events. Its
16 slots provide 15 usable shared entries; summaries cover retained events,
not guaranteed loss-free capture. Check trace-drop counts under load.

### Retired selectors
The legacy `DUAL_PPS_PROFILING` selector, snapshots, pairing state and `DUAL_PPS_EDGE` /
`DUAL_PPS_SUMMARY` outputs have been removed. Defining the old macro to either
`0` or `1` is a compile error; remove it from custom build flags. Same-input
capture comparisons now use ordinary CSW/CPS records offline, optionally with
LT traces. See [the H3a procedure](Firmware_Updates.md#h3a-procedure-and-expected-deltas).

Unused `SAMPLE_DIAGNOSTIC_DETAIL`, `ENABLE_ENV_SENSORS`, `ENABLE_ENV_SHT4X`
and `ENABLE_ENV_BMP280` selectors are also removed. They did not implement
sample-format variants or Nano environmental acquisition. Defining any of
these retired names is a compile error, including former default/zero values;
remove them from custom build settings. This does not remove the Pi's existing
environmental acquisition.

The foreground-sampled SRAM reports `mem` and `mem_warn` have been retired.
Remove `ENABLE_MEMORY_TELEMETRY_STS`, `MEMORY_TELEMETRY_PERIOD_MS`,
`ENABLE_MEMORY_LOW_WATER_WARN_STS` and `MEMORY_LOW_WATER_WARN_BYTES` from
custom flags, including zero-valued definitions. New builds leave identity
bits 9 and 13 clear. Archived builds retain the original meanings below.

Remove `ENABLE_DIAGNOSTIC_TELEMETRY`, `PPS_TUNING_TELEMETRY`,
`ENABLE_PPS_BASELINE_TELEMETRY`, `ENABLE_PPS_DETAILED_METRICS`,
`PPS_TUNE_WIN_SIZE`, `ENABLE_PERIODIC_FLUSH` and `FLUSH_PERIOD_MS` from custom
flags. Defining any of these names, including with a zero value, is a compile
error. The corresponding verbose startup and command output, PPS development
reports and periodic serial flushing have been retired. Existing recordings
still contain the original diagnostic records.

### Required production defaults

Every GNSS UART build includes PPS UTC association. Production also enables
stack watermark reporting, buffer diagnostics, five-second latency summaries
and spike traces. Production GNSS targets request GSA and GSV.
The wrapper records the compiled target and effective selectors
and pairing bounds in its manifest. Source defaults also apply to direct
compiles. Buffer diagnostics requires the checked core overlay described below.

- `PPS_UTC_MIN_MS` and `PPS_UTC_MAX_MS` set the inclusive RMC start-lag window.
  The 40–850 ms default is provisional for the 38400-baud Adafruit PMTK
  profile. Independent absolute UTC validation remains open. Use
  `--pps-utc-window-ms MIN MAX` in the wrapper to set measured bounds that
  satisfy `30 <= MIN < MAX <= 900` ms.
- `ENABLE_STACK_CANARY_STS=1`: paint unused SRAM once before setup, leaving a
  32-byte guard below the active stack, then report minimum untouched bytes and
  heap movement every `STACK_CANARY_REPORT_PERIOD_MS=10000UL`.
  The watermark is evidence of observed use, not overflow protection or proof
  of worst-case stack depth. Scanning keeps interrupts enabled; reports use
  best-effort shared formatting and never alter EEPROM.

The compile wrapper supports `--no-stack-canary` and
`--no-buffer-diagnostics` for specialized builds. The `capture-only` and
`gnss-stats` profiles disable latency telemetry.

### `ENABLE_BUFFER_DIAGNOSTICS` (default `1`)

Enables UART RX error counters and buffer high-water tracking.
`BUFFER_DIAGNOSTICS_PERIOD_MS` sets the best-effort `BUF` report interval in
milliseconds. Its default is `10000UL` and it accepts values from 1 through
2147483647. The `BUF` report shows zero for disabled producers, such as the
latency-trace ring in `capture-only`. Both controls are in the freestanding
[BufferDiagnosticsConfig.h](../../Nano.Every/src/BufferDiagnosticsConfig.h).
The default requires the wrapper's checked Arduino megaAVR core overlay.
[Build instructions](Development_and_Validation.md#nano-board-build),
[BUF record](Protocol_Wire_Contract.md#buffer-diagnostics).

### `ENABLE_GNSS_DIAGNOSTICS` (source default: `1`)

Enables GSA at 1 Hz and GSV every five seconds alongside the 1 Hz RMC
stream. `capture-only` and `spike-only` set it to `0` by default. The build
wrapper accepts `--gps-diags` and `--no-gps-diags` for any GNSS profile.
Receiver availability and verified configuration are reported separately
from the `gnss_diag` build setting.

### `ENABLE_RMC_STATS` (default `0`)

Enables bounded [RMC fraction statistics](Protocol_Wire_Contract.md#rmc-fraction-statistics).
The `gnss-stats` profile selects this control, requests GSA/GSV by default,
and uses the compact PPS schema. Enabling this control requires a GNSS
receiver target.

### `ENABLE_TCB_LATENCY_DIAG` (default: `1`)
Enables foreground capture-latency summaries and traces. The default
trace mode reports retained spikes. Set this control to `0` for a
capture-only baseline.

Related controls:

| Define                               | Default  | Behavior                                                                                        |
| ------------------------------------ | -------- | ----------------------------------------------------------------------------------------------- |
| `ENABLE_TCB_LATENCY_TRACE_ALL`       | `0`      | `1` emits every retained event. `0` restricts output to events at or above the spike threshold. |
| `TCB_LATENCY_SPIKE_THRESHOLD_CYCLES` | `160U`   | Latencies at or above this value are spikes. The allowed range is `1..65535`.                   |
| `TCB_LATENCY_SUMMARY_PERIOD_MS`      | `5000UL` | Foreground latency-summary cadence.                                                             |
| `TCB_LATENCY_TRACE_RING_SIZE`        | `16U`    | Trace ring depth, which must be a nonzero power of two.                                         |

### `ENABLE_CLOCK_DIAG_STS` (default: `0`)
Enables `clkdiag_core`, `clkdiag_err` and `clkdiag_id` at boot and on
`emit startup`.

### `ENABLE_RESTART_BREADCRUMBS` (default: `0`)
Enables retained restart breadcrumbs and their `PREV_BOOT` status at boot
and on `emit startup`.
- `1`: keep retained previous-boot breadcrumbs (`PREV_BOOT` path) and runtime heartbeat/flag updates enabled
- `0`: disable retained restart breadcrumb logic; API remains available but resolves to no-op stubs and reports no retained bytes

Allowed values are only `0` or `1`.

## Serial/IO behavior

### `ENABLE_GNSS_CONTROL` (default: `1`)
Enables the bidirectional GNSS UART and switched reference-source integration.
With this enabled, `Serial1` (D0/RX and D1/TX) belongs exclusively to the receiver;
keep telemetry and CLI on USB `Serial`. Stream identity is checked at runtime
when the reference controller starts. If `DATA_SERIAL` or `CMD_SERIAL` resolves
to `Serial1`, the controller leaves discipline eligibility disabled and reports
`STS,INTERNAL_ERROR,GNSS requires exclusive Serial1; use USB Serial`.
`reference status` reports `err=255` for this conflict. It is a runtime guard,
not a compile-time rejection.

Set this to `0` in custom legacy builds. `GNSS_TARGET=0` is then required.
For a standard pulse-only build, use `--gnss-target pps-only`. It validates
physical PPS without the receiver UART, D3 qualification or UTC labels.
`GNSS_TARGET` selects the receiver profile. The read-only `receiverProfile`
value reports that target's numeric ID, including `0` for PPS only.
Receiver setup uses bounded foreground work and RAM-only changes. Raw PPS
capture continues when receiver admission fails or a label is unavailable.
See [firmware settings and acceptance](Firmware_Updates.md).

### `CLI_ALLOW_MUTATIONS` (default: `1`)
Controls mutating CLI commands:
- `1`: `set`, `reset defaults`, `repair eeprom` and `reference restart` are enabled
- `0`: command surface is read-only for mutation operations (`help`, `get`, `emit`, and `reference status` remain available)

### `ENABLE_PERIODIC_SERIAL_DIAG_STS` (default: `0`)
Enables periodic `serial_diag` summary records for queue, formatting,
write and output-loss counters.

### `SERIAL_DIAG_PERIOD_MS` (default: `5000UL`)
Periodic cadence for serial diagnostics when `ENABLE_PERIODIC_SERIAL_DIAG_STS=1`.

### `STARTUP_SERIAL_SETTLE_MS` (default: `1200UL`)
Startup delay (ms) after setup to let serial consumers attach before startup emission.

### `STARTUP_FULL_REPLAY_RETRY_DELAY_MS` (default: `3000UL`)
One-shot backup delay before automatic full startup replay retry (`emit startup` equivalent behavior).
Used only as a bounded fallback if host tooling may have missed the initial startup burst.
The delay is measured from startup-output readiness. Any command activity or an
explicit startup replay request suppresses this automatic full replay.

### `DATA_SERIAL` / `CMD_SERIAL` (default: `Serial` / `Serial`)
Compile-time serial routing macros (declared in `SerialParser.h`):
- `DATA_SERIAL`: output stream for telemetry and sample rows
- `CMD_SERIAL`: input stream for CLI commands

The default uses the Nano's USB connector for both data and commands, including
the [laptop capture workflow](../../tools/README.md). Override both macros to
`Serial1` for a UART connection on D1/TX and D0/RX only in a legacy build with
`ENABLE_GNSS_CONTROL=0`. With GNSS control enabled, `Serial1` is reserved for
the receiver. Command and data streams should generally remain aligned unless a split-channel integration is intentional.

## Foreground scheduling / fairness

### `PPS_PROCESS_BUDGET_PER_LOOP` (default: `4U`)
Maximum queued PPS captures processed per main-loop pass.
Used to prevent PPS burst draining from starving other loop work.

### `PERIOD_PROCESS_BUDGET_PER_LOOP` (default: `2U`)
Maximum queued period records processed per main-loop pass.
Used to keep loop fairness under bursty edge-capture conditions.

The fixed `TCB_LATENCY_BUDGET_PER_LOOP` is four trace events. Pending
events stay in the existing ring for later passes. Five-second summaries
count events processed during the reporting window.

## Build identity define

### `FW_VERSION` (default: `"0.0.0-dev"`)
Human-facing firmware release/version string emitted as `fw` in `CFG` and
its mirrored `STS cfg` record. See [Protocol_Wire_Contract.md](Protocol_Wire_Contract.md).

### `GIT_SHA` (default: `"unknown"`)
The compact `build_id` record reports this value. `tools/build_nano.py` injects
the first 12 hexadecimal characters of the current Git revision. A direct
Arduino/IDE build without that injection reports `unknown`.

### `BUILD_DIRTY` (default: `-1`, in `StsHeader.h`)
The wrapper injects `0` for a clean tree or `1` for tracked/untracked non-ignored
changes. The unstamped fallback `-1` is emitted as `unknown`, not clean. The full
revision, dirty status, selected profile and exact compiler command are saved in
`nano-build-manifest.json` in the build directory. A dirty revision identifies
its committed base, not the exact modified source; retain the changes and binary
hash with bench evidence.

### Compact identity feature mask

`build_id` emits `flags` as four hexadecimal digits, calculated from the compiled
configuration. Active bits retain their positions, and reserved bits are
always zero in current builds.

| Bit | Meaning when set or historical use                                          |
| --- | --------------------------------------------------------------------------- |
| 0   | Reserved. Historical builds used this bit for the general profiling mode.   |
| 1   | Reserved. Historical builds used this bit for verbose diagnostic telemetry. |
| 2   | Reserved. Historical builds used this bit for dual-PPS profiling.           |
| 3   | Capture-latency diagnostics enabled                                         |
| 4   | Every-event latency tracing enabled with its latency parent                 |
| 5   | GNSS control enabled                                                        |
| 6   | External main clock selected                                                |
| 7   | Reserved. Historical builds used this bit for PPS tuning telemetry.         |
| 8   | Reserved. Historical builds used this bit for PPS baseline telemetry.       |
| 9   | Reserved. Historical builds used this bit for sampled memory telemetry.     |
| 10  | Restart breadcrumbs enabled                                                 |
| 11  | Clock diagnostics enabled                                                   |
| 12  | Periodic serial diagnostics enabled                                         |
| 13  | Reserved. Historical builds used this bit for low-memory warnings.          |
| 14  | Arduino timebase selected                                                   |
| 15  | Reserved. Historical builds used this bit for sample detail.                |

On GNSS targets the normal masks are `0068` for `production` and `spike-only`,
`0078` for `every-event` and its `latency-trace` alias, and `0060` for
`capture-only` and `gnss-stats`. The PPS-only target clears bit 5, giving
`0048`, `0058` and `0040` for the applicable profiles. Keep the manifest
for the complete build configuration. `build_id` reports the UTC, stack
canary and buffer diagnostics capabilities separately as `pps_utc=0|1`,
`stack_canary=0|1` and `buf=0|1`. The `gnss-stats` profile adds
`rmc_stats=1`. Retired mask bits remain reserved.

---

## Versioning semantics

- `fw` is for human release labeling and operational traceability.
- `PROTOCOL_VERSION`, `STS_SCHEMA_VERSION`, and the capture schema IDs define wire-contract compatibility and parser expectations.

## Notes

- `Config.h` also contains many `constexpr` defaults (ring sizes and runtime tunable defaults). Those are constants, not `#define` controls.
- If this guide and code ever diverge, treat `Nano.Every/src/Config.h` as canonical.
- Whenever `Config.h` changes, re-verify this guide's defaults, allowed ranges,
  and formulas.

<a id="reviewed-a11-carrier-uart-allocation"></a>

### A.11 Carrier UART allocation

The A.11 Carrier uses U5 to connect `Serial1` (D0/RX and D1/TX) to the GNSS
receiver. With a managed GNSS firmware target, reserve `Serial1` for receiver
configuration and status. Keep `DATA_SERIAL` and `CMD_SERIAL` on USB `Serial`.
See the [A.11 assembly guide](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md#connections-and-shunts).
