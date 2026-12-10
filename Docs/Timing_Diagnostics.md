# Timing failure diagnostics

These additive `STS,PROGRESS_UPDATE` records explain the existing reference
eligibility and PPS processing decisions. They do not change admission criteria,
freshness thresholds, acquisition dwell, holdover duration, or the canonical
`CPS`/`CSW` schemas. Version 1 uses hexadecimal failure masks, decimal values for
other numeric fields, and unsigned 32-bit Nano monotonic milliseconds (`ms`).
Nano timestamps wrap; host receipt UTC is a separate observation, not the exact
UTC of a queued transition.

## Reference mask

`REF_EVT` reports evaluated reference transitions. `ref` provides the periodic
and requested reference status. Transitions are sent promptly; the compatible
`ref` summary remains on a five-second cadence instead of duplicating each event.
`fail`/`prev` in an event and `ref_fail` in a
status are four hexadecimal digits. A set bit is a blocking condition. Only
checks relevant to the selected source, receiver and timing mode apply.

| Mask   | Condition                       |
| ------ | ------------------------------- |
| `0001` | Reference selector unstable     |
| `0002` | Receiver UART unavailable       |
| `0004` | Receiver not ready              |
| `0008` | Navigation timestamp unseen     |
| `0010` | Navigation validity failed      |
| `0020` | Navigation progress unqualified |
| `0040` | Navigation update stale         |
| `0080` | Selected external unqualified   |
| `0100` | Time-pulse report unseen        |
| `0200` | Time-pulse validity failed      |
| `0400` | Time-pulse progress unqualified |
| `0800` | Time-pulse report stale         |
| `1000` | Survey report unseen            |
| `2000` | Survey qualification failed     |
| `4000` | Survey report stale             |
| `8000` | Reserved                        |

For the Adafruit receiver, navigation progress requires consecutive one-second
RMC epochs. For u-blox, NAV-PVT and TIM-TP must each have progressed independently;
their epochs are not compared to each other. Freshness remains `age > 2500 ms`.
Survey bits apply only in survey mode. Before a required report is seen, its
unseen bit replaces validity/progression/staleness claims about absent data.
Receiver-not-ready similarly suppresses downstream report checks. A selected
external source ignores receiver report qualification; the existing shared UART
availability and selector checks still apply.

Reference transition snapshots retain receiver configuration/error codes and malformed
frame count (`cfg`, `err`, `bad`), navigation report age (`nav_age`),
RMC status as an ASCII code (`rmc`, zero if unavailable), RMC parsing outcome
(`parse`), and timestamp step in seconds (`step`, with `step_known`). Age `-1`
means unseen/unavailable. A step may exceed the signed 32-bit range across the
supported receiver dates. `step_known=0` means unknown regardless of the numeric
placeholder. TP and survey staleness have distinct mask bits; their numerical
ages are omitted to keep the firmware compact. Periodic `ref` retains its existing
fields and adds only version, mask, sequence, loss, timestamp and `rmc_invalid`.
`rmc_invalid` counts checksum-valid RMC reports that cleared the
existing validity gate, including transient failures followed by recovery within
one receiver drain. It does not prove an evaluated eligibility transition.

| Parse | Meaning                                   |
| ----- | ----------------------------------------- |
| `0`   | No RMC observation / not applicable       |
| `1`   | Recognizable RMC frame/checksum malformed |
| `2`   | Malformed or missing RMC fields           |
| `3`   | RMC status is not `A`                     |
| `4`   | Invalid RMC date or time                  |
| `5`   | First timestamp accepted                  |
| `6`   | Accepted timestamp advanced one second    |
| `7`   | Accepted timestamp advanced with a gap    |
| `8`   | Duplicate timestamp                       |
| `9`   | Backward timestamp                        |

Parsing outcomes and `bad` are evidence, not additional admission rules. A bad
checksum, duplicate or backward report does not immediately invalidate an
otherwise fresh reference. A later report can replace the latest parsing
outcome. This is bounded diagnostic evidence, not a complete NMEA recording.

## PPS mask and snapshots

`PPS_EVT` captures changes in the PPS failure mask or discipliner state, including
freshness failures when no captures arrive. `PPS_DIAG` reports current state about
every five seconds when pending transitions have drained. Masks are two hex digits.

| Mask | Condition                                          |
| ---- | -------------------------------------------------- |
| `01` | PPS interrupt-edge freshness expired               |
| `02` | PPS processing freshness expired                   |
| `04` | Filtered interval gap invalidated validation       |
| `08` | Validator's recent hard-glitch limit reached       |
| `10` | Recovery reseed invalidated validation             |
| `20` | Invalid validator awaiting sufficient good samples |
| `40` | Selected timing reference ineligible               |
| `80` | Reserved                                           |

The processing-timeout bit persists until another capture is consumed or an
explicit settings/source reset occurs. Gap and
reseed reasons persist until the validator becomes valid or is reset. They are
reasons for pending recovery, not evidence of repeated new failures. The streak
bit is not set merely because a valid validator has a low streak.

Events include previous/new masks (`prev`, `fail`), previous/new discipliner
states (`from`, `to`), evaluated reference mask (`ref`), interrupt/processing ages
(`isr_age`, `proc_age`), interval ticks (`dt`), sample classification (`cls`),
good-sample streak (`streak`) and recent hard-glitch count (`hg`). Freshness
snapshots preserve the validator evidence from before reset. `proc_age=-1`
means no processed capture has yet been observed; `dt=0,cls=255` means no interval
sample is associated with that observation. Class values otherwise remain
`0=OK`, `1=GAP`, `2=DUP`, `3=HARD_GLITCH`.

`isr_age` measures the existing interrupt freshness anchor: the last foreground
observation of a changed interrupt count, or its reinitialization at boot or an
explicit settings/source reset. It is not an independent physical-edge timestamp.
A settings-reset event can therefore have `isr_age=0` while `proc_age` still
describes the last consumed capture. Neither diagnostic changes the underlying
freshness policy.

Discipliner states are `0=FREE_RUN`, `1=ACQUIRE`, `2=DISCIPLINED`, `3=HOLDOVER`.
These describe the Nano state. The Pi may continue displaying its retained
calibration as holdover while the Nano reacquires.

## Delivery and Pi interpretation

Each event family has its own event sequence (`seq`) and fixed three-snapshot
foreground queue. A full queue preserves the oldest pending events, drops the
new event, advances its sequence and increments a saturating loss count (`lost`).
Failed formatting or UART delivery retains the snapshot; retries are bounded
and paced. Successful delivery means the complete frame was accepted by the
UART, not acknowledged by the Pi. Sequence continuity, explicit loss counts and
the raw recording must still be checked for delivery loss. Periodic records
carry the latest event sequence and cumulative queue loss count.

A newline fence can complete a valid frame after a partial write, even though
the sender reports failure and retries it. The Pi marks identical repeated
transition payloads as duplicates and excludes them from the live recent-history
list; both raw records and the decoded duplicate remain in the recordings.

The Pi retains the original bytes in `RAW.jsonl` and status lines in `STS.CSV`.
Decoded transitions and malformed/unsupported diagnostic records are also
written to `PI.CSV` with category `nano.timing`. `status.json` and `/api/status`
expose `timing_diagnostics.current` and a bounded 16-entry `recent_transitions`
history. Current snapshots also join the existing approximately 30-second
health recording. A delayed transition is historical evidence and does not
replace a newer periodic current snapshot.

Decoding retains numeric masks, hexadecimal masks, readable reasons, unknown
bits and unrecognized fields. Unsupported versions and legacy records remain
explicitly undecoded; absent telemetry is not equivalent to a healthy zero mask.
Receipt times, serial connection generation, recording session, local scope and
Nano boot sequence when available accompany decoded records. Acquisition
recovery clears the current in-memory diagnostic scope; persisted evidence is
retained. Diagnostic decoding never drives capture recovery or calibration.
