# Pendulum Data Record Guide

See the [wire contract](../Development/Protocol_Wire_Contract.md) for exact
serial fields, and the [measurement CSV headers](../Raspberry.Pi/DATA_FORMAT.md#measurement-csvs)
for the recorder's column names.

## Pendulum timing terms

One **swing** (one beat) is a one-way excursion. One **period** is the time
for a complete oscillation, comprising two swings. A nominal 2 s pendulum
therefore makes 30 oscillations and 60 beats per minute. Its tick and tock
intervals can differ even when their sum is exactly 2 s.

A Synchronome impulse cycle spans 15 periods, or 30 swings (about 30 s).
A 300-period mean uses 300 accepted period measurements (600 swings, about
10 min at this rate). A period record contains both directional intervals.

## Record interpretation

`CSW` carries five photogate edges for one period and cumulative drop counters.
`CPS` carries a PPS edge, PPS state, holdover age, drop count and, on supported
builds, capture diagnostics. Both use the shared TCB0 counter. `SCH` declares
field order. `CFG` identifies the protocol, counter frequency and firmware.

The firmware maps capture events onto the shared counter and compensates the
configured input-filter delay. These timestamps are free-running counter values.
The receiver or analysis calculates intervals and PPS-based clock calibration.

In acquisition order, edge0–edge1 and edge2–edge3 are open-beam intervals.
The rod blocks the gate during edge1–edge2 and edge3–edge4. With exit timing
the tick swing spans edge0–edge2, the tock swing spans edge2–edge4, and the
period spans edge0–edge4. Calculate elapsed time by subtracting timestamps
with unsigned counter wrap accounted for. The two swing durations add to the
period. In the Pi display fields `tick_open_us` and `tock_open_us`, each value
is the corresponding open-beam interval, one component of a swing.

The default offline analysis instead times each swing between successive
blocked-passage midpoints. One period spans two such swings. The midpoint
interval includes half of the preceding blocked duration, the intervening
open interval and half of the following blocked duration. Open and blocked
durations themselves always use the recorded edges.

The analysis suite reports nominal raw durations and PPS-calibrated durations
separately. Calibration requires valid PPS coverage and unambiguous chronology.
Unavailable calibration remains missing. Counter gaps, sequence resets and new
drop-counter increments affect data eligibility.

`STS` contains device health and command diagnostics. Firmware PPS estimation
supports GPS state and optional telemetry; it does not change the captured edge
timestamps. Preserve metadata and raw captures for later analysis.

## Analysis uses

- Beam-block/open interval and tick–tock swing asymmetry measurements.
- Pendulum rate, stability and jitter.
- Impulse-cycle and clock-family structure using an explicitly selected profile.
- PPS capture quality and oscillator frequency variation.
- Environmental association studies with valid, time-aligned measurements.

See [parser readiness and replay](../Development/Host_Parser_State_Machine.md)
and [analysis settings](Clock_Swing_Analysis.md). Label any additional outlier
exclusion. Treat environmental fits as associations.
