# Receiver migration to protocol version 3

This migration note covers older receiver deployments. For active reference,
see the [wire schema](../Development/Protocol_Wire_Contract.md) and
[parser recovery](../Development/Host_Parser_State_Machine.md).

## Changes required in an older receiver

- Accept `pv=3`; the emitted status schema is `sts=5`.
- Parse `CSW` and `CPS` captures, each declared by a complete `SCH` line.
- Expect `canonical_swing_v2` with nine fields: sequence, five edge timestamps,
  and the three cumulative drop counters. The wire no longer carries the two
  adjustment diagnostics (`adj_diag`, `adj_comp_diag`).
- Read `canonical_pps_v1` in its original eight-field layout. Updated Pi and
  bench recorders also accept `canonical_pps_v2`, the five-field PPS record
  used by spike-only and capture-only. The retained Uno uses the v1 layout.
- Read CFG keys `pv`, `nhz`, `cst`, `css`, `cpt`, `cps`, and `fw`. The current
  configuration emits the PPS schema and firmware version. Do not require the
  obsolete CFG keys `st`, `ss`, `asv`, `hm`, and `em`.
- Remove dependencies on mode selection, adjusted samples, segmented header
  assembly and adjustment-semantics metadata.
- Wait for supported CFG and both complete SCH declarations before accepting
  captures. Identical metadata replay alone must not restart a recording.
- Calculate durations and PPS calibration from raw shared-counter timestamps.
  Preserve wrap, sequence and cumulative-drop semantics.

For the retained Uno, keep
[`Nano.Every/src/PendulumProtocol.h`](../../Nano.Every/src/PendulumProtocol.h) and
[`Uno.R4.Deprecated/src/PendulumProtocol.h`](../../Uno.R4.Deprecated/src/PendulumProtocol.h)
byte-for-byte identical. Receiver parsing lives separately in
`Uno.R4.Deprecated/src/PendulumProtocolReceiver.h` and `NanoComm.cpp`.
The Pi and laptop parsers express the same wire contract in Python; they do not
consume the C++ header at runtime.

## Receiver file formats

The laptop and Pi use a separate measurement schema with receipt coordinates
and environmental columns. See the [laptop guide](../../tools/README.md),
[Pi headers](../Raspberry.Pi/DATA_FORMAT.md#measurement-csvs) and the retained
[Uno format](../Z.Uno.R4.Deprecated/protocol-and-csv.md#csv-storage).

There is no compatibility negotiation with older protocol versions. Deploy
matching emitter and receiver versions and start a new recording. The laptop
ends its run on an unsupported/changed contract; the Pi pauses and requests fresh
metadata, opening a new session where required. See the host parser guide for
other differences, including unknown tags and Nano reset detection.
