# ADR 0001: Memory and Telemetry Budget Strategy

## Status
Accepted

## Context

The ATmega4809 has 6,144 bytes of SRAM. Keep capture deterministic and bound
foreground queues and serial work under load.

## Decision

Use explicit compile-time budget controls and small, power-of-two rings as baseline:

- period row ring: `RING_SIZE_PERIOD_RECORDS = 8`
- IR edge ring: `RING_SIZE_IR_SENSOR = 32`
- PPS ring: `RING_SIZE_PPS = 8`
- each completed period holds six uint32 values (24 bytes; 192 bytes for eight slots)

Keep line formatting bounded:

- `CSV_LINE_MAX = 384`
- bounded status payload wrapping and static assertions for header/message fit

Use explicit controls for optional telemetry:

- `production` and `spike-only` include five-second LTS and LT for retained
  spikes. `every-event` and its `latency-trace` alias report LT for every
  retained event. `capture-only` and `gnss-stats` omit both.
- `gnss-stats` uses a bounded foreground queue for
  [RMC fraction records](Protocol_Wire_Contract.md#rmc-fraction-statistics).
- every profile defaults to stack watermark and buffer reporting. UTC association
  is available on GNSS targets.
- restart breadcrumbs, clock and EXTCLK handoff diagnostics, and periodic
  serial reports are individually selectable for investigation.
- offline analysis uses raw CPS/CSW records, with compact PPS/reference
  transitions for operational health context.

## Consequences

Positive:
- predictable SRAM footprint
- reduced risk of capture drops due to foreground starvation
- bounded serial formatting pressure

Tradeoffs:
- less out-of-box diagnostics in low-overhead profile
- deeper troubleshooting may require a build with explicit diagnostic flags
- schema/telemetry additions require memory budget re-check

## Operational guidance

When adding telemetry or sample fields:
1. re-check static SRAM impact (rings + format buffers + telemetry workspaces),
2. verify line-length limits and related static assertions,
3. run representative burst tests for queue pressure,
4. review the cost of enabling the report by default.

## Revisit triggers

- New always-on STS families
- Sample schema expansion
- Increased ISR-side buffering
- Additional runtime caches/workspaces

## Required production observability and flash trims

The production default includes 10-second stack watermark and buffer reports,
five-second latency summaries and LT for retained spikes. Production GNSS
targets include UTC/PPS association and their selected receiver driver and
request GSA at 1 Hz and GSV every five seconds. PPS-only omits receiver functions.
Compact registry metadata, immutable PMTK command frames, table-driven u-blox
settings and linker relaxation recover flash. The PPS validator precomputes
integer bounds and checks seed consistency against the same tick tolerance
as live intervals. Help and settings reuse the line buffer. The IR overflow
marker shares the existing edge type byte, and the long-running clock uses
the existing counter storage. The blend
weight uses a bounded intermediate that preserves the existing Q16 result
and integer rounding. PPS precision and history depths remain the same.

The canary is painted before setup with a 32-byte active-stack guard. Its
non-increasing untouched minimum is observed runtime evidence, not a static
allocation estimate or a guarantee against overflow. Heap movement is reported.
Hardware soak and absolute UTC validation remain separate from host and linked
capture checks; compiling does not update the installed firmware.

## Buffer capacities and high-water marks

The `BUF` diagnostics retain boot-lifetime peaks with the existing capacities.
The index-based rings reserve one slot to distinguish full from empty.

| Buffer                                   | Allocated  | Usable                  |
| ---------------------------------------- | ---------- | ----------------------- |
| USART1 and USART3 RX and TX rings, each  | 64 bytes   | 63 bytes                |
| IR capture ring                          | 32 records | 31 records              |
| PPS capture ring                         | 8 records  | 7 records               |
| Completed-period ring                    | 8 records  | 7 records               |
| Shared latency-trace ring                | 16 records | 15 records              |
| PPS-event and reference-event FIFO, each | 3 records  | 3 records               |
| RMC fraction FIFO (`gnss-stats` only)    | 3 records  | 3 records               |
| Command line                             | 64 bytes   | 63 characters           |
| Shared formatting buffer                 | 384 bytes  | 384 bytes including NUL |
| UBX RX payload buffer                    | 384 bytes  | 384 payload bytes       |
| UBX TX frame buffer                      | 64 bytes   | 64 frame bytes          |
| NMEA RX sentence buffer                  | 128 bytes  | 127 stored characters   |

See the [`BUF` wire layout](Protocol_Wire_Contract.md#buffer-diagnostics) for
the counter and peak fields. The separate RMC fraction FIFO reports loss
in [RMC statistics](Protocol_Wire_Contract.md#rmc-fraction-statistics).

### USB transmit occupancy and capture loss

`63/63` for USART3 `tx_peak` means all 63 usable slots in the Nano's software
transmit ring to the USB bridge were occupied at least once since boot. The
serial writer queues a record in chunks as space becomes available. A record
longer than the ring can fill it during normal transmission. The peak stays at
63 after the ring drains and gives neither the frequency nor the duration of
full-queue events. An incomplete write can occur if transmission makes no
progress before the writer's timeout. [Serial writer](../../Nano.Every/src/SerialParser.cpp)

To check for actual loss over a recorded interval:

1. Check `seq` independently in `PCPS.CSV` and `PCSW.CSV`, including across file
   rotations within a continuous session. Allow for counter wrap and identify
   restart boundaries. An unexplained forward gap means expected records are
   absent from that saved stream. Compare timing using the capture ticks when
   host receipt times are delayed or batched.
2. Compare `drop_pps` in `PCPS.CSV` and `drop_ir` and `drop_swing` in `PCSW.CSV`
   with their values before the interval. An increase records discarded PPS
   captures, IR edges or completed periods respectively. The `BUF` UART error
   counters cover receive-side events. To trace a gap, compare the captured wire
   data in `RAW.jsonl` with the accepted CSV rows and the `PI.CSV` receiver and
   storage diagnostics. [Pi recording format](../Raspberry.Pi/DATA_FORMAT.md#measurement-csvs)
3. If [`serial_diag`](Config_Defines_Guide.md#enable_periodic_serial_diag_sts-default-0)
   was enabled, check for increases in `required_drop` and `swing_transport_drop`.
   Check `tx_partial` alongside `tx_partial_completed`, which counts short
   writes that finished within the same write attempt.

In the 18–19 December 2026 Synchronome recording, USB transmit reached `63/63`
while PPS and swing sequences remained consecutive and capture drop totals
held steady.

## Measured flash and SRAM tradeoffs

These figures describe earlier firmware snapshots. Use the current
[Nano build reports](Development_and_Validation.md#nano-board-build) for fit.

At `7d596cf`, compiling with ATMEGA328 register emulation on and off produced
byte-identical images (48,966 bytes flash and 3,225 bytes static SRAM). The
supported build still selects native ATmega4809 registers.

One measured change saved 54 bytes of flash by advancing the bounded PPS and
u-blox indices with explicit wraparound and using month-start offsets for
Adafruit RMC date conversion. Flash use fell from 49,020 to 48,966 of 49,152
bytes, leaving 186 bytes. Static SRAM stayed at 3,225 of 6,144 bytes. The
changes preserve the PPS history lengths, u-blox poll order, RMC calendar
validation, command help and buffer capacities.

The compact [RMC input evidence mask](Timing_Diagnostics.md#receiver-input-evidence)
adds one pending byte and one byte in each of the three queued reference events.
Keeping the Adafruit driver's scalar state before its 128-byte receive array lets
AVR use shorter loads and stores. The seven receiver evidence bits use the
existing event and periodic status paths; they add no per-sentence output.

The [PPS rejection mask](Timing_Diagnostics.md#pps-rejection-evidence) adds one
byte in the working PPS snapshot and each of its three queued events, four
additional static SRAM bytes. It uses the existing PPS event and periodic
status paths without adding events for individual rejections. With both evidence
masks and GGA disabled in the receiver output schedule, that build used 49,049
of 49,152 flash bytes (103 bytes free) and 3,233 bytes of static SRAM.

Flash usage is fixed at link time and stays constant while the image runs.
Static SRAM accounts for globals and fixed buffers. The stack and heap share
what remains (2,911 bytes in the 3,233-byte build above).
The stack canary measures observed use during a run. Queue high-water marks
measure peak occupancy within memory already allocated.

The following experiments were measured against the 49,020-byte flash and
3,225-byte static SRAM baseline. That build kept its help, buffer sizes and
schema accessors.

| Trial                                | Flash change | Static SRAM change | Review                                                                |
| ------------------------------------ | ------------ | ------------------ | --------------------------------------------------------------------- |
| Remove range-hint metadata from help | −128 bytes   | 0 bytes            | Would omit range hints from help. Commands and validation still work. |
| Command buffer from 64 to 48 bytes   | 0 bytes      | −16 bytes          | Would reduce maximum stored command length from 63 to 47 characters.  |
| Latency ring from 16 to 8 slots      | 0 bytes      | −128 bytes         | Would reduce pending trace capacity from 15 to 7 records.             |
| Share the schema ID accessor         | +18 bytes    | 0 bytes            | Rejected because the image grew.                                      |

Retain the current buffer sizes when the goal is flash headroom. A smaller
latency ring would leave less room for bursts, and the review did not exercise
bursts from alternative GNSS receivers. Combining the cursor and calendar
changes with help range-hint removal produced an experimental 48,838-byte
image with 314 bytes of free flash and 3,225 bytes of static SRAM. The
production figures above include the original help.
