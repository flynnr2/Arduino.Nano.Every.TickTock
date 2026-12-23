# Capture & Timebase Architecture

See `CaptureInit.cpp` and `PendulumCapture.cpp` for capture, `PlatformTime.cpp`
for runtime deadlines, and `ClockSource.cpp` for boot-time clock selection.

## 1) Why a shared internal timeline exists

The ISR projects optical and PPS captures onto the same wrapping counter.

- `TCB0` is free-running with a software overflow extension.
- `TCB1` captures optical edges and `TCB2` captures PPS edges.

## 2) EVSYS and channel routing

`CaptureInit` configures EVSYS generators/users so hardware routes input edges into capture timers with minimal jitter:

- PB0 path -> TCB1 (IR)
- PD0 path -> TCB2 (PPS)

The routing uses ATmega4809 channel/port mapping behavior noted in source comments.

For a common-PPS bench comparison, feed the same conditioned signal to both
inputs and compare ordinary corrected CSW/CPS timestamps offline. No firmware
pairing state or aligned source counters are required. Optional LT records add
raw capture context; the [H3a procedure](Firmware_Updates.md#h3a-procedure-and-expected-deltas)
defines pairing and exclusions. Normal pendulum capture retains separate
IR/PPS wiring above. The legacy dual-PPS selector and outputs are retired.

## 3) TCB capture configuration details

TCB1 (IR):
- capture mode
- event capture enabled
- filter enabled (`TCB_FILTER_bm`)
- edge polarity controlled for alternating edge capture flow

TCB2 (PPS):
- capture mode
- event capture enabled
- no `TCB_FILTER_bm` in active configuration

Implication:
- TCB1 and TCB2 have intentionally different front-end filtering behavior.
- Shared-timeline projection removes the configured filter delay; raw local
  capture registers still include it.

## 4) Projection to shared timeline

In ISR paths:
- hardware capture latches local timer edge (`cap16`)
- ISR also samples current timer state (`now`/counter context)
- firmware reconstructs/backs out edge timing onto shared 32-bit `TCB0` timeline

That shared-domain projection enables:
- consistent period assembly
- consistent PPS interval handling
- coherent diagnostics across both paths

The ISR samples TCB0 and the capture counter with four consecutive `LDS`
instructions. A pending overflow selects a fresh **pair** of samples in the
next epoch. A fixed instruction-derived six-tick alignment places `now32` at
the capture-counter sampling instant before backdating. Re-reading only TCB0
would give the two paths different sampling separations. The
[development guide](Development_and_Validation.md#nano-board-build) describes
the compiled-code reconstruction regression check.

The projection also subtracts the input filter delay derived from the same
`CaptureEvctrl.h` settings used at initialization, reset, and edge rearming:

```text
latency16 = uint16_t(CNT - CCMP)
edge32 = now32 - latency16 - captureFilterDelayTicks(EVCTRL)
```

The ATmega4808/4809 [noise canceler specification, section 21.3.3.3](https://onlinedocs.microchip.com/oxy/GUID-4E9DA219-611B-4772-B5D3-9ED908198864-en-US-16/GUID-EFF28848-6659-4E55-8871-C908410EDDCC.html)
requires four equal consecutive samples and adds four system-clock cycles.
All three timers must use `CLKDIV1` (compile-time checked), making this four
TCB0 ticks when `TCB_FILTER_bm` is set and zero otherwise. Both IR polarities
share the filter setting. The correction is in the existing reconstruction
helper, which executes in ISR context; there is no later analysis correction.

Starting with the 2026-09-21 filter-projection change, queued edges, canonical
timestamps and diagnostic `edge32` (`x` in LT) use this
corrected projection. Default IR timestamps are four ticks earlier than in
previous firmware; PPS timestamps and IR-to-IR durations are unchanged.
`CCMP`/`cap16`, `CNT`, `now32`, and `latency16` remain raw. Consequently,
`now32 - edge32 = latency16 + filter_delay` modulo 2^32. The correction handles
timestamp wrap by unsigned subtraction and precedes PPS-span selection.
It removes only the specified filter delay, not sensor or other input-path
latency. Keep the firmware build identity with recordings to distinguish old
and new semantics; the serial column layouts are unchanged. Do not apply a
second filter correction downstream or in a calibration that already includes it.

Completed period rows are owned by the foreground loop; ISRs only publish to
the separate capture queues. The completed-row copy therefore runs with
interrupts enabled, after a short atomic queue-index snapshot. The capture queues and their ownership are implemented in the firmware;
[host and board checks](Development_and_Validation.md) cover the reconstruction
and build paths.

### PPS latency rails in the acquisition report

The **ISR Latency Near Wrap** chart on the **PPS ISR & oscillator** tab pools
eligible `PCPS` captures from the report's selected history. The x-axis is
the signed phase of the reconstructed PPS edge relative to the nearest TCB0
wrap. The y-axis is the recorded `latency16`, the elapsed TCB2 ticks from the
hardware edge latch to the ISR's counter sample. Colour gives the number of
captures at each phase and latency. [Report input](../../pendulum_analysis/diagnostic_presentation.py) ·
[Plot coordinates](../../pendulum_analysis/diagnostic_plots.py)

The long bands around 60 and 80 cycles in the December 2026 Synchronome
report come from recordings with different baseline latencies. Each of the
following baselines appears on both sides of wrap, away from the overflow
transition.

| Baseline (cycles) | Recordings                                                 |
| ----------------- | ---------------------------------------------------------- |
| 59                | Early November through the morning of 17 November          |
| 63                | Evening of 17 November to the 9 December update            |
| 79                | 9 December update (`f056d467bf9e`) through 20 December     |
| 60                | 16–17 December capture-only (`8d691837bb4d`, flags `0060`) |

On 9 December, two bench runs on the same Nano measured a PPS median of 63
cycles on `46724fb4f5eb` and 79 cycles on `344af02d9378` after UART and buffer
diagnostics were added. The compiled TCB2 ISR saved six more registers, set up
a stack frame and stored two capture-register bytes before the timed counter
read. The measured increase was 16 cycles, or 1 µs at 16 MHz. Build options
also matter. The every-event trace build of `8d691837bb4d` (flags `0078`) ran at
79 cycles. The 18 December hardware swap used the same `99bd3e404583` image on
both sides and retained the 79-cycle baseline. As later recordings accumulated,
the 79-cycle band became more visible in the pooled chart.

Close to wrap, a pending TCB0 overflow selects the second counter pair. This
added 19 cycles in the measured builds, for example 63 to 82 or 79 to 98. A
79-cycle point near wrap can also be the reread of a 60-cycle capture. To
compare baseline latency, group by recording and build flags and check each
side outside the transition. The firmware subtracts the measured `latency16`
when reconstructing the PPS edge. [TCB2 ISR and counter read](../../Nano.Every/src/PendulumCapture.cpp)

## 5) Relationship to the runtime clock

`USE_ARDUINO_TIMEBASE` selects the source for `PlatformTime` deadlines and delays.

- `0` uses the firmware-owned, extended TCB0 counter. The default in this mode
  disables the Arduino core TCB3 timer and interrupt at boot.
- `1` uses the Nano Every Arduino core's TCB3-backed `millis()`, `micros()` and
  `delay()`. This mode requires `DISABLE_ARDUINO_TCB3_TIMEBASE=0`.

Optical and PPS capture timestamps use the TCB0 counter domain in both modes.
The foreground reader combines the 16-bit timer with a split overflow count.
The low 16 bits of that count serve the existing 32-bit capture path. Their
rollover advances the high 32 bits. The atomic reader accounts for a pending
overflow, including carry, before composing a 64-bit tick value outside the
critical section. This keeps the runtime clock continuous through tick 2^48
(about 203.6 days at 16 MHz). Millisecond and microsecond APIs retain their
usual unsigned 32-bit wrap behaviour.

## 6) Clock source variants

Internal clock path:
- standard board internal/main clock behavior

External main clock path (`USE_EXTCLK_MAIN=1`):
- boot-time-only handoff to `EXTCLK` on D2/PA0
- external source must already be present before boot
- source frequency must match `F_CPU` and `MAIN_CLOCK_HZ`

Switching is not intended dynamically after startup.

## 7) Troubleshooting checklist

- Missing/unstable PPS:
  - verify physical PPS edge and polarity
  - verify EVSYS routing and TCB2 capture enable
  - inspect stale-PPS tunables and `gps_status`

- IR edge anomalies:
  - verify sensor polarity assumptions
  - verify TCB1 filter/edge expectations for your sensor path

- External clock boot failures:
  - confirm driven clock is present before reset
  - confirm frequency match to build contract
  - fallback by rebuilding with `USE_EXTCLK_MAIN=0` if required
