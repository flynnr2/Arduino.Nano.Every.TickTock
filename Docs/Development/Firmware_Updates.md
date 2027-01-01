# Firmware settings and reference updates

Use this reference for saved settings, receiver behavior, PPS source admission
and board acceptance. The [software record](#software-verification-record) and
[17–18 November 2026 capture review](#overnight-capture-validation-on-18-november-2026)
describe their original snapshots. Full PCB, other-receiver and dual-PPS
acceptance remained deferred in that review.

## Completion checklist

1. [ ] **Audit and extend EEPROM persistence.** Retain existing PPS settings and
   validation; store the optical, receiver timing and source-assurance fields using an
   explicit version 7 payload. Verify CRC, sequence ordering, commit markers,
   readback, unchanged-save wear avoidance, rollback, version 6 migration,
   redundancy repair and durable explicit reset. Ordinary saves must protect
   unsupported newer schemas.
2. [ ] **Expose settings and reference status.** Use the existing `get`, `set`,
   `reset defaults`, `repair eeprom` and help/acknowledgement contracts. Add
   read-only `reference status` so an operator can distinguish selected source,
   receiver setup, discipline eligibility and PPS engine state. Invalid values,
   incompatible combinations and failed writes must not leave changed live
   settings. A saved receiver setting is not confirmation that receiver
   configuration succeeded.
3. [ ] **Save optical polarity and normalize edges.** Support high-when-blocked
   and low-when-blocked photogates without reversing the meaning of period
   fields. Keep captured timestamps unchanged. Clear queued optical edges and
   partial periods after a successful polarity change so one period cannot mix
   interpretations.
4. [ ] **Give GNSS exclusive use of Serial1.** Keep USB `Serial` for records and
   commands with GNSS control enabled. Service receiver input and output in
   bounded foreground work; do not bridge receiver traffic into capture output
   or block capture while waiting for UART bytes.
5. [ ] **Provide compiled receiver profiles.** Support NEO-M8T, NEO-F10T,
   MAX-M8Q, MAX-M10S, ZED-F9T and the PPS-capable Adafruit Ultimate GPS V3 with
   protocol-appropriate identification and configuration. The Adafruit-compatible
   PMTK firmware-family check cannot establish breakout identity. Reject timing
   mode commands unsupported by the compiled target.
   A profile selects a protocol implementation; it is not proof that a receiver
   or breakout has passed electrical acceptance.
6. [ ] **Configure startup without blocking.** Identify the receiver, send
   bounded configuration transactions, require acknowledgements and read back
   the intended settings. Handle no receiver, wrong model, NAK, timeout,
   malformed frames and readback mismatch without stalling acquisition. Write
   receiver RAM only; do not request receiver flash or battery-backed saves.
7. [ ] **Keep PPS health shared and gate disciplining separately.** Use the
   existing unchanged `PpsEdgeFilter`/`PpsValidator` interval and continuity
   algorithm for every selected PPS source. Keep processing pulses when receiver
   eligibility fails; add no profile-specific health score or second algorithm.
   Require fresh receiver status (u-blox time/pulse status or advancing valid
   PMTK RMC UTC epochs) and completed survey-in when selected to admit GNSS for
   disciplining. Configuration success alone cannot grant eligibility. Replayed
   or stale status removes eligibility even while pulses continue. A physical
   source change reprimes the shared algorithm to avoid mixed-source intervals.
8. [ ] **Verify D3 source indication and hardware routing.** Require 30 ms
   stability. High indicates GNSS; low indicates external PPS. Check that the
   actual pulse on A3 agrees with D3 for the tested board. A silent or
   unqualified external selection stays external.
9. [ ] **Complete software and physical acceptance.** Run the relevant host
   tests, supported Nano builds, capture-path checks and memory review. Then
   exercise the new boards, each receiver profile in use, both optical
   polarities, source switching and failure cases. Record measured results and
   remaining limitations before merging to `main`.

## Complete branch change and validation inventory

This inventory originated with the cumulative branch difference from
`b5abae49985173aa9432555e27339f48e776e706`, including the settings/reference
implementation, shared-Pi-stream and compiler follow-ups, CI/test isolation,
board checklist and build/diagnostic work. Use the matrix to select checks for
the current revision. Keep previous results tied to their measured revisions.

The existing four-LDS paired counter reads, six-tick sample alignment and
four-tick optical filter compensation were preserved and verified on this
branch. They were not introduced here. Polarity normalization changes edge
interpretation, not the captured timestamp correction.

### Supported build profiles and purposes

Use the [stamped build wrapper](Development_and_Validation.md#nano-board-build)
and retain its manifest and binary hash for every candidate. The wrapper
profiles set `ENABLE_TCB_LATENCY_DIAG`, `ENABLE_TCB_LATENCY_TRACE_ALL`, `ENABLE_RMC_STATS` and
the default for `ENABLE_GNSS_DIAGNOSTICS`. The separate `--gnss-target` setting
selects one receiver or PPS only. Every GNSS target includes RMC recovery and PPS UTC
association with the provisional 40–850 ms window. The wrapper accepts measured bounds with
`--pps-utc-window-ms MIN MAX`. Stack watermark reporting runs every 10 seconds
by default and can be disabled with `--no-stack-canary`. `build_id` reports
the compiled UTC and canary capabilities in separate fields. The masks below
assume the default external main clock and
the remaining default selectors. Retain the complete settings and mask for
custom builds.

| Profile        | Latency diagnostics / every-event trace                | GNSS-target mask | Validation use                                                            |
| -------------- | ------------------------------------------------------ | ---------------- | ------------------------------------------------------------------------- |
| `production`   | `1` / `0`, LTS every 5 s and thresholded LT            | `0068`           | Functional, persistence, receiver, source-switch and combined-load checks |
| `spike-only`   | `1` / `0`, LTS every 5 s and thresholded LT            | `0068`           | Spike tracing with RMC-only receiver output by default                    |
| `capture-only` | `0` / `0`                                              | `0060`           | H3a corrected CSW/CPS comparison and instrumentation-effect baseline      |
| `every-event`  | `1` / `1`, LTS every 5 s and LT for each retained edge | `0078`           | H3a raw latency and counter comparison                                    |
| `gnss-stats`   | `0` / `0`                                              | `0060`           | Measure RMC timestamp fractions and diagnostic queue loss                 |

`latency-trace` remains an alias for `every-event`. The `production`,
`every-event` and `gnss-stats` profiles default to GSA at 1 Hz and GSV
every five seconds. `capture-only` and `spike-only` default to RMC-only NMEA.
The `--gps-diags` and `--no-gps-diags` overrides control GSA/GSV on GNSS
targets. `gnss-stats` requires a GNSS target and adds
[RMC fraction statistics](Protocol_Wire_Contract.md#rmc-fraction-statistics).

Restart breadcrumbs, clock diagnostics and periodic serial reports can be
selected for specific investigations. Build and measure the exact configuration
before bench use. See the [compile-time controls](Config_Defines_Guide.md) for
dependencies, retired selectors and the historical meanings of reserved bits.

### Change-to-test matrix

Software checks exercise logic, parser contracts, build fit and generated code.
The board column identifies the remaining physical validation; a software pass
cannot close it. Run each receiver row for the exact module/firmware and each
wiring/polarity configuration actually intended for use. Tests of simulated
receivers do not establish electrical compatibility or absolute PPS accuracy.

| Branch change                                            | Software checks to retain for the current candidate                                                                                                                                                              | Physical validation still required                                                                                                                                   |
| -------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| EEPROM schema 7 and all persistent fields                | EEPROM codec/registry tests for defaults, ranges, cross-field constraints, explicit byte layout and compatibility with older receiver selections                                                                 | C1–C5: save and read back writable fields across reboot; verify durable defaults and repair on the spare                                                             |
| EEPROM safety, recovery and migration                    | CRC, commit ordering/readback, sequence wrap, unchanged-save wear avoidance, failed-write rollback, v6 migration, mixed slots and unsupported-newer protection                                                   | I1–I4: seeded images, corruption, interrupted migration/save/reset and power recovery using spare-device fixtures                                                    |
| CLI settings and reference status                        | Parsing, signed coordinates, invalid/extra arguments, incompatible settings, ACK/error and mutation-policy tests; distinguish saved settings from receiver readiness                                             | B2–B4 and C: exercise real commands, persistence failures and separate source/eligibility/PPS state reporting                                                        |
| Optical polarity and canonical period assembly           | Both polarities, equivalent timestamps, canonical edge order and clearing queued/partial periods after successful changes                                                                                        | D1–D3: electrical sensor/driver matrix, known pulse pattern and polarity changes during capture                                                                      |
| Serial ownership and bounded foreground work             | USB data/command routing; runtime rejection of GNSS sharing Serial1 with data/commands; bounded RX/TX and no raw receiver USB bridge                                                                             | A4, B and H1: verify actual UART wiring, USB operation and continuing capture/CLI under sustained traffic or receiver failure                                        |
| Six compiled GNSS profiles and modes                     | M8T, M8Q, F10T, M10S, F9T and Adafruit/PMTK paths. Ignore legacy receiver selections, preserve supported modes, and reject incompatible commands and identities                                                  | E matrix: exact module/breakout identity, firmware, baud, navigation/timing modes and receiver power cycles for every profile in use                                 |
| Bounded receiver startup and RAM-only configuration      | Identification, ACK/NAK/timeout, malformed/checksum frames, readback mismatch, absent/wrong receiver and restart tests; no nonvolatile-save request                                                              | E1–E6: observe real startup/recovery and configuration reapplication after power loss; confirm intended output and no receiver flash saves                           |
| Shared PPS health and separate source eligibility        | Existing common interval/continuity algorithm retained; fresh UBX status or advancing valid PMTK UTC epochs; survey completion, duplicate/stale epochs and configuration-not-ready cases                         | F1–F3/F7: valid pulses with bad/stale receiver status, loss/reacquisition, survey behavior and holdover/staleness transitions                                        |
| PPS freshness and holdover timing                        | Stale capture/ISR detection, wrap-safe timeouts, reset/reacquisition and holdover expiry; delayed foreground service anchors loss at the freshness boundary rather than starting a new holdover period late      | F7 and H1/H2: stop pulses and delay service under load; verify measured transition/expiry times and clean reacquisition with saved thresholds                        |
| D3 source indication, debounce and no fallback           | 30 ms stability, transition invalidation, GNSS-high/external-low, silent or unqualified external selection and shared-engine reprime                                                                             | F4 onward: revision-specific route and mode, source transitions, dead external source and no mixed-source intervals                                                  |
| Shared GNSS stream for the Pi                            | UBX/PMTK output setup/readback for RMC-only and GSA/GSV profiles, plus real-gpsd integration for both                                                                                                            | G: conditioned TX fan-out, Pi TX disconnected, baud, fresh TPV, SKY when enabled and passive gpsd `-n -b`. Verify chrony UTC/PPS second association.                 |
| Compact metadata and startup/command behavior            | Required CFG/SCH, schema/config/eep/ref and structured replies retained; `emit meta` remains metadata-only; startup/replay/command regressions                                                                   | B1–B4: actual boot/open/replay recordings, command behavior and both host consumers; confirm compact reset output without missing ACK/config records                 |
| Git identity, wrapper and CI artifacts                   | Known/unknown/dirty `build_id`, stable masks, boot/`emit startup`, wrapper profile flags, safe build paths, exact compiler command and manifest; CI retains toolchain/build/manifest reports                     | A5/B1: match loaded device identity to the reviewed clean source, manifest and binary hash; no installed revision is inferred from a compile                         |
| Production latency diagnostics                           | LTS cadence/statistics, spike-only LT by default, explicit every-event LT, trace drops and diagnostic-off compile checks                                                                                         | H1/H3: combined traffic/load, host draining and trace-drop assessment on production against the capture-only baseline                                                |
| Retained forensic and serial diagnostics                 | Host coverage for both timebases and the individual breadcrumbs, clock/handoff and serial reporting settings; build-fit checks for the exact diagnostic selectors used                                           | H1–H5: retain reset/clock/transport evidence from the selected configuration; check load and observed stack margin                                                   |
| Retired dual-PPS mechanism and unused selectors/counters | Reject legacy selector definitions; remove snapshots/pairing/EDGE/SUMMARY and unused coherent-overflow observation counters; preserve historical bit assignments; verify active overflow/timebase logic retained | H3/H3a: continuity and rollover on real inputs, using offline CSW/CPS and optional LT pairing instead of firmware pair counters                                      |
| Compiler outlining and capture invariants                | Both C/C++ retain `-mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once`; compile supported profiles and run reconstruction sweeps plus linked four-LDS/six-tick checks                | H2–H5: actual capture timing in both polarities, rollover/load continuity, measured stack reserve and extended soak; build/static SRAM totals alone are insufficient |
| Alternate build policies and legacy transport where used | Compile/test read-only CLI mutation rejection, GNSS Serial1 conflict error, and GNSS-off legacy source/status paths                                                                                              | I6: separately identified service/test binaries need their own wiring and transport checks; restore the normal production candidate afterward                        |
| Test/CI isolation and validation checklist               | Host acquisition test isolates unrelated gpsd polling; real-gpsd integration runs separately; CI grants read-only simulated GPS access and retains version evidence; docs/table/link checks                      | Software-only infrastructure changes need no separate board fixture; their passes do not substitute for any E/G/H physical checks                                    |

The 16 retained PPS fields are `ppsFastShift`, `ppsSlowShift`, `ppsBlendLoPpm`,
`ppsBlendHiPpm`, `ppsLockRppm`, `ppsLockMadTicks`, `ppsUnlockRppm`,
`ppsUnlockMadTicks`, `ppsLockCount`, `ppsUnlockCount`, `ppsHoldoverMs`,
`ppsStaleMs`, `ppsIsrStaleMs`, `ppsCfgReemitDelayMs`, `ppsAcquireMinMs` and
`ppsMetrologyGraceMs`. The writable additions are listed in the persistent-settings
table below. Verify save/load and command behavior for writable fields. Check
readback and mutation rejection for `receiverProfile` and the inactive
`ppsMetrologyGraceMs` field.

Use [development verification](Development_and_Validation.md) for commands and
the ordered A–J checklist below for physical execution. The H3a procedure
covers common-PPS conditioning, polarity-based rising-edge selection, shared
boundary deduplication, wrap-aware pairing, gaps/resets/drops and partial
capture exclusions. Keep exploratory results and original recordings under
`workbench/`; update acceptance only against identified evidence.

## Persistent settings

The writable settings below use the existing CLI and EEPROM registry.
Commands take numeric values.

| Setting                | Values or units                                                       | Firmware default |
| ---------------------- | --------------------------------------------------------------------- | ---------------- |
| `opticalBlockedHigh`   | `0` low when blocked, `1` high when blocked                           | `1`              |
| `receiverTimingMode`   | `0` navigation, `1` survey-in, `2` fixed ECEF                         | `0`              |
| `externalPpsQualified` | `0` unassured, `1` operator-assured external reference                | `0`              |
| `surveyMinSeconds`     | `1..86400` seconds                                                    | `600`            |
| `positionAccuracyCm`   | `1..1000000` centimetres                                              | `500`            |
| `fixedXcm`             | Signed ECEF X, `-700000000..700000000` centimetres                    | `0`              |
| `fixedYcm`             | Signed ECEF Y, `-700000000..700000000` centimetres                    | `0`              |
| `fixedZcm`             | Signed ECEF Z, `-700000000..700000000` centimetres                    | `0`              |

The read-only `receiverProfile` value reports the compiled target ID. IDs are
`0` for PPS only, `1` for NEO-M8T, `2` for NEO-F10T, `3` for MAX-M10S,
`4` for ZED-F9T, `5` for Adafruit and `6` for MAX-M8Q. The firmware ignores
previously saved receiver profile selections and rejects `set receiverProfile`.

NEO-M8T, NEO-F10T and ZED-F9T support survey-in and fixed ECEF as well as
navigation. MAX-M8Q, MAX-M10S and Adafruit support navigation only. At startup,
the firmware keeps a compatible saved timing mode and uses navigation when the
saved mode is unsupported by the compiled target. Set valid coordinates before
switching to fixed ECEF. An all-zero position is rejected. Review the entire
intermediate configuration when changing related settings one command at a time.

`externalPpsQualified=1` is the operator's assurance about the external source;
it does not measure its UTC alignment, absolute accuracy or electrical quality.
Valid PPS intervals are still required. Leave it `0` until the connected source
has been checked. D3 selects the input regardless of this assurance setting.

For a high-when-blocked sensor, the saved default preserves the existing
interpretation. For either polarity, canonical edges 0 and 2 open the beam and
edges 1 and 3 block it; edge0–edge1 and edge2–edge3 remain open-beam intervals.
Polarity normalization must not adjust the hardware capture times.

Typical inspection commands are:

```text
get opticalBlockedHigh
get receiverProfile
get receiverTimingMode
get externalPpsQualified
reference status
```

Use [Command_Interface_Contract.md](Command_Interface_Contract.md) for command
parsing, build policy, acknowledgement and persistence rules.

## EEPROM layout and recovery

Version 7 has a 16-byte header and a 54-byte explicitly encoded payload in
128-byte slots beginning at EEPROM addresses 0 and 128. Version 6 records used
a 30-byte payload and slots beginning at 0 and 64. Do not reinterpret a native
C++ structure as either wire layout.

Migration retains the newest valid version 6 settings and supplies the defaults
above for new fields. The first version 7 record is written at address 128 so
that a failed migration cannot overwrite either legacy record. Subsequent
loading prefers committed valid version 7 records. Check interrupted migration,
sequence wrap, a single good legacy slot and mixed-version images explicitly.

A write invalidates its target commit marker first, writes and verifies the
header and payload, then publishes and verifies the final commit marker. The
other valid record remains available. An unchanged ordinary save avoids another
write. Success acknowledgements mean verified saved settings, not just a RAM
update. Failed writes restore previous live settings.

Ordinary `set` and `repair eeprom` must preserve unsupported newer schemas rather
than silently downgrade them. `repair eeprom` restores redundancy from a valid
saved source and does not restore defaults. `reset defaults` is the explicit
operator action that may replace unsupported records; it must leave defaults
durable across reboot after success, including when an older saved record had
a higher sequence. Reset also clears optical partial state and resets PPS
runtime acquisition. Confirm slot diagnostics after reset or repair.

### Automatic PPS frequency checkpoint

The external 16 MHz build reads the newest valid frequency checkpoint at
startup. Existing schema 7 installations need no conversion or setup command.
Schema 6 settings migrate automatically as above. Empty or invalid checkpoints
give a nominal 16 MHz start. Internal-clock builds skip this journal, and
unsupported settings schemas inhibit checkpoint loading and writing.

The first save uses the rounded slow frequency after 1,200 consecutive clean
one-second intervals in lock (about 20 minutes). Rejected edges, loss of
discipline, an unlock streak or a PPS reset restart that count. Each eligible
save fills an empty or invalid slot first, even at a steady frequency. With
continuous clean lock and an empty journal, the three saves occur about
20, 80 and 140 minutes after lock. Once all three slots are valid, a new
save requires a change of at least 4 Hz (0.25 ppm) from the latest saved
frequency. Attempts are at least an hour apart, including after a failed
verification. A boot with a saved value waits at least an hour before
another attempt.

The journal rotates through 16-byte slots at 208, 224 and 240. Each uses
eight bytes in order, with multibyte integers little-endian. The `P1` tag,
8-bit wrapping sequence and signed 16-bit offset from 16 MHz are protected
by CRC16. A final commit byte follows the CRC. Each write invalidates the
destination, verifies the body, then publishes and verifies the commit.
Boot ignores incomplete records, CRC failures and offsets outside ±20,000 Hz.
The settings sequence is independent. Settings repair and default restoration
preserve the oscillator checkpoint.

Send `emit startup` and check the `eep` line. The `pps_hz` field gives the
latest saved frequency and `pps_slots` counts valid copies at boot or after
the latest write attempt. Both start at zero on an empty journal. Check
that `pps_slots` reaches 3 even when `pps_hz` stays steady. After a power
cycle, check for the same frequency and fresh PPS acquisition. Both
frequency trackers use this seed,
including after the receiver's startup reset. The Nano still reports captured
timer ticks. The Pi calculates its own calibration from qualified PPS edges.

### GNSS reception during settings and status output

Every mapped EEPROM read, including update's read-before-compare and commit
verification, waits for NVM readiness with interrupts left enabled. The wait
also drains receiver bytes between operations. The journal layout, CRC,
invalidate-first ordering and verify-before-commit semantics are unchanged;
successful saves still acknowledge only after the committed record is durable.

USB output writes no more than the UART's available capacity and drains GNSS
RX while waiting. Output remains synchronous and retains required complete
protocol lines; it does not allocate an additional line queue. Progress and
newline-fence deadlines use the active capture timebase, including when core
TCB3 is disabled. Command processing yields after 32 bytes or one completed
line, preserving partial input and overflow resynchronisation across turns.
The receive-only helper never emits status, transmits configuration or changes
source admission, so it is safe while a formatter or EEPROM transaction is live.

## Receiver and source behavior

GNSS targets reserve Nano D0/RX and D1/TX (`Serial1`) for the receiver.
The compiled target selects the profile at startup. Use `--gnss-target pps-only`
where the Pi owns the receiver UART or the Nano has only a known pulse source. See
[serial build controls](Config_Defines_Guide.md#serialio-behavior) and the
[Nano wiring and receiver choice](../Nano.Every/Nano_Every_Quick_Start.md#check-the-hardware).

Receiver startup is a state machine, not a delay loop: identify, configure,
acknowledge, read back, then monitor. Bounded polling and RX/TX budgets must
allow command handling, optical capture and PPS processing to continue through
receiver failures and sustained UART traffic. No raw GNSS serial forwarding is
part of this interface. Receiver configuration is reapplied in RAM after power
cycles; saved Nano settings do not authorize receiver flash saves.

Profile 6 (`max-m8q`) starts at 9600 baud. It configures the time pulse with
`CFG-TP5`, preserves the UART1 baud, enables UBX and NMEA, and verifies the
one-second navigation interval and sentence rates. It skips `CFG-TMODE2`.
The Nano checks advancing NAV-PVT, TIM-TP and RMC reports as for other
u-blox receivers.

Confirm the module marking before selecting this profile. If `MON-VER`
names a module, the Nano requires MAX-M8Q. When the model is absent, the
Nano checks M8 hardware and the ROM and protocol versions for ROM 2.01
(protocol 15) or SPG 3.01 (protocol 18). Other M8 modules can share those
signatures. See the [MAX-M8 firmware change notice](https://content.u-blox.com/sites/default/files/MAX-M8C-M8Q-M8W-ROMSPG301_PCN_%28UBX-16013125%29.pdf)
and [M8 receiver manual, sections 2.1 and 32.10.32](https://content.arduino.cc/assets/Arduino-MKR-GPS-Shield_u-blox8-M8_ReceiverDescrProtSpec_UBX-13003221_Public.pdf).

Profile 5 is for the PPS-capable Adafruit Ultimate GPS V3/compatible PMTK
receiver in navigation mode only. Startup probes 38400, 9600, 115200, 57600,
19200, 4800 and 14400 baud with bounded `PMTK605` identity requests. A checked
`PMTK705` firmware-family reply identifies the receiver at the current rate. If
needed, the Nano sends `PMTK251,38400`, waits for the UART to finish transmitting
and verifies a fresh identity reply at 38400 before applying the output schedule.
The identity check cannot
prove the physical breakout is an Adafruit board or has the expected PPS
hardware. Confirm that separately during board acceptance. Configuration sends
`PMTK314` with RMC rate `1` and GSA/GSV rates `1`/`5` or `0`/`0` according to
the build, leaving GGA and other sentence rates `0`. It requires the success ACK,
then polls `PMTK414` and verifies
the complete `PMTK514` sentence-rate readback. Accept either the 19-field
layout documented in MT3339 PMTK A11 or the 22-field layout observed during
Adafruit bench validation; all three extension fields must be zero. Every
requested rate remains checked, and other field counts or malformed tokens
are rejected. This compatibility check is implemented in the project's own
parser, not the installed Adafruit GPS library. It sends `PMTK220,1000` for the
1000 ms update interval and requires its success ACK, accepting either the
plain success flag or the observed success flag with an exact `1000` interval
echo. A different or malformed echo remains an error. There is no separate
interval readback in this PMTK sequence. The controller checks one-second RMC
progression in operation. A receiver startup notice or four seconds without a
checksum-valid RMC frame invalidates the old association and triggers bounded
rediscovery.

### Shared receiver stream for the Pi

When the Nano owns the receiver UART, split receiver TX to Nano RX and Pi RX
with the correct signal levels. Leave Pi TX disconnected. The Nano sends
capture data and commands over USB. The Pi receives raw GNSS PPS on its
separate branch even when the Nano uses external PPS.

All GNSS profiles request RMC once per second and verify the configured
sentence rates. With GNSS diagnostics enabled, the receiver also sends GSA
every second and GSV every five seconds. GGA is disabled in both modes.
u-blox configuration keeps one-second navigation epochs and UBX protocol
support on UART1. PMTK uses the 1000 ms update interval. RMC supplies UTC date,
time and fix status where reported. GSA supplies fix dimension, satellite IDs
used and dilution of precision. GSV supplies the satellite view. For RMC-only
builds, the Pi can use the first gpsd report without waiting for a full SKY
cycle. Older firmware follows the existing SKY polling path.

gpsd can use the first eligible timestamp for each second. Changing the
sentence schedule can alter RMC arrival latency. Recheck chrony's
configured NMEA offset and PPS second association, and the Nano's provisional
RMC-to-PPS association window, on the reduced stream before accepting a new
hardware recording. A source update or successful build does not establish
the installed receiver schedule or its timing.

Run gpsd as a continuous receive-only monitor with `-n -b`, restricted to the
GPS UART. Set its effective baud to the actual selected receiver rate: 9600 or
38400 for the profile's normal rate, or the actual fallback rate reported by
`reference status` after discovery. Profile 5 operates at 38400 after identity
and configuration are verified. Do not allow gpsd to
reconfigure a receiver that the Nano owns, and do not let it probe Nano USB.
The shared receiver stream can include UBX/PMTK configuration replies as well
as NMEA; passive gpsd parsing must continue through those replies. Verify
complete streamed SKY reports and TPV/HDOP on the board, rather than inferring
compatibility from a serial port opening successfully. See
[receive-only monitor commissioning](../Raspberry.Pi/TIMEKEEPING.md#nano-owned-gnss-receiver).

Every GNSS target requires advancing valid RMC UTC date/time epochs matched
to PPS to establish trusted receiver time. Duplicate or replayed epochs cannot
refresh freshness. u-blox builds also require their native navigation, timepulse
and applicable survey checks. Captured PPS interval continuity is checked
separately. See [RMC progression and bounded PPS recovery](RMC_PPS_Recovery.md). RMC validity and plausible intervals do not establish absolute
UTC alignment or PPS accuracy. An RMC second value of `60` is currently rejected;
a leap-second indication therefore temporarily removes eligibility until normal
advancing timestamps resume.

D3 reports the source mode to GNSS builds. After 30 ms at the same level, high
means GNSS and low means external. During a transition the reference is
ineligible. On the A.11 Carrier, JP12 routes PPS to A3 and JP13 sets the D3 mode.
Change them together as shown in the
[A.11 shunt schedule](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md#connections-and-shunts).
A dead external route stays external. GNSS needs fresh qualifying receiver
status as well as valid pulses to discipline.

The existing `PpsEdgeFilter`/`PpsValidator` interval and continuity algorithm
processes every selected PPS pulse regardless of receiver eligibility. It is
shared unchanged across GNSS profiles and external PPS, with no per-profile
health scoring or second health algorithm. Receiver configuration/status and
external-reference assurance supply separate eligibility for disciplining;
they do not replace or suppress the existing PPS health checks. Physical source
switching reprimes the shared algorithm so intervals from different sources
cannot be combined. Keep receiver/source eligibility and PPS engine state
separate when interpreting status.

### Reference status interpretation

`reference status` emits `STS,PROGRESS_UPDATE,ref,...`. Read three fields:

- `eligible` reports source admission based on stable D3 mode and either fresh
  qualifying receiver status or operator assurance for external PPS.
- `pps_health` reports the shared interval/continuity validator's result.
- `pps` reports the discipliner's state (`0` NO_PPS, `1` ACQUIRING, `2` LOCKED,
  `3` HOLDOVER).

Fields from an illustrative unconfigured GNSS response:

```text
STS,PROGRESS_UPDATE,ref,src=gnss,stable=1,...,cfg=0,err=1,...,eligible=0,pps=0,pps_health=0,...,v=2,ref_fail=0004,...
```

`cfg` and `err` report receiver state and error enum values; `bad` counts rejected
frames, `blocked` is the saved optical interpretation, and `external_ok` is the
saved operator assurance. `err=255` means a runtime Serial1 routing conflict;
discipline eligibility stays disabled in this case. A `pps-only` target or
legacy build without GNSS control reports this status:

```text
STS,PROGRESS_UPDATE,ref,enabled=0,mode=legacy_pps
```

Those builds report discipline in `CPS.gps_status` and PPS diagnostics.

`reference restart` retries receiver identification/configuration using the
compiled target and current settings. It acknowledges with
`STS,OK,reference,restart`, requires `CLI_ALLOW_MUTATIONS=1` and does not save
new settings. Use it after
correcting a receiver connection or setup failure; check subsequent reference
status rather than treating the acknowledgement as receiver readiness.

Loss of discipline eligibility can enter the existing bounded holdover behavior
after lock while the shared PPS health algorithm continues processing pulses.
A late foreground pass anchors PPS loss to the stale boundary: waking after the
holdover limit has already elapsed must expire it, rather than start a new full
holdover period at the delayed observation.

### Build profile and resource limits

The [three wrapper profiles](#supported-build-profiles-and-purposes) share
compact CFG keys, structured command status, basic usage and tunable help,
and required metadata. `reset defaults` acknowledges verified persistence
and replays CFG/SCH. Read current settings with `get` or `help tunables`.

The historical shared-stream follow-up used 47,894 of 49,152 flash bytes and 2,865 of 6,144
static SRAM bytes with `-mcall-prologues -fno-inline-small-functions` in both C
and C++ compiler flags. That build included five receiver profiles. Flash
headroom increased from the first implementation's 252 bytes to 1,258 bytes;
this comparison includes the added Pi stream configuration. See the measured
build profiles below.
Estimated peak EEPROM-operation stack use is approximately 0.8–0.9 KiB; this is a static
estimate, not a measured stack high-water result. Measure stack margin on the
board under the combined UART/capture load before closing physical acceptance.

## Evidence and accuracy claims

PPS-versus-oscillator residuals establish capture, disciplining and continuity
diagnostics only when that oscillator is disciplined by the same PPS. Such a
comparison is circular evidence for the PPS source's absolute accuracy. Keep
these results labelled as system diagnostics. Any claim about absolute UTC
alignment or frequency accuracy requires a separate independent reference and
an identified comparison path; receiver status, successful configuration and
self-consistent PPS intervals cannot substitute for that evidence. This update
requires the functional acceptance below, not an additional accuracy benchmark
campaign.

## Software verification record

### First implementation at a9897aa

Software verification passed on 4 November 2026 in the isolated
`codex/firmware-settings-and-reference-updates` branch, based on
`b5abae49985173aa9432555e27339f48e776e706`. The checked implementation and
documentation were uncommitted during verification; the source identity for
these results is the first implementation commit, `a9897aa`, on this branch. No firmware
was flashed and no Pi application was installed by these checks.

The build used Arduino CLI 1.5.1, Arduino megaAVR core 1.8.8 and board
`arduino:megaavr:nona4809`. C and C++ flags were
`-Os -ffunction-sections -fdata-sections -flto`; linker flags were
`-Wl,--gc-sections -flto`. This first build predates the outlining options now
in [Development_and_Validation.md](Development_and_Validation.md#nano-board-build).
The default includes all five receiver profiles with `ENABLE_GNSS_CONTROL=1`
and `ENABLE_DIAGNOSTIC_TELEMETRY=0`. The legacy build changes
`ENABLE_GNSS_CONTROL` to `0`.

| Build                     | Flash bytes used | Flash capacity | Flash bytes spare | Static SRAM bytes used | SRAM capacity |
| ------------------------- | ---------------- | -------------- | ----------------- | ---------------------- | ------------- |
| Default all five profiles | 48,900           | 49,152         | 252               | 2,845                  | 6,144         |
| Legacy GNSS control off   | 38,520           | 49,152         | 10,632            | 1,903                  | 6,144         |

- [x] Recorded source scope, toolchain, build flags and compact diagnostic
  default. Both default and legacy AVR builds passed.
- [x] Broad top-level Python tests: **331 passed, 1 skipped**. The skipped
  historical 67-day regression in [test_pps.py](../../tests/test_pps.py) requires
  external data through `PPS_67DAYS_DIR`, which was not configured. That test
  was not executed successfully.
- [x] Final focused firmware regressions: **22 passed in 10.95 seconds**.
  Coverage includes saved settings/EEPROM, source integration and PPS behavior
  in [test_pps_firmware.py](../../tests/test_pps_firmware.py), u-blox protocol in
  [test_gnss_controller.py](../../tests/test_gnss_controller.py), PMTK configuration
  and RMC validation in [test_adafruit_gps.py](../../tests/test_adafruit_gps.py),
  shared source/status integration and runtime Serial1 conflict checks in
  [test_timing_reference.py](../../tests/test_timing_reference.py), optical capture
  in [test_optical_polarity.py](../../tests/test_optical_polarity.py), and
  [firmware parity](../../tests/test_firmware_parity.py). These cover failure,
  freshness, rollover and recovery cases without establishing hardware timing
  accuracy.
- [x] Capture reconstruction: six sweeps of **5,500,164 cases each** passed,
  including both-polarity alignment. The final linked AVR check verified the
  initial/retry four-`LDS` read pairs for TCB1 and TCB2 and their six-tick skew.
  See the [capture checker](../../tools/capture_reconstruction/check_reconstruction.py).
- [x] Reviewed flash/static SRAM use and estimated EEPROM-operation stack use.
  Static allocation and stack estimates do not establish measured board margin.
- [x] Documentation audit, explicit new/edited-file link checks, raw Markdown
  table alignment and whitespace checks passed.
- [ ] Measure stack/SRAM low-water margin on the board under combined
  receiver/UART/capture load. This remains part of physical acceptance.

These results verify software behavior, build fit and linked capture
instructions. They do not establish electrical validity, physical continuity
under load, or absolute PPS/UTC accuracy. All physical acceptance below remains
open.

### Shared Pi stream and compiler option follow-up

The follow-up was verified on 4 November 2026 as uncommitted changes based on
`a9897aa`, for the subsequent shared-stream implementation commit on this branch.
The EEPROM codec, tunable registry and PPS algorithms were checked byte-for-byte
unchanged from `a9897aa`; all five receiver profiles are retained. No merge,
firmware flash or Pi application installation was performed.

The builds use Arduino CLI 1.5.1, megaAVR core 1.8.8 and
`arduino:megaavr:nona4809`, with both C and C++ flags
`-Os -ffunction-sections -fdata-sections -flto -mcall-prologues -fno-inline-small-functions`
and linker flags `-Wl,--gc-sections -flto`. The default keeps
`ENABLE_GNSS_CONTROL=1` and `ENABLE_DIAGNOSTIC_TELEMETRY=0`; the legacy build
sets `ENABLE_GNSS_CONTROL=0`.

| Build                     | Flash bytes used | Flash capacity | Flash bytes spare | Static SRAM bytes used | SRAM capacity |
| ------------------------- | ---------------- | -------------- | ----------------- | ---------------------- | ------------- |
| Default all five profiles | 47,894           | 49,152         | 1,258             | 2,865                  | 6,144         |
| Legacy GNSS control off   | 37,370           | 49,152         | 11,782            | 1,903                  | 6,144         |

- [x] Recorded checked source scope, CLI/core versions, exact flags and successful
  default/legacy builds, including the receiver-output changes.
- [x] Focused u-blox, PMTK, source integration, settings, PPS, optical and parity
  regressions: **22 passed in 10.71 seconds**, including output-cadence
  configuration ACK/readback.
- [x] Final outlined capture build: all six sweeps of **5,500,164 cases each**,
  both-polarity alignment and linked TCB1/TCB2 initial/retry four-`LDS` read pairs
  with six-tick skew passed.
- [x] Real gpsd **3.27.5** passive `-n -b` integration and Pi health checks:
  **9 passed in 5.07 seconds**. A pseudo-terminal supplied synthetic NMEA at
  the shared cadence, including PMTK identification/ACK and UBX configuration
  readback replies interleaved with the stream. The unchanged Pi collector reported fresh UTC-bearing TPV, a 3D
  fix, eight visible satellites, six used satellites and HDOP 1.4. The test
  confirmed gpsd sent no bytes back toward the simulated receiver.
- [x] Final broad top-level and Pi health regression run: **340 passed,
  1 skipped in 66.78 seconds**. The sole skip was the historical 67-day test
  in [test_pps.py](../../tests/test_pps.py), because `PPS_67DAYS_DIR` was not
  configured. The real-gpsd integration test executed with host gpsd 3.27.5
  through `GPSD_BIN`; it was not skipped. The final source was unchanged from
  the measured 47,894-byte default build.
- [x] Documentation audit passed; updated guide links, Markdown table alignment
  and whitespace were checked.

The [real-gpsd integration test](../../tests/raspberry_pi/test_gpsd_nmea_integration.py)
uses `GPSD_BIN` or a `gpsd` executable on `PATH`; it skips when neither is
available. CI installs gpsd for the Python matrix and retains its version with
the validation artifacts. The successful pseudo-terminal test used real gpsd
and the production Pi collector, with a synthetic NMEA source. It did not test
a physical receiver, Pi wiring, UART electrical load, or parsing of actual
receiver configuration replies.

Board stack margin, receiver-stream compatibility on each physical module and
correct chrony UTC/PPS second association remain open physical acceptance
requirements below. These software checks establish neither hardware validity
nor independent absolute PPS accuracy.

### GitHub Actions verification at 28aa919

The [Repository validation run on 4 November 2026](https://github.com/flynnr2/Arduino.Pendulum.Timer/actions/runs/41875332420)
passed all four jobs at `28aa919b8fca149ed4194a86b86058249ec3043d`:
Python 3.11, Python 3.14, Nano Every build/capture checks, and dashboard/docs.
Each Python version reported **981 passed, 1 skipped**; only the external-data
67-day regression was skipped. The real gpsd integration executed successfully
on Ubuntu gpsd 3.25. The Python 3.11 job also passed the deprecated Uno host
regressions. The Nano build retained the 47,894-byte flash / 2,865-byte static
SRAM footprint above. The final commit fixes CI test isolation and read-only
access to the simulated GPS device; firmware source and build flags are unchanged.
Physical acceptance remains open.

## Overnight capture validation on 18 November 2026

The deployed firmware `a70703cbe335` passed the overnight capture-health review
across five preserved segments: 53,030 PPS records, 26,525 periods and 100,883
raw records. Within each recording session there were no unexplained capture
gaps, drop-counter growth, PPS lock loss after normal startup, malformed replay
records or recurrence of the binary-memory dump. Detailed traces and measured
evidence remain in the private workbench; these counts are a validation summary,
not public example data or an independent absolute-accuracy claim.

The planned Pi application deployment for PR #570 at 00:29 UTC was a documented
23.8-second maintenance boundary, including the expected USB-open Nano reset;
there was no Nano firmware flash. The first post-restart records already had
`drop_pps=2`, which remained constant afterwards. This is a startup baseline,
not new overnight drop growth; the recordings do not establish its mechanism.
The earlier host-UTC clock step is also distinct from capture continuity.

The user accepted this overnight result as the conditional integration gate.
The known antenna-handling overread remains unresolved and accepted as a
low-urgency edge case; the remaining hardware acceptance matrix is deferred.
Integration checks and CI are still pending, so this record does not claim a
completed merge or full hardware acceptance and authorizes no further flash
or Pi installation.

## Board acceptance on arrival

The A–J matrix remained open after the overnight review. Run it in order on
the board and firmware under test. Stage I requires a spare Nano and controlled
fault fixtures. For each check, record a dated `PASS`, `FAIL`, `BLOCKED` or
`NOT TESTED`, the evidence filename and the reason for any excluded coverage.

### Bench record and equipment

Copy this record into the acceptance notes for each board/module combination:

```text
Run ID / date / operator:
Carrier revision / serial / assembly options / jumper positions:
Nano identity / supply arrangement / clock source:
Firmware source SHA / binary SHA-256 / build flags / CLI and core versions:
Receiver profile / exact module and breakout / receiver firmware / backup power:
Photogate part / output type / blocked level measured at D9 / pull-up:
External PPS source / qualification basis / voltage and conditioning:
Pi identity / OS / installed application revision / gpsd version and options:
Scope or logic analyzer / probes / generator settings and connection points:
Evidence folder / USB log / UART trace / scope files / Pi recording:
Test ID / stimulus / expected and actual result / elapsed time / restoration:
PASS, FAIL, BLOCKED or NOT TESTED / evidence filename:
Final saved settings / outstanding defects / reviewer:
```

Have the actual board schematic/assembly guide, a meter, current-limited bench
supply, scope or logic analyzer, USB capture laptop, antenna, and each receiver
and photogate intended for use. Add a correctly conditioned pulse/optical
pattern generator, switched external PPS plug and a spare Nano for fault tests.
GNSS malformed-message and EEPROM image/write-failure tests need additional
fixtures; identify them before claiming that coverage. Save raw records as well
as screenshots. Keep bench/fault recordings separate from clean pendulum data;
a test within a later date range is not automatically a clean measurement.

### A. Identity, electrical checks and build readiness

- [ ] **A1 — Inspect before power.** Record board revision, fitted parts,
  connector orientation and all jumper positions. Check shorts, ground paths,
  rail separation and the actual source-detect/jack wiring against that
  revision's schematic. The earlier [wiring guide](../Nano.Every/Wiring.md) supplies signal
  constraints; it does not replace the new carrier's pin schedule.
- [ ] **A2 — Check rails and signal domains.** Measure supply rails under load,
  including the capture-side 5 V rail and receiver/oscillator supplies. Confirm
  Pi-facing signals stay in their 3.3 V domain, the Nano receives conditioned
  clock/PPS/photogate levels, and the sensor emitter has its specified current
  limiting. Check that USB and bench supplies do not drive each other.
- [ ] **A3 — Verify clock before running the default build.** Confirm the
  external clock reaches D2/PA0 at the selected `F_CPU` (16 MHz for the tested
  default), with valid levels and edges. Match `USE_EXTCLK_MAIN` to the assembly;
  a missing external clock is not evidence of a receiver/EEPROM fault.
- [ ] **A4 — Verify UART and PPS paths.** D0/RX and D1/TX belong to GNSS
  `Serial1`; USB carries Nano commands and records. Verify receiver TX fans out
  to Nano RX and Pi RX through the correct conditioning, only Nano TX drives
  receiver RX, and Pi TX is disconnected. Trace GNSS PPS to the unswitched Pi
  branch and the Nano's selected/conditioned PPS input. No 5 V signal may reach
  Pi GPIO. Record the PPS route and D3 mode for the actual revision.
- [ ] **A5 — Identify the exact candidate.** Retain binary hash, source SHA,
  build report and linked capture-check output using the
  [tested build flags](Development_and_Validation.md#nano-board-build).
  Use the reviewed current candidate and matching current software evidence;
  historical `28aa919` results below do not verify later changes. Default is
  the production profile, GNSS control enabled, compact diagnostics and USB
  commands/data. Record current flash/static SRAM use from its own build report;
  do not reuse a historical footprint as the expected current result.

### B. First startup, commands and recording contract

Perform this and later powered firmware stages only in the authorized bench
session. Open the USB log before resetting the Nano. Send these inspection
commands one at a time; wait for each reply:

```text
emit startup
emit meta
help tunables
get opticalBlockedHigh
get receiverProfile
get receiverTimingMode
get externalPpsQualified
reference status
```

- [ ] **B1 — Capture startup identity.** Save `build_id`, `schema`, `eep`, CFG
  and SCH records. Match the stamped Git revision, dirty status and feature mask
  to the build manifest and binary hash. Confirm the same identity appears on
  `emit startup`. Verify that `emit meta` also includes `build_id` and the active
  `settings` before CFG/SCH. `git=unknown`
  or dirty source cannot establish an exact clean revision. Confirm EEPROM
  schema 7 and complete metadata reach the host.
- [ ] **B2 — Check command replies.** Help and registered values remain
  usable, `get` returns `STS,OK,get,<name>,<value>`, and reference status emits
  `STS,PROGRESS_UPDATE,ref,...`. `reference restart` later acknowledges
  `STS,OK,reference,restart`; readiness must be observed separately.
- [ ] **B3 — Check capture transport.** Run a known optical pattern and PPS
  with a host actively draining USB. Confirm the host accepts the declared
  CSW/CPS schemas, sequences and timestamps. GNSS NMEA/UBX/PMTK bytes must not
  appear as a raw bridge in the USB recording. A USB open/close or command
  session must not unexpectedly reset/reconfigure the Nano or mix serial owners.
- [ ] **B4 — Exercise command rejection.** Try unknown names, missing/extra
  arguments, malformed numbers, out-of-range values, a write to
  `receiverProfile`, and a timing mode unsupported by the target. Capture the
  error STS and verify previous live values
  with `get`, then reboot and verify saved values. A rejected command must not
  report success or apply a partial configuration.

Interpret the three reference fields separately throughout this checklist:
`eligible` is source admission; `pps_health` is the existing shared interval/
continuity result; `pps` is the discipliner state (`0` no PPS, `1` acquiring,
`2` locked, `3` holdover). A configuration ACK is not eligibility or lock.

### C. Normal EEPROM persistence, reset and recovery

Use the [persistent settings table](#persistent-settings) for names, units and
ranges. Each successful `set` for those fields saves immediately. The separate
[`verbosity` control](Command_Interface_Contract.md#runtime-diagnostic-verbosity)
only changes RAM. Keep before/after settings lists and the `eep` diagnostics, including
slot codes, sequence, loaded schema, migration and protection flags.

- [ ] **C1 — Blank-device boot.** On a known blank spare device, confirm the
  compiled profile ID, optical blocked HIGH, navigation mode, external assurance
  0, survey 600 s, accuracy 500 cm and zero fixed coordinates. Blank
  slots need not already be valid redundant saved records. Save a setting,
  reboot, then repair/check redundancy as appropriate.
- [ ] **C2 — Save writable settings.** Exercise the writable fields above and active
  PPS settings with distinct valid test values, including a negative ECEF
  coordinate. Confirm `get ppsMetrologyGraceMs` reads the compatibility field
  and `set` rejects it. Use a timing-capable build and set valid coordinates
  before entering fixed mode. Verify
  each ACK, immediate `get`, reset-button restart and full power-cycle readback.
  No unrelated PPS or optical setting may change.
- [ ] **C3 — Repeated/lost-reply save.** With both current slots valid and
  redundant, repeat a same-value `set` and simulate a lost host reply followed
  by retry. Confirm values persist and the journal sequence/image does not
  change. First-time migration or redundancy repair may legitimately write;
  record that starting state rather than treating every same-value save alike.
- [ ] **C4 — Repair from saved state.** On the spare, damage one slot using the
  controlled EEPROM fixture. Boot from the intact slot, run `repair eeprom`,
  reboot and confirm both slots valid with the same settings. Repair is
  idempotent on a healthy journal. With no valid saved source it must return an
  error rather than invent a saved configuration from defaults or RAM.
- [ ] **C5 — Durable explicit reset.** Save recognizable non-default values,
  run `reset defaults`, capture its ACK and reboot twice, including full power
  removal. Defaults must win over older higher-sequence records. Optical
  partial state and PPS acquisition restart, receiver timing mode returns to
  navigation, and external assurance returns to 0. Check that the profile ID
  still matches the compiled target. Inspect redundancy separately: successful
  reset guarantees durable defaults even if its second redundant write fails.
  Leave the board in the documented test configuration afterwards.

### D. Optical polarity and output-driver matrix

Firmware selects the meaning of the logic level at Nano D9; output-driver
compatibility and any pull-up/level conditioning are electrical checks. This
setting does not turn a driven output into open collector. Test all four cases
with real sensors where available and a labelled electrical fixture otherwise.
Use `set opticalBlockedHigh 1` or `set opticalBlockedHigh 0` as appropriate:

| Case | Output driver                             | Beam blocked at D9 | Setting                | Result / evidence |
| ---- | ----------------------------------------- | ------------------ | ---------------------- | ----------------- |
| D1a  | Open collector with suitable pull-up      | HIGH               | `opticalBlockedHigh=1` | Pending           |
| D1b  | Open collector with suitable pull-up      | LOW                | `opticalBlockedHigh=0` | Pending           |
| D1c  | Totem-pole / driven, suitably conditioned | HIGH               | `opticalBlockedHigh=1` | Pending           |
| D1d  | Totem-pole / driven, suitably conditioned | LOW                | `opticalBlockedHigh=0` | Pending           |

- [ ] **D1 — Electrical matrix.** Measure open/blocked levels and edge quality
  at the sensor, conditioning output and D9 for each case. Confirm correct
  pull-up and no output contention. Include the existing OPB912W55Z: the
  documented inverted TTL driven output is HIGH when blocked, using setting 1
  through the non-inverting conditioning path. Record the exact part suffix;
  a fixture result does not accept an untested sensor assembly.
- [ ] **D2 — Equivalent capture.** Feed the same known four-edge period pattern
  in both electrical polarities with the matching setting. Canonical edges 0/2
  open the beam and 1/3 block it; open-beam intervals, direction and full period
  must agree. Compare captured counts to the applied sequence, including a
  counter rollover. Normalization must not add/subtract timestamp offsets.
- [ ] **D3 — Change during a period.** Change polarity with partial/queued edges
  present. The incomplete period must be discarded, and the next complete period
  must use only the new interpretation. Reboot and verify persistence. Deliberate
  transition losses are recorded; later valid periods must remain continuous.

### E. Receiver profiles, startup and RAM-only configuration

Repeat this stage for every physical module/firmware version intended for use.
Build the target for each module. Receiver identification checks compatibility
with that target.

| Profile | Receiver                                    | Initial baud   | Timing modes to test              | Result / evidence |
| ------- | ------------------------------------------- | -------------- | --------------------------------- | ----------------- |
| 0       | PPS only                                    | Not applicable | PPS capture                       | Pending           |
| 1       | NEO-M8T                                     | 9600           | Navigation, survey-in, fixed ECEF | Pending           |
| 2       | NEO-F10T                                    | 38400          | Navigation, survey-in, fixed ECEF | Pending           |
| 3       | MAX-M10S                                    | 9600           | Navigation only                   | Pending           |
| 4       | ZED-F9T                                     | 38400          | Navigation, survey-in, fixed ECEF | Pending           |
| 5       | PPS-capable Adafruit Ultimate GPS V3 / PMTK | 38400          | Navigation only                   | Pending           |
| 6       | MAX-M8Q                                     | 9600           | Navigation only                   | Pending           |

u-blox discovery can try alternate rates; use the actual `baud` in reference
status for the Pi. Profile 5 discovers the current receiver baud and migrates to
38400. These rows describe firmware paths,
not prior physical certification of the named modules.

- [ ] **E1 — Compiled target and saved settings.** On a spare Nano, boot a
  GNSS build from blank EEPROM and from a legacy schema 7 image that specifies
  a different receiver profile. Confirm startup configures the compiled
  receiver. Check that compatible timing modes survive and unsupported modes
  fall back to navigation. On a PPS-only build, verify profile ID 0 and pulse
  capture. For the wrong physical receiver on a GNSS build, confirm failed
  identification or timeout where the driver can distinguish it.
- [ ] **E2 — Identification/configuration.** Capture receiver identity or PMTK
  family reply, selected baud, setup transactions, ACKs and readbacks. Expect
  `cfg=4,err=0` only on successful setup (`cfg=5` means failed). Do not accept a
  matching model label in Nano status alone as physical identity evidence.
  Obtain fresh qualifying receiver status and check eligibility separately.
- [ ] **E3 — u-blox settings.** Verify the profile-appropriate TP5/TMODE2 or
  VALSET/VALGET sequence and resulting 1 Hz, rising-marker, UTC-grid pulse
  configuration, with the requested 100 ms pulse duration. Check UART1 on M8T
  and M8Q for preserved port settings with UBX+NMEA enabled. Verify that only
  M8T receives TMODE2. Modern profiles
  must also read back UART1 UBX+NMEA and one-second navigation epochs. Compare
  observed PPS polarity/rate at the board with configuration readback.
- [ ] **E4 — Timing modes.** On supported timing receivers, test navigation,
  survey-in before completion, completed survey at the configured minimum time/
  accuracy, and fixed ECEF with a valid known location. Incomplete/poor survey
  must not admit GNSS. Reject zero fixed position and unsupported M8Q/M10S/Adafruit
  timing modes without altering the prior saved/live configuration. Restore the
  intended operating mode after testing.
- [ ] **E5 — Adafruit path.** Verify actual breakout identity and fitted PPS
  hardware separately from the `PMTK705` family reply to `PMTK605`. Require
  `PMTK314` success ACK, exact `PMTK414`/`PMTK514` readback for RMC rate 1,
  GGA rate 0 and the configured GSA/GSV rates. Accept the 19-field or 22-field layout with
  zero extension rates, then `PMTK220,1000` success ACK. There is no separate
  interval readback here: observe one-second RMC progression. Check actual PPS levels,
  rate and polarity; PMTK setup does not certify or configure the u-blox pulse
  settings in E3.
- [ ] **E6 — Power sequencing and restart.** Capture both powered together,
  receiver before Nano, Nano before receiver, Nano-only reset and receiver-only
  power-cycle, recording backup-power state. Nano settings persist and setup
  can recover/restart. Repeat after a Pi reboot/USB reconnect. Confirm changing
  receiver settings initiates setup, whereas `get`/inspection and unrelated
  optical/PPS tuning changes do not reconfigure the receiver.
  Inspect transactions for RAM-only writes: no u-blox persistent save/layer or
  PMTK nonvolatile save request. Where safely practical, power the receiver
  without the Nano writer and inspect the pre-setup state; battery-backed RAM
  surviving a supply cut is not proof of a nonvolatile save.

### F. PPS health, eligibility and jack selection

Keep using the existing shared `PpsEdgeFilter`/`PpsValidator`. Compare functional
classification and recovery with controlled pulses; do not develop a second
per-receiver PPS-health algorithm or an absolute-accuracy benchmark against the
oscillator being disciplined by those pulses.

- [ ] **F1 — Pulse and receiver loss.** Acquire and lock, then disconnect PPS
  while the receiver continues reporting. Check that the PPS engine loses pulse
  health and lock, and that new RMC has no qualifying PPS association. Repeat
  with good pulses and a stopped UART stream. Check stale receiver admission
  after 2,500 ms and continued processing of the raw pulses.
- [ ] **F2 — Status validation/recovery.** For u-blox test invalid UTC/pulse
  flags, non-advancing/replayed and malformed status, then valid advancing
  recovery; include survey status freshness in survey mode. NAV-PVT GPS time
  and TIM-TP UTC time must advance independently and remain fresh; do not
  require their time-of-week values to match across the leap-second offset.
  Confirm matched, advancing whole-second RMC on all GNSS targets. Test date rollover,
  invalid fix/date/time, duplicates, replay, bad checksum and second `60` using
  the fault fixture where natural events cannot be reproduced. Replays must not
  refresh eligibility. Resume a valid stream and confirm clean reacquisition.
- [ ] **F3 — Same health sequence across sources.** Apply the same healthy,
  missing, doubled, short/long-interval and interrupted pulse sequence to the
  selected external input and each receiver path in use. Hold admission
  conditions equivalent, allow reprime, and compare `pps_health` classifications
  and acquisition/recovery with the baseline. No profile-specific health score
  or additional PPS evaluator is expected. Keep qualification failures distinct.
- [ ] **F4 — Detect/debounce.** Scope D3 and selected PPS while changing the
  board's source control. Test contact bounce shorter than 30 ms. After 30 ms
  continuous HIGH select GNSS; after continuous LOW select external. During
  instability `stable=0,eligible=0`; old selection text may remain until stable.
  No mixed-source interval or false lock may survive the transition. Repeat
  during acquisition and after lock; fresh acquisition is expected after reprime.
- [ ] **F5 — External assurance and missing signal.** With external selected, test
  `externalPpsQualified=0` (no admission) and 1 (operator admission) using a
  verified source. Missing/bad PPS must still prevent lock. With the external
  signal absent and GNSS healthy, verify external remains selected. With
  assurance 1, `eligible=1,pps_health=0` is a legitimate
  dead-source result once pulse health expires; `eligible` alone does not
  assert pulse presence.
- [ ] **F6 — Physical routing.** Test the configured PPS route, source-mode
  indication and disconnected input against the actual schematic. Verify that
  an open route loses pulse health and lock even when the source is eligible.
  Check that the Pi continues receiving raw GNSS PPS through Nano source changes.
- [ ] **F7 — Holdover timing.** Record saved `ppsStaleMs`, `ppsIsrStaleMs`,
  `ppsHoldoverMs`, `ppsAcquireMinMs` and lock counts. Test loss after lock,
  bounded holdover expiry and recovery using those settings (default acquisition
  dwell and holdover are each 60 s; pulse freshness defaults are 2200 ms).
  On the controlled delayed-foreground fixture, resume after the stale boundary
  plus holdover limit and confirm no fresh full holdover period is granted.
  A deferred fixture check stays open; this is not a reason to add scoring code.

### G. Shared GNSS output and Pi Zero 2 W integration

Use the [passive-monitor commissioning guide](../Raspberry.Pi/TIMEKEEPING.md#nano-owned-gnss-receiver)
and [Pi acceptance checks](../Raspberry.Pi/HARDWARE_TESTS.md#receive-only-gnss-monitor-acceptance).
Verify the installed Pi application revision separately from its checkout.
This checklist does not install/update the Pi application or change its services.

- [ ] **G1 — One configuration writer.** Confirm the effective gpsd command
  uses `-n -b`, the intended GNSS UART at the Nano-discovered baud, and no
  discovery of Nano USB. Verify Pi TX remains disconnected. Observe the receiver
  RX path and confirm only the Nano sends setup bytes; gpsd restart must not
  create another writer.
- [ ] **G2 — Actual receiver stream.** For each receiver tested in E, verify
  RMC at one-second cadence and GGA absent. With diagnostics enabled, verify GSA
  each second and complete GSV groups every five navigation epochs (about 5 s).
  With diagnostics disabled, verify GSA and GSV are absent. Allow constellation/talker variants and multiple sentences
  per epoch: cadence does not mean exactly one GSA/GSV line. Retain a trace long
  enough for multiple complete sky cycles. Include Nano startup/restart with
  actual UBX/PMTK replies interleaved, not just synthetic NMEA.
- [ ] **G3 — Pi consumer output.** Verify fresh UTC TPV in both modes. With
  diagnostics enabled, confirm fix mode, full SKY, visible/used counts and HDOP
  match the receiver trace. With diagnostics disabled, confirm the dashboard
  shows the firmware setting and receives fresh fix reports without waiting for SKY.
  Verify stale/unavailable behavior on GNSS loss and recovery without stopping
  Nano capture. Preserve the Pi recording and status evidence.
- [ ] **G4 — PPS second association.** Verify Pi PPS events continue once per
  second on the unswitched GNSS branch even with Nano external PPS selected.
  Complete the existing chrony acceptance, including date/whole-second
  association against an independent UTC source and recorded comparison path.
  Recheck the NMEA offset after the sentence schedule changes; do not assume
  the correction measured with GGA still applies to RMC time samples.
  Nano USB delivery is not a precision PPS reference. This functional check
  does not require benchmarking PPS against its own disciplined oscillator.

### H. Combined load, compiler changes and memory margin

- [ ] **H1 — Representative load.** Run optical capture, PPS, full configured
  GNSS traffic and busy USB commands/output together, with the host draining
  data. Include receiver setup/restart, valid EEPROM saves and same-value retries.
  Record rates, command-response times, queue drops and CSW/CPS sequence gaps.
  At intended operating load require no unexplained gaps, capture overflows,
  malformed output or unexpected reset; label intentional test transitions.
  After initial lock, require no growth in GNSS bad-frame counts or loss of
  eligibility/lock during saves, same-value retries and repeated `emit startup`.
  Deliberate `reference restart` commands have separate reacquisition windows.
- [ ] **H2 — Saturation and recovery.** Separately apply sustained malformed/
  oversized UART input, missing ACKs and temporary host USB backpressure. Capture
  and command handling must not become permanently stuck; release the fault and
  check recovery and fresh status. Record any bounded losses under deliberate
  overload rather than treating overload as normal loss-free operation.
- [ ] **H3 — Outlined-build timing.** On the exact optimized candidate, compare
  known input edge patterns with captured intervals and baseline behavior under
  both polarities/load. Retain the linked four-LDS/six-tick capture check and
  scope evidence; passing the build alone does not validate changed call timing.
  Capture/discipline residuals against the oscillator remain system diagnostics.
- [ ] **H3a — Common-PPS capture-path comparison.** Complete the procedure below
  with one PPS source routed to both optical and normal PPS inputs. Record raw
  and corrected deltas at idle and under combined UART/USB load, including local
  counter and shared-timeline rollover. This checks capture-path alignment and
  filter compensation; it does not measure absolute PPS accuracy.
- [ ] **H4 — Measure stack margin.** Use an approved instrumented spare-board
  build or debugger/canary method that observes deep EEPROM operations plus ISR
  nesting under combined load. Record method, instrumentation differences,
  worst observed reserve and reviewed acceptance margin. A bench image can
  paint unused SRAM before capture setup and report the smallest untouched
  region during the run. Record the build identity and preserve reports before
  any reset, which starts a new measurement. The compiler's static SRAM figure
  describes allocation at link time. Repeat behavioral and load checks on the
  uninstrumented candidate.
- [ ] **H5 — Soak.** Proposed minimum: a 24-hour combined run on the intended
  receiver/sensor configuration after the short tests pass. Record actual
  duration, rates, supply conditions and every gap/reset/state transition.
  Exercise a planned receiver loss, external plug cycle and Nano power recovery
  in separate labelled intervals, then require stable recovery. A short pass on
  one module does not close another module's E/G rows.

#### H3a procedure and expected deltas

1. **Prepare a capture baseline.** Build through
   `python3 tools/build_nano.py --profile capture-only --build-path build/capture-only`
   and retain the manifest, binary identity and compiler flags. This disables
   latency instrumentation while keeping the normal CSW/CPS record contract.
   Check flash/SRAM fit before any later authorized loading. This procedure
   does not authorize a flash now. The legacy dual-PPS selector and pairing
   records are retired; no global capture-counter alignment is required.
2. **Split one source into two suitable input paths.** Disconnect the photogate
   output before feeding its input. Through appropriate level conditioning,
   feed the same non-inverted PPS to Nano D9/PB0 (TCB1 optical) and the normal
   PPS path to A3/D17/PD0 (TCB2). Follow the actual carrier's jack/JP4 routing and
   keep source selection stable. Do not join driven outputs or connect 5 V to
   Pi GPIO. Scope both Nano pins and record relative rising-edge delay, levels
   and pulse width; buffers/cables can add real path skew. Supply complete
   HIGH/LOW pulses so optical capture can rearm for each rising transition.
3. **Select physical rising edges offline.** Record the saved optical polarity.
   CSW contains five corrected optical timestamps: physical rising edges are
   indices `0,2,4` when `opticalBlockedHigh=0`, or `1,3` when it is `1`.
   Deduplicate each shared edge4/next-edge0 boundary. Startup priming is handled
   by the capture assembler; exclude partial first/tail batches rather than
   requiring synchronized sequence counters. Pair rising optical timestamps
   to corrected CPS `edge_tcb0` by wrap-aware shared time and known pulse
   cadence, never row sequence equality or USB arrival order. Exclude/segment
   gaps, drop-counter changes, resets and ambiguous or missing pairs. Do not
   pair an optical falling edge one pulse-width later to a PPS rising edge.
4. **Capture raw context with every-event tracing.** Build with
   `python3 tools/build_nano.py --profile every-event --build-path build/every-event`.
   Retain LT events with `t=1,e=T/K` for optical and `t=2,e=P` for PPS, using
   the saved polarity/timestamps to select physical rises. `c` is raw `cap16`,
   `l` is `latency16`, `n` is raw `CNT`, and `x` is corrected shared time.
   `s` is source-local; equal `s` does not identify a pair. Apply the same
   wrap-aware time pairing and exclusions, and inspect LTS trace drops.
   Every-event tracing can alter service load and still lose ring events;
   compare with the capture-only baseline. Save original USB and scope records,
   pairing/exclusion counts, manifests and analysis under `workbench/`.

The sign convention is **optical/TCB1 minus PPS/TCB2**, in timer ticks. All three
TCBs use `CLK_PER / 1`. TCB1's `TCB_FILTER_bm` adds **four clock cycles** while
TCB2 has that filter off: **250 ns at 16 MHz**. This is the TCB input-filter
asymmetry, not a four-cycle EVSYS-channel routing correction.

| Measurement                                           | Expected interpretation                                                                                                                           |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| Optical hardware capture before compensation          | Four filter ticks plus actual input-path skew and sampling variation.                                                                             |
| Raw local `optical cap16 - PPS cap16` from paired LT  | Local timer phase difference plus four filter ticks and path skew; not necessarily `+4`.                                                          |
| Corrected CSW minus CPS timestamps (or paired LT `x`) | Already filter-compensated; should cluster near zero for simultaneous equivalent paths, allowing measured electrical skew and sampling variation. |

Ordinary signed subtraction of local 16-bit registers can jump by
**+/-65536 ticks** when one wraps before the other. Retain the raw values and
use 16-bit modular subtraction for phase interpretation; a raw wrap jump alone
is not a capture glitch. Compute corrected deltas offline with wrap-aware
32-bit subtraction for closely spaced edges. Do not subtract another four
ticks or use ISR-entry/USB-arrival timing as the captured edge.

5. **Exercise timing and load.** Collect repeated pairs at idle and during H1's
   receiver traffic and USB command/output load, with the host draining data.
   Include local 16-bit rollover and shared 32-bit rollover (about 268.4 s at
   16 MHz). Record coverage, gaps, central offset, spread and extrema for both
   deltas, distinguishing raw modular behavior from corrected shared time.
6. **Judge and restore.** Require a stable corrected cluster consistent with
   scoped input skew/sampling uncertainty, without unexplained load-dependent
   shifts, rollover steps or matching losses in steady operation. Record the
   measured tolerance and instrument basis; the code establishes no universal
   numerical pass band. Do not require raw delta `+4` or every corrected sample
   to equal zero. Restore intended polarity and normal wiring, then repeat
   normal capture on the candidate with the production profile.

Use the [capture reconstruction contract](Capture_Timebase_Architecture.md#4-projection-to-shared-timeline)
when interpreting these records. This is a shared-input capture/continuity test,
not a PPS disciplining correction or an absolute accuracy benchmark against an
oscillator disciplined by that same PPS.

### I. Spare-device and simulator fault coverage

Plan these fixtures now; execute them only during the later authorized bench
session. EEPROM seeding/erasure, timed power cuts and temporary test builds
belong on the spare. Retain EEPROM dumps and fixture revisions; there is no
production CLI command to seed arbitrary schemas or force a write failure.
Finish these cases before the restoration and final review in stage J.

- [ ] **I1 — Migration images.** Seed valid v6 slots at 0/64 with distinguishable
  old settings; test either damaged slot, newest-record selection and sequence
  wrap. Boot the candidate and verify retained PPS settings plus new-field
  defaults. First v7 commit must use address 128, preserving both legacy slots
  until committed. Reboot through mixed v6/v7 images and confirm correct choice.
- [ ] **I2 — Interrupted writes.** With identifiable old/new complete settings,
  cut power at controlled header, payload and final commit phases for save,
  migration, repair and reset, including first migration and sequence wrap.
  Record cut timing and EEPROM image. Reboot must select a complete recoverable
  configuration, never a mixture; where power fails before the first ever save
  commits, blank-device defaults are legitimate. If reset success was ACKed,
  defaults must remain durable. Random resets alone do not prove all phases.
- [ ] **I3 — Integrity/verification failures.** Exercise bad CRC/header/length,
  uncommitted records, semantically invalid payload with valid CRC and a corrupt
  sequence field. Inject write/readback failure; require error/no success ACK,
  previous live settings restored and a valid saved source preserved. Record
  slot diagnostics and outcome after reboot. Verify no-valid-source repair
  failure separately from the valid-source repair in C4.
- [ ] **I4 — Future-schema protection.** Seed a recognizable unsupported newer
  schema at each relevant slot location, including legacy address 64 and a mixed
  image with valid v7 at 128. Ordinary `set` and `repair eeprom` must fail without
  changing protected bytes. Explicit `reset defaults` is allowed to replace the
  image; after success/reboot it must yield durable defaults. Retain raw images
  showing protection and explicit replacement.
- [ ] **I5 — GNSS failure scripts.** Disconnect Nano RX/TX separately; test
  absent/wrong model, recoverable discovery baud versus unsupported baud, NAK,
  silence/timeouts, wrong readback, partial/oversized frames and bad checksums.
  Capture status/errors and show no acquisition stall or accidental admission.
  Restore the correct stream and verify `reference restart` recovery. Include
  the replay/date/invalid-status cases from F2; simulated replies test the Nano
  parser, not a claim about receiver hardware producing those replies naturally.
- [ ] **I6 — Alternate build policies where used.** On an explicitly identified
  test build, `CLI_ALLOW_MUTATIONS=0` must reject set/reset/repair/reference
  restart while allowing inspection. A Serial1 command/data routing conflict
  with GNSS enabled must report the error (`err=255`) and deny disciplining.
  Legacy `ENABLE_GNSS_CONTROL=0` reports `enabled=0,mode=legacy_pps` and needs its
  own matching wiring/transport check if retained for service. Do not substitute
  these binaries for default-candidate acceptance or assume the default has
  these policies. Return the spare to the identified candidate after testing.

### J. Restore and review

- [ ] **J1 — Restore intended settings.** Remove fault fixtures and test images,
  restore qualified source/mode, correct optical polarity and intended PPS
  tunings. Reboot and independently read back all settings. Photograph final
  jumper positions and save final reference, EEPROM and Pi status.
- [ ] **J2 — Reconcile evidence.** Map every completion workstream above to its
  dated A–J results. Keep failed/blocked cases and untested modules visible;
  resolve defects and rerun affected checks on the final candidate. No hardware
  checkbox is completed by the Actions result alone.
- [ ] **J3 — Review before later decisions.** Record the tested firmware binary,
  board/module coverage, stack result, soak outcome and remaining exclusions for
  user review. Acceptance does not itself merge `main`, program another Nano or
  deploy the Pi; those remain separate later actions.

## Upload and rollback

Schedule a Nano recording gap and mark the maintenance boundary. If the Pi
is connected, `pendulum-raw` owns USB. Release the port before opening a
serial monitor. Environmental and motion recording can continue.

```sh
sudo systemctl stop pendulum-raw pendulum-acquire
```

Capture `emit startup`, `reference status` and the current saved settings.
Keep the previous known-good HEX, manifest and receiver settings. Close the
monitor and any other process using the port before uploading.

To upload a new image use the [CLI procedure](../Nano.Every/Nano_Every_Quick_Start.md#upload-the-firmware)
or the [IDE procedure](../Nano.Every/Nano_Every_Setup.md#build-and-upload).
For an existing verified image, check the board's power and clock, identify
the port with `arduino-cli board list` and substitute the port and saved HEX
path below.

```sh
arduino-cli upload --fqbn arduino:megaavr:nona4809:mode=off --port YOUR_PORT --input-file /absolute/path/to/image.hex --verify --verbose Nano.Every
```

Retain the verification output. Reconnect at 115200 baud, request
`emit startup` and verify the expected identity, compiled receiver target and
`get receiverTimingMode`. Check
`reference status`. Follow the [live capture checks](../Nano.Every/Nano_Every_Setup.md#check-capture-in-serial-monitor)
and close the monitor. On a Pi station, reconnect USB, confirm the configured
by-id path and run `sudo systemctl start pendulum-raw pendulum-acquire`.
[Verify the recording](../Raspberry.Pi/SETUP_CHECKLIST.md#5-check-the-recording).

Saved settings can outlive a firmware update.
Avoid routine `reset defaults`, which overwrites them. For rollback, check
EEPROM schema compatibility and receiver RAM/baud as well as the uploaded
image. Follow the [EEPROM layout and recovery procedure](#eeprom-layout-and-recovery).

## Merge and deployment gate

Record software checks for the integration candidate and track physical
acceptance separately. See the [Nano upload procedure](#upload-and-rollback)
and [Pi deployment procedure](../Raspberry.Pi/INSTALL.md) for the corresponding
installation and revision checks.
