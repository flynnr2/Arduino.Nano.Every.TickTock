# Timing failure diagnostics

`STS,PROGRESS_UPDATE` records expose reference eligibility and PPS processing.
Current GNSS builds emit version 2 reference records. This guide also defines
version 1 for older captures. Masks are hexadecimal, other numbers are decimal,
and `ms` is wrapping unsigned 32-bit Nano monotonic time. Host receipt UTC
describes delivery and can lag a queued transition.

Use Normal (`set verbosity 1`) or Full (`set verbosity 2`) when collecting
periodic reference and PPS snapshots. Quiet still emits transitions and
answers an explicit `reference status` command.
[Runtime verbosity levels](Config_Defines_Guide.md#runtime-diagnostic-verbosity)

## Reference mask

`REF_EVT` reports evaluated reference transitions. `ref` provides the periodic
and requested reference status. Transitions are sent promptly and periodic
`ref` summaries run on a five-second cadence in Normal and Full.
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

In version 2, every GNSS target checks advancing RMC epochs against matched
PPS. u-blox also requires NAV-PVT and TIM-TP to progress independently.
Their epochs use different time grids and are checked separately. See the
[version 2 details](#rmc-recovery-diagnostics-reference-version-2) below. A
required report is stale at `age > 2500 ms`.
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
ages are omitted to keep the firmware compact. Periodic `ref` includes the
version, mask, sequence, loss, timestamp, `rmc_invalid` and `rx`.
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

The table gives the historical version 1 meanings. Version 2 uses these
observations in the bounded recovery policy described below. A later report
can replace the latest parsing outcome. The fields contain bounded diagnostic
evidence; use raw receiver data to reconstruct individual sentence timing.

### Receiver input evidence

`REF_EVT` and `ref` can include `rx`, a two-digit hexadecimal mask from the
NMEA parser. Version 1 recorded this on Adafruit. Version 2 records it on
all GNSS targets. Multiple bits can be set. Older records can omit
the field. An absent field means the record provides no `rx` evidence. A present
`00` means none of the listed conditions were recorded in the accumulation window.

| Mask | Evidence                                                         |
| ---- | ---------------------------------------------------------------- |
| `01` | Accepted RMC timestamp advanced by more than a second            |
| `02` | Rejected NMEA frame, such as a bad checksum or invalid framing   |
| `04` | Rejected RMC fields, status, or time, including an empty payload |
| `08` | Duplicate RMC timestamp                                          |
| `10` | Backward RMC timestamp                                           |
| `20` | Incomplete NMEA frame replaced by `$` or cleared after timeout   |
| `40` | Bytes outside a frame, excluding CR and LF                       |
| `80` | Reserved                                                         |

The mask accumulates since receiver initialization or the last successfully queued
`REF_EVT`. An event snapshots the mask and clears the pending bits only after it
gets a queue slot. If the queue is full, the transition sequence and loss count
advance as usual and the pending bits remain available. A writer retry uses the
original snapshot. Periodic and requested `ref` report the pending mask without
clearing it, so the same bits may appear in several records. Receiver initialization
clears the pending mask. The bits do not trigger additional reference events or
change PPS capture, UTC association or discipline.

The mask records conditions that occurred at least once. It does not count or time
individual sentences or identify which sentence caused a transition. Frame-level
bits can come from NMEA sentences other than RMC. An accepted timestamp gap can
show that no usable intermediate RMC timestamp was applied. It cannot establish
whether a physical PPS edge or a transmitted serial sentence was missing. Use `rx`
with `step`, `parse`, the UART diagnostics and the raw PPS records.

## PPS mask and snapshots

`PPS_EVT` captures changes in the PPS failure mask or discipliner state, including
freshness failures when no captures arrive. At Normal or Full, `PPS_DIAG` reports
current state about every five seconds when pending transitions have drained.
Masks are two hex digits.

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

### PPS rejection evidence

`PPS_EVT` and `PPS_DIAG` can include a separate two-digit hexadecimal `rej`
mask. These are observations, not additional blocking conditions in `fail`.

| Mask | Evidence                                      |
| ---- | --------------------------------------------- |
| `01` | PPS interval fell below the acceptance window |
| `02` | PPS interval exceeded the acceptance window   |

`03` means both were observed; `00` means neither was observed in the
accumulation window. An absent field in older firmware means unknown.
Before a period is learned, the nominal 0.7–1.3 second startup window applies.
After learning, an interval below the learned period minus 20,000 ticks is
early; above the learned period plus 20,000 ticks is late. At 16 MHz this is
±1.25 ms, with both endpoints accepted. These are intervals between candidate
edges, not NMEA arrival times or absolute UTC phase errors.
A first capture used only to prime the filter has no interval to classify,
so it sets neither bit. Missing edges have the existing freshness diagnostics.

An isolated early extra leaves the accepted anchor, validator history, lock
streak and frequency estimate unchanged. Late evidence includes isolated hard
glitches and gaps even if the state and failure mask stay the same. Three
consistent raw intervals outside the learned gate can trigger
[reference recovery](PPS_Discipliner_Guide.md#1-model-overview). For that
event the direction compares the final raw interval with the **previous**
reference. Raw `CPS` publication still precedes both checks.

The mask accumulates until a `PPS_EVT` gets a queue slot. The event snapshots
the bits and clears the pending mask; a full queue leaves them pending.
Queued snapshots stay unchanged during reporting retries. Periodic
`PPS_DIAG` reads the pending mask without clearing it, so repeated bits are
not counts or separate pulses. Full runtime initialization clears pending
bits. The flags do not create extra events; without another transition they
appear through the existing periodic reporting path. They provide bounded
evidence, not a timestamp or count for each rejected edge. Interpret them
with the raw `PCPS.CSV` intervals, sequences and drop counters. The separate
receiver `rx` mask does not describe PPS rejection.
An event's bits can predate its transition and do not establish which pulse
caused a state change.

## Delivery and Pi interpretation

Each event family has its own event sequence (`seq`) and fixed three-snapshot
foreground queue. A full queue preserves the oldest pending events, drops the
new event, advances its sequence and increments a saturating loss count (`lost`).
Failed formatting or UART delivery retains the snapshot; retries are bounded
and paced. Successful delivery means the complete frame was accepted by the
UART, not acknowledged by the Pi. Sequence continuity, explicit loss counts and
the raw recording must still be checked for delivery loss. Periodic records
carry the latest event sequence and cumulative queue loss count.

Current firmware invalidates a partial frame before retrying. Older
firmware could complete a valid frame with a newline and then retry it.
The Pi retains both records and excludes identical duplicate transitions
from the live recent-history list.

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


<a name="experimental-rmc-recovery-diagnostics-reference-version-2"></a>

## RMC recovery diagnostics (reference version 2)

See [RMC recovery](RMC_PPS_Recovery.md) for the policy. In v2 `REF_EVT` and
`ref`, `nav_age` measures time since the last trusted RMC association. `bad`
includes rejected NMEA frames and, on u-blox, rejected UBX frames.

For reference version 2, mask `8000` means an RMC reporting hold is active, including the wait for the next accepted edge after confirming proof. It blocks qualified reference admission while the previous trusted frequency estimate is held. The public capture state is HOLDOVER (`3`), not LOCKED (`2`). Version 1 reserved this bit; a decoder must not reinterpret an old unknown bit as evidence of this policy.

On the transition that sets bit `8000`, `REF_EVT` reports the triggering RMC
fraction in `frac_us` as integer microseconds within the reported second.
For example, `.9999` gives `frac_us=999900` and `.001` gives `frac_us=1000`.
The firmware saves the value when the hold starts, so later sentences and
serial retries cannot change it. A missing report or exact repeat gives zero,
as do all other transitions. Earlier v2 records omit this field. If the event
queue is full, the lost event's fraction does not carry over to another event.

The main `PPS_EVT`/`PPS_DIAG` format remains `v=1` and adds `rv=2` to identify version 2 meanings for its four-digit `ref` mask. Without `rv`, reference mask meanings remain version 1. Old receivers can preserve the additive field and raw records; the updated decoder recognises both versions and preserves unsupported future versions without guessing.

Reference parse outcomes are versioned:

| Code | Version 2 meaning                                                        |
| ---- | ------------------------------------------------------------------------ |
| 7    | Observed forward timestamp gap; not proof of a trusted PPS mapping       |
| 8    | Exact normalized full timestamp repeat                                   |
| 10   | Different fractional timestamp within the same integer UTC second        |
| 11   | Valid active timestamp with a nonzero fraction on another integer second |

Fractions are represented exactly to six decimal places. Additional trailing zeros are equivalent spellings; additional nonzero precision is unsupported and rejected, never rounded. For all configured 1 Hz GNSS targets, nonzero fractions do not advance trusted whole-second reference time or UTC association. The legacy `rx=08` evidence still records repeated integer-second fields, so it is not sufficient to distinguish parse outcomes 8 and 10. `rx=01` in version 2 records an observed forward step before association policy, and must not be read as proof the candidate was trusted.

The receiver's aggregate masks do not authorise fast recovery. That decision uses per-frame PPS identity/timing and independent accepted-edge, publication, freshness and integrity evidence. Missing labels are never backfilled, and held intervals remain unqualified for strict offline calibration.
