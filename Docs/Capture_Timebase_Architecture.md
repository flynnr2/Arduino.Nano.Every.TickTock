# Capture & Timebase Architecture

This document explains the internal free-running timebase and how IR/PPS events are projected onto it.

Primary references:
- `Nano.Every/src/CaptureInit.cpp`
- `Nano.Every/src/PendulumCapture.cpp`
- `Nano.Every/src/PlatformTime.cpp`
- `Nano.Every/src/ClockSource.cpp`

---

## 1) Why a shared internal timeline exists

The firmware needs pendulum edges and PPS edges represented in one monotonic domain for robust interval reconstruction and correction.

Architecture:
- `TCB0`: free-running counter + overflow extension (shared timeline)
- `TCB1`: IR capture timer
- `TCB2`: PPS capture timer

ISR logic maps captured local timer events back to shared `TCB0` time.

---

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

---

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

---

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

---

The unused coherent-overflow observation counters (`coherentOvfFlagSeenCount`
and `coherentOvfAppliedCount`) are removed. The overflow flag handling,
overflow extension and counter state used to construct the actual timebase are
retained. The four-LDS paired reads, six-tick alignment and four-tick optical
filter compensation predate this branch; they are preserved and rechecked,
not new capture mathematics introduced by the cleanup.

## 5) Relationship to the runtime clock

`USE_ARDUINO_TIMEBASE` selects the source for `PlatformTime` deadlines and delays.

- `0` uses the firmware-owned, extended TCB0 counter. The default in this mode
  disables the Arduino core TCB3 timer and interrupt at boot.
- `1` uses the Nano Every Arduino core's TCB3-backed `millis()`, `micros()` and
  `delay()`. This mode requires `DISABLE_ARDUINO_TCB3_TIMEBASE=0`.

Optical and PPS capture timestamps use the TCB0 counter domain in both modes.

---

## 6) Clock source variants

Internal clock path:
- standard board internal/main clock behavior

External main clock path (`USE_EXTCLK_MAIN=1`):
- boot-time-only handoff to `EXTCLK` on D2/PA0
- external source must already be present before boot
- source frequency must match `F_CPU` and `MAIN_CLOCK_HZ`

Switching is not intended dynamically after startup.

---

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
