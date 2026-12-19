# RMC progression and bounded PPS recovery

GNSS targets match active, advancing RMC timestamps to physical PPS. With an
already locked reference, one isolated RMC reporting fault can hold the trusted
rate while the firmware checks whether it can resume discipline. A PPS-only
target uses pulse validation without RMC or UTC labels.

## Timestamp classification

The parser compares the complete UTC date and time. It keeps six fractional
digits and accepts additional trailing zeros. More nonzero precision is rejected.
Only whole-second active observations advance the trusted PPS association.

- A repeat on the same verified pulse is harmless. It adds no proof or freshness.
- A repeat on the next pulse is one possible missed-report indication.
- A fractional report on the next pulse can consume the same exception if it is
  within `RMC_RECOVERY_TOLERANCE_MS` of the expected second (default ±1 ms).
- Keep untrusted times separate from the last trusted anchor. Normal recovery
  can establish a different mapping after three consecutive matched observations.

## Recovery gates

Start with a locked GNSS reference and 30 clean matched reports. The receiver
must stay ready. u-blox also needs fresh qualifying native navigation,
timepulse and, in survey mode, survey reports. Require consecutive accepted PPS
captures that were published, fresh ISR and processing evidence, and unchanged
drop and UART integrity counters. Unknown or saturated UART evidence disallows
fast recovery. Stock-core builds without buffer diagnostics lack that evidence.

The first catch-up report must advance two seconds over exactly two accepted
PPS sequence steps from the original anchor. Require five successive exact
whole-second matches, each on its own pulse. Duplicate copies do not count.
Frame duration, UART backlog and start phase must also pass. The default
40–850 ms frame-start window is provisional for the measured Adafruit setup.

Evaluate each frame before a later frame can overwrite its evidence. While an
edge is still being published or validated, the firmware can hold one immutable
frame keyed to that PPS. A second frame cancels the pending evidence. A
receive-only drain during serial or EEPROM operations can record a veto.

## Deadlines and repeated anomalies

- Begin the exception within 3,500 ms of the original trusted report.
- Complete five matching frames within 7,000 ms of that report. A missing
  expected match expires when its slot passes.
- Resume on the next admissible edge, within 1,250 ms of the fifth frame and
  1,200 ms of the preceding pulse. Deadlines use frame completion when
  evaluation is deferred.
- Require 30 clean matched reports before another exception. An integrity
  fault marks the affected slot unclean.

An expired or unproven exception uses ordinary holdover and acquisition.
Receiver reset, source changes, bad PPS health, missing evidence and integrity
faults can end it. Holdover expiry stays anchored to the original loss.

## UTC and consumers

The public PPS state during this hold is HOLDOVER (`3`). The Nano freezes the
trusted frequency history and preserves original captures and pre-edge status.
Ordinary `PPS_UTC` publication requires a separate streak of three associations.
Successful next-edge recovery can emit `PPS_UTC_EST` for the single affected pulse,
with distinct inferred provenance. Strict UTC fits use directly matched anchors.
See the [wire contract](Protocol_Wire_Contract.md#pps-utc-association) and
[timing diagnostic versions](Timing_Diagnostics.md#rmc-recovery-diagnostics-reference-version-2).

## Verification

Use the [firmware validation commands](Development_and_Validation.md#existing-test-entry-points)
to cover repeat versus stale repeat, fractional precision, bad reports,
deferred frames, failed publication, drop/UART faults, expiry and counter wraps.
Verify ordinary startup dwell and independent UTC requalification. Use the
[Nano build checks](Development_and_Validation.md#nano-board-build) for fit and
commission the actual receiver's RMC timing separately.
