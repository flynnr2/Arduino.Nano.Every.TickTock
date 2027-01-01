# Protocol Wire Contract (Normative)

## Source of truth

[Nano.Every/src/PendulumProtocol.h](../../Nano.Every/src/PendulumProtocol.h) owns
record tags, schema IDs, field order, version constants and shared data models.
The Nano and receiving Uno must use byte-for-byte identical copies of this header.
`SerialParser.cpp` and `StatusTelemetry.cpp` own serialization. Receiver-specific
validation for the retained Uno belongs in its `PendulumProtocolReceiver.h`.
The Python consumers implement this same wire layout in
[`tools/nano_capture.py`](../../tools/nano_capture.py) and
[`Raspberry.Pi/pendulum_pi/protocol.py`](../../Raspberry.Pi/pendulum_pi/protocol.py);
consumer recovery policies are documented separately in the
[host parser guide](Host_Parser_State_Machine.md).

The firmware emits captured optical edges and PPS boundaries on a shared free-running
TCB0 counter. Duration calculation and PPS calibration belong to the receiving
host or offline analysis.

## Record families

| Tag   | Grammar                                 | Purpose                                                |
| ----- | --------------------------------------- | ------------------------------------------------------ |
| `CFG` | `CFG,<key>=<value>(,<key>=<value>)*`    | Capture contract and firmware identity                 |
| `STS` | `STS,<status_code>[,<payload...>]`      | Boot, status, command replies and optional diagnostics |
| `SCH` | `SCH,<tag>,<schema_id>,<csv_fields>`    | Complete declaration of one capture record schema      |
| `CSW` | `CSW,<nine unsigned integer values>`    | Five edges of a completed period and drop counters     |
| `CPS` | `CPS,<five or eight unsigned integers>` | One PPS capture and its status; layout follows `SCH`   |

`CFG` and both `SCH` declarations are emitted at startup, delayed metadata replay,
optional automatic startup replay, and on demand. The commands `emit meta` and
`emit startup` replay metadata without restarting acquisition.

`STS` codes are `OK`, `UNKNOWN_COMMAND`, `INVALID_PARAM`, `INVALID_VALUE`,
`INTERNAL_ERROR`, and `PROGRESS_UPDATE`. Payloads commonly start with a family,
but command errors and progress messages may contain free text. Preserve the
payload without assuming every status has key/value fields.

Versioned reference/PPS failure masks and retained transition snapshots are
documented in [Timing failure diagnostics](Timing_Diagnostics.md). They are
additive status records and leave the capture schemas unchanged.

## Period records

Each period record spans two swings. The tag `CSW`, the schema identifier
`canonical_swing_v2`, and the field name `drop_swing` are established wire
identifiers. One count in either `seq` or `drop_swing` represents one period
record. A swing (beat) is one direction of travel.

`SCH,CSW,canonical_swing_v2,...` declares this exact field order:

```text
seq,edge0_tcb0,edge1_tcb0,edge2_tcb0,edge3_tcb0,edge4_tcb0,drop_ir,drop_pps,drop_swing
```

All nine fields are unsigned 32-bit integers (`0..4294967295`). `seq` increments for each assembled
period record, including records lost when the ring is full. Consecutive period records share
the previous `edge4_tcb0` as the next `edge0_tcb0`. If the IR ring overflows,
the next retained edge marks a break. Complete periods already queued remain
intact. Assembly abandons the partial period and its allocated sequence number,
then waits for a fresh opening edge. The marker stays inside the Nano.

Edges are projected onto TCB0 at capture time. Projection compensates capture
age, aligns the timer reads, and subtracts the configured input-filter delay
(four ticks for the default IR input). No host filter-delay correction is needed.
See [Capture_Timebase_Architecture.md](Capture_Timebase_Architecture.md).

`drop_ir`, `drop_pps`, and `drop_swing` are cumulative capture/assembly drop
counters. A failed serial emission leaves the oldest completed period pending
for retry. If the period-record ring is full, the firmware drops the newly completed
period record and increments `drop_swing` by one. Serial loss must also be checked through sequence continuity.

## PPS records

The `every-event` profile and its `latency-trace` alias declare the
eight-field `SCH,CPS,canonical_pps_v1,...` layout.

```text
seq,edge_tcb0,gps_status,holdover_age_ms,cap16,latency16,now32,drop_pps
```

The `production`, `spike-only`, `capture-only` and `gnss-stats` profiles
declare the five-field `SCH,CPS,canonical_pps_v2,...` layout.

```text
seq,edge_tcb0,gps_status,holdover_age_ms,drop_pps
```

`edge_tcb0` is the reconstructed shared-counter capture timestamp. `cap16` is
the local captured 16-bit counter, `latency16` its modular capture age, and
`now32` the shared timestamp aligned to the capture-counter read. The default
PPS input has no filter delay. `gps_status` is `0=NO_PPS`, `1=ACQUIRING`,
`2=LOCKED`, or `3=HOLDOVER` (an 8-bit enum restricted to these four values).
`cap16` and `latency16` are unsigned 16-bit integers (`0..65535`);
`seq`, `edge_tcb0`, `holdover_age_ms`, `now32`, and `drop_pps` are unsigned
32-bit integers (`0..4294967295`). The wire contains decimal ASCII values, not
the in-memory struct order or binary widths. Capture values are nonnegative
integer tokens without signs, decimal points or scientific notation.

Both schemas carry the same edge timestamp, sequence and PPS health. Eligible
captures can receive a PPS UTC label in either schema. In `production` and
`spike-only`, the PPS `LT` record carries the raw latency evidence for events
that meet the threshold. `capture-only` and `gnss-stats` omit `LT` and `LTS`.

Each queued raw capture is emitted before classification. GPS state and holdover
age therefore describe the preceding processing state; a row does not prove
that its interval was accepted. Rejected extra captures remain visible. Failed
PPS sends are not retried; `drop_pps` counts capture-ring insertion failures,
not serial losses.

After a partial UART write, including a missing final newline, the transmitter
appends byte `0xff` and LF before any more output on that port. Both recorders
reject the damaged line even if its last field looks numeric. A stall while
writing the marker or LF leaves the remaining bytes pending. With no bytes
written there is no fragment to invalidate. A failed CSW stays queued for retry.

The counter timestamps and sequence numbers wrap modulo 2^32. At 16 MHz a full
counter wrap takes about 268.4 seconds. Reconstruct chronology from ordered
records and sequence continuity; the shared counter is not UTC. `gps_status`
describes Nano PPS health, not the Pi's chrony/gpsd status or UTC accuracy.
See [Pi timekeeping](../Raspberry.Pi/TIMEKEEPING.md) for the separate host time
sources and the current limit on associating captures with UTC.

## PPS UTC association

Firmware builds with GNSS UART support advertise `pps_utc=rmc_v1` in CFG, with
the pairing window in `pps_utc_min_ms` and `pps_utc_max_ms`. This advertises
the compiled capability on every GNSS target. The provisional 40–850 ms
bounds come from the 38400-baud Adafruit setup. Verify the window for the
selected receiver and mode. Independent absolute UTC validation remains open. The
firmware sends ordinary CPS at capture time and can subsequently send an
additive record.

```text
STS,PROGRESS_UPDATE,PPS_UTC,1,3,32000000,847108806
```

The three values after version `1` are the same CPS `seq` and `edge_tcb0`,
then whole seconds since `2000-01-01T00:00:00Z` on a calendar timescale with
86,400 seconds per day. The supported calendar years are 2000 through 2099.
An RMC leap-second value of 60 is ineligible. The Nano emits this record only
for a successfully sent CPS. A raw pulse without a usable RMC association
has no follow-up record. The record does not assert the quality of the Pi's
system clock or the absolute phase accuracy of the GNSS receiver. See
[commissioning](../Raspberry.Pi/TIMEKEEPING.md#pps-utc-in-pcps).

## Estimated PPS UTC

After the five-match recovery restores discipline, the Nano emits
an additive annotation for the single affected pulse. It carries its original
sequence and edge tick, and the whole UTC second inferred from the verified
pulse count.

```text
STS,PROGRESS_UPDATE,PPS_UTC_EST,1,3,32000000,847108806
```

Retain this annotation with the status stream. Recorder rows may already have
been written when it arrives. Derived views use `pps_utc_source=pps_count`;
independent UTC checks use directly matched anchors.

## Compact build identity

Every build emits its identity at startup and on both metadata replay commands.
This synthetic row shows the fields in wire order.

```text
STS,PROGRESS_UPDATE,build_id,git=0123456789ab,dirty=0,flags=0068,pps_utc=1,stack_canary=1,gnss_target=adafruit,gnss_diag=1,buf=1
```

`git` is the wrapper-injected 12-character Git revision; `dirty` is `0`, `1`, or
`unknown`; `flags` is the compiled hexadecimal
[feature mask](Config_Defines_Guide.md#compact-identity-feature-mask). Unstamped
builds explicitly report `git=unknown` and/or `dirty=unknown`. Reserved mask
bits 0, 1, 2, 7, 8, 9, 13 and 15 are zero in current builds. The active bits retain
their positions. A dirty revision identifies the base commit of local changes.
The separate `pps_utc=0|1` and `stack_canary=0|1` fields report these effective
capabilities. `gnss_target` gives the compiled receiver target. `gnss_diag=0|1`
reports whether the firmware requests GSA and GSV. Receiver setup and readback
status are reported separately. Older records may omit these fields. Retain the build manifest
and binary hash. This is source/configuration identity, not a firmware checksum
or confirmation of which device was programmed.

The `buf` field identifies UART and buffer diagnostics. A stock-core build
with `buf=0` lacks the integrity evidence needed for the GNSS single-report
recovery path. It still supports ordinary acquisition. A missing field on an
older build leaves this capability unknown. The `gnss-stats` profile appends
`rmc_stats=1` to identify [RMC fraction statistics](#rmc-fraction-statistics).

## Effective settings

Startup, `emit meta` and `emit startup` send `build_id` and `settings` before
the schema and configuration. Successful changes to persistent settings and
`reset defaults` also emit the settings after the acknowledgement. The
RAM-only `set verbosity` command sends just its acknowledgement. Its value
is available through `get verbosity` and is excluded from the snapshot.
This synthetic example uses EEPROM sequence 42.

```text
STS,PROGRESS_UPDATE,settings,1,42,1,0,0,0,600,500,0,0,0,3,8,50,150,175,600,30,300,900,5,60000,2200,2200,2000,60000,120000
```

Version 1 carries the current journal sequence followed by these 25 decimal
runtime values in a fixed order. Coordinates are signed centimetres.

```text
opticalBlockedHigh,receiverProfile,receiverTimingMode,externalPpsQualified,surveyMinSeconds,positionAccuracyCm,fixedXcm,fixedYcm,fixedZcm,ppsFastShift,ppsSlowShift,ppsBlendLoPpm,ppsBlendHiPpm,ppsLockRppm,ppsLockMadTicks,ppsLockCount,ppsUnlockRppm,ppsUnlockMadTicks,ppsUnlockCount,ppsHoldoverMs,ppsStaleMs,ppsIsrStaleMs,ppsCfgReemitDelayMs,ppsAcquireMinMs,ppsMetrologyGraceMs
```

On current firmware, `receiverProfile` reports the compiled GNSS target's
numeric ID, or `0` for PPS only. `receiverTimingMode` reports the effective
mode after any fallback to navigation for unsupported saved values.
The final value is retained for compatibility and has no control effect.
The journal sequence can wrap, can advance during redundancy repair, and is
zero when running from unsaved defaults. Use the values and the boot context
together. Both recorders preserve the status stream and the last received
snapshot with its receipt time in the manifest. A missing snapshot leaves
the active settings unknown. Request `emit meta` to refresh them. The
`CSW` and `CPS` schemas and the meaning of their raw fields are unchanged.

## Stack watermark telemetry

Default builds paint unused SRAM before setup with a 32-byte guard below the
current stack. At Full verbosity they emit this best-effort status family
every 10 seconds:

```text
STS,PROGRESS_UPDATE,stack_canary,v=1,ms=10000,painted_bytes=2900,untouched_min_bytes=2400,heap_moved=0
```

Values above are synthetic. `untouched_min_bytes` is a non-increasing observed
watermark within the painted interval, not total free SRAM or a guaranteed
worst-case reserve. `heap_moved` latches if the heap boundary changes after
painting. The canary reports memory use; it does not prevent stack overflow.
A dropped report does not reset the retained minimum. No EEPROM is used.

## Buffer diagnostics

Default builds attempt one best-effort `BUF` status report every 10 seconds.
Version 1 uses the following layout.

```text
STS,PROGRESS_UPDATE,BUF,1,<ms>,<UART1 hex>,<UART3 hex>,<buffer hex>
```

`ms` is unsigned 32-bit decimal firmware uptime in milliseconds. The next
three fields are fixed-width hexadecimal blocks, encoded as two digits per byte
with no separators within each block. All 16-bit values are little-endian.
[Python decoder](../../tools/nano_buffer_diagnostics.py).

| Block      | Hex digits | Layout in byte order                                                                   |
| ---------- | ---------- | -------------------------------------------------------------------------------------- |
| UART1      | 20         | GNSS D0/D1. Four uint16 values `sw,hw,fe,pe`, then two uint8 values `rx_peak,tx_peak`. |
| UART3      | 20         | USB bridge. Same layout as UART1.                                                      |
| App buffer | 26         | Seven uint8 values, two uint16 values and two uint8 values. See the field order below. |

`sw` counts received bytes rejected by the software RX ring when full.
`hw`, `fe` and `pe` count observations of the hardware RX buffer overflow,
framing error and parity error flags, respectively. Multiple flags can be
recorded for one receive event. Hardware overflow observations count flagged
events. For the exact number of software RX drops before saturation, use
`sw`. The counters saturate at 65535, which means at least that many events.
The RX/TX peaks count occupied software ring slots in bytes. A full TX peak
can arise from normal backpressure.

The app block has the following field order.

- Seven uint8 values `ir,pps,period,trace,pps_event,ref_event,cmd`. The first
  six count records at peak occupancy in the IR, PPS, completed-period,
  latency-trace, PPS-event and reference-event queues. `cmd` counts stored
  command characters before the terminating NUL.
- Two uint16 values `format,ubx_rx`. `format` counts bytes of the string
  present at shared buffer release, including its NUL. The report samples
  this peak before formatting itself, so its own contribution can appear one
  report later. `ubx_rx` counts stored UBX payload bytes.
- Two uint8 values `ubx_tx,pmtk_rx`. `ubx_tx` counts bytes of the constructed
  UBX frame. The existing `pmtk_rx` field counts stored NMEA characters on
  every GNSS target, including checksum text and excluding the leading `$`
  and line endings. Both RX frame peaks
  include bytes stored for frames later rejected.

These are boot-lifetime counters and occupancy peaks, including startup.
Capture, source and receiver reconfiguration preserve them. Disabled
producers contribute zero. The `--no-buffer-diagnostics` build omits the
`BUF` report. [Buffer capacities](Memory_and_Telemetry_Budget.md#buffer-capacities-and-high-water-marks).

## Capture-latency diagnostics

Production and `spike-only` emit `STS,PROGRESS_UPDATE,LTS,...` every five
seconds and `STS,PROGRESS_UPDATE,LT,...` for retained events at or above the
configured spike threshold. The same mode applies to optical tick, optical
tock and PPS. `every-event` emits LT for every retained capture and keeps the
summaries. `latency-trace` remains an alias for `every-event`.
`capture-only` and `gnss-stats` omit LT and LTS.

LT payloads use `m` (foreground milliseconds), `s` (source-local edge/sequence
index), `t` (TCB number), `e` (`T`/`K` optical tick/tock or `P` PPS), `x`
(corrected shared timestamp), `l` (raw `latency16`), `c` (raw `cap16`) and `n`
(raw capture-counter `CNT`). Optical events have `t=1`; PPS has `t=2,e=P`.
Do not pair different sources by equal `s` or USB arrival order. LTS contains
separate `t1t`, `t1k` and `t2p` counts, last/min/max latency and spike counts,
plus shared trace-drop count `d`. Ring drops limit coverage even in every-event
mode. The legacy DUAL_PPS record families and pairing mechanism are retired.

## Historical diagnostic records

Earlier firmware emitted rich `build`, `flags`, tunable and PPS configuration
snapshots, and optional `PPS_BASE`, `TUNE_CFG`, `TUNE_WIN`, `TUNE_EVT` and
`METRO_MODE_EVT` development records. The parser retains these as STS payloads
in historical recordings.

## Version constants

| Constant                    | Value                                    |
| --------------------------- | ---------------------------------------- |
| `PROTOCOL_VERSION`          | `3`                                      |
| `STS_SCHEMA_VERSION`        | `5`                                      |
| `CANONICAL_SWING_SCHEMA_ID` | `canonical_swing_v2`                     |
| `EMITTED_PPS_SCHEMA_ID`     | `canonical_pps_v1` or `canonical_pps_v2` |

Increment the protocol version for breaking record or metadata changes, the
status version for incompatible status payload changes, and a record's schema
ID whenever its field order or meaning changes incompatibly.

## CFG records and keys

All builds emit these compact keys in `CFG` and its mirrored `STS cfg` record.

| Key   | Meaning                                                  |
| ----- | -------------------------------------------------------- |
| `pv`  | Protocol version (`3`)                                   |
| `nhz` | Nominal timer frequency in ticks per second              |
| `cst` | Period tag (`CSW`)                                       |
| `css` | Period schema ID (`canonical_swing_v2`)                  |
| `cpt` | PPS tag (`CPS`)                                          |
| `cps` | PPS schema ID (`canonical_pps_v1` or `canonical_pps_v2`) |
| `fw`  | Firmware version string                                  |

This example shows the production configuration record at 16 MHz.
`<version>` is the build's `FW_VERSION`.

```text
CFG,pv=3,nhz=16000000,cst=CSW,css=canonical_swing_v2,cpt=CPS,cps=canonical_pps_v2,fw=<version>
```

`STS,PROGRESS_UPDATE,cfg,...` mirrors the same key/value payload.
`STS,PROGRESS_UPDATE,schema,sts=5,eeprom=<version>,css=canonical_swing_v2,cps=canonical_pps_v2`
reports the status, EEPROM and capture schema versions. The every-event build
advertises `cps=canonical_pps_v1` in each record.

Hosts must validate `CFG` and both `SCH` declarations before accepting data.
Replay of identical metadata is idempotent. A changed contract requires a new
capture session or explicit parser recovery. Unknown extra CFG keys may be
preserved as metadata. See [Host_Parser_State_Machine.md](Host_Parser_State_Machine.md).

## Wire records versus recording files

`SCH` declares the Nano's `CSW`/`CPS` fields only. It does not require every
receiver's CSV file to have identical columns. The laptop and Pi use the separately versioned
`pendulum-measurement-csv.v1` headers. Both add host receipt timestamps and
environmental columns, and give shared-counter timestamps `*_tick` names.
PCPS carries the PPS drop count and PCSW carries the dropped optical-edge and period-record
counts. PCPS also provides two optional PPS UTC association columns and retains
the three latency cross-check columns. The cross-check columns are blank for
`canonical_pps_v2`. The receiver retains the original wire bytes for diagnostics.
File schemas and missing-value semantics are in the
[laptop tool guide](../../tools/README.md) and [Pi recording format](../Raspberry.Pi/DATA_FORMAT.md).


<a name="experimental-versioned-rmc-recovery-status"></a>

### Versioned RMC recovery status

`REF_EVT` and `ref` use `v=2` on GNSS targets. In this version, reference mask
`8000` marks a reporting hold. `PPS_EVT` and `PPS_DIAG` remain `v=1`; `rv=2`
selects version 2 meanings for their embedded reference mask. State `3` remains
holdover and is excluded from strict qualified calibration.

The additive `REF_EVT` field `frac_us` records the RMC fraction that started
a reporting hold, in microseconds (1–999999). Zero means no fractional trigger
on this transition. Treat an absent field as unknown. Periodic `ref` records
do not include it.

Normal and Full verbosity emit periodic `ref` and `PPS_DIAG` records where
supported. Every level retains the `REF_EVT` and `PPS_EVT` transitions and
answers `reference status`.
[Runtime verbosity levels](Config_Defines_Guide.md#runtime-diagnostic-verbosity)

See [timing diagnostic versions](Timing_Diagnostics.md#rmc-recovery-diagnostics-reference-version-2)
for legacy masks and [RMC recovery](RMC_PPS_Recovery.md) for admission, deadlines
and next-edge recovery.

## RMC fraction statistics

The `gnss-stats` profile counts all successfully parsed RMC timestamps before
PPS association, tolerance and RMC status checks. Repeats count individually.
The total includes timestamps with zero fraction, including explicit `.0000`
and timestamps without a decimal point. Each successfully parsed nonzero
fraction enters a bounded diagnostic queue. The decimal wire fields follow
this layout.

```text
STS,PROGRESS_UPDATE,RMC_FRAC,1,<fraction_us>,<lost>,<utc>,<ordinal>,<status>
```

- `fraction_us` is the nonzero fraction in integer microseconds within the
  reported second, from 1 through 999999.
- `lost` is the cumulative count of diagnostic records dropped because the
  queue was full.
- `utc` is whole seconds since `2000-01-01T00:00:00Z` on the same calendar
  timescale as PPS UTC.
- `ordinal` is the one-based index across all successfully parsed RMC
  timestamps, including timestamps with zero fraction.
- `status` is the RMC status byte as a decimal ASCII code, such as `65`
  for `A` or `86` for `V`. A missing or multi-character status field is
  represented by `0`.

`RMC_FRAC` records remain available at every verbosity level. Periodic `ref`
status at Normal or Full adds `rmc_seen`, `frac_seen` and `frac_lost` for the
cumulative totals of parsed timestamps, parsed nonzero fractions and diagnostic
queue drops. These statistics cover RMC input independently of the
`REF_EVT` field `frac_us`, which records the trigger for a reporting hold.
For each boot, take the difference between `rmc_seen` and `frac_seen` at
the same snapshot to count whole seconds. Match fraction rows through that
ordinal and report any missing rows separately. Receiver reconfiguration
preserves the counters. A Nano reset starts a new series.
