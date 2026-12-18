# Dual-PPS acquisition analysis

`pendulum_analysis.dual_pps` is the maintained offline package for feeding the
same GNSS PPS into the normal PPS input and the sensor/IR input. It compares
capture paths and the shared clock without interpreting PCSW rows as pendulum
swings. Standard firmware and recording software remain unchanged.

The package is tracked source. Captures, wiring observations, generated reports
and experiment-specific evidence belong in private `workbench/` directories.
Tests contain synthetic measurements only. The package never opens a serial
port, contacts a host, flashes firmware or changes a receiver or clock setting.

## Run a report

Run from the repository with its analysis environment:

```sh
.venv/bin/python -m pendulum_analysis.dual_pps path/to/recording \
  --out workbench/dual-pps/run-001 \
  --compare-windows
```

The installed entry point also supports `pendulum-analyze dual-pps` with the
same arguments. Run `--help` for the complete option list.

The input directory must contain `PCPS.CSV` and `PCSW.CSV`. A previous analysis
directory containing `snapshot/` is also accepted. `STS.CSV`, `CFG.CSV`,
`HDR.CSV`, `manifest.json` and `wire_raw.log` provide additional evidence when
present. Missing diagnostics remain unavailable rather than becoming healthy
zero counts. The recorded nominal counter frequency is used when available;
use `--nominal-hz` to declare an override. Without recorded metadata the default
is 16 MHz.

The output must be a new, separate directory. The runner copies individually
sized byte prefixes into `snapshot/`, preserving source bytes and hashes. A
final partial CSV row is retained as evidence and excluded from calculation.
Files copied while recording continues have separate endpoints; they are not
an atomic cross-file snapshot. The acquisition continues untouched.

The output contains:

- `report.html`: a self-contained four-tab report with embedded figures.
- `summary.json` and `provenance.json`: settings, coverage, exclusions, results
  and implementation fingerprints.
- `csv/`: exact paired captures, pulse widths, clock gates, Allan contributions,
  service diagnostics and production residuals where available.
- `snapshot/`: original input prefixes and their inventory.
- `manifest.json`: hashes of the generated package files.

UTC-label and host receipt timing checks run automatically in **Health & evidence**.
Their results are under `utc_receipts` in `summary.json`, with exact populations
in `csv/utc_*.csv`. When a baseline is supplied, its UTC metrics are replayed
alongside the full and newly added populations.

`--operator-notes FILE` explicitly retains wiring/context notes in
the private output. Describe which branch bypasses or passes through external
conditioning, and record any wiring change times. Software cannot establish
the actual cable routing, carrier revision, thresholds or buffer propagation.

## Polarity and capture validity

The default `--rising-indices 1,3` assumes `opticalBlockedHigh=1`: physical
rising edges are PCSW indices 1/3, and falling edges are 0/2/4. For the opposite
polarity use `--rising-indices 0,2,4`. Confirm the recorded configuration and
physical wiring; do not infer polarity from the desired result.

Canonical timestamps already include the firmware's capture projection and
four-tick IR filter compensation. The analyzer does not subtract that
compensation again, or subtract ISR service latency. Negative corrected
IR-minus-PPS separation describes the whole differential capture path; it is
not negative physical buffer propagation or an isolated measurement of U3.

Shared PCSW endpoints are deduplicated. Matching uses the wrap-aware shared
counter and pulse cadence, never CSV row equality or host receipt UTC.
Ambiguous resets, chronology or whole-wrap alignment are rejected with an
actionable error: provide separate reset-bounded recordings. Missing captures,
drop changes, unlocked references and invalid fields break usable frequency
and calibration support. Gates and Allan windows do not bridge those breaks.

The default startup exclusion is 90 PPS reference seconds after the first
retained pulse. It is not measured with the nominal-frequency counter or host
receipt clock. UTC labels, when present, are additional cadence evidence;
host clock corrections do not change captured durations.

## Compare an earlier report

```sh
.venv/bin/python -m pendulum_analysis.dual_pps path/to/later-recording \
  --baseline workbench/dual-pps/run-001 \
  --out workbench/dual-pps/run-002 \
  --compare-windows 31,61,101,129,181,301
```

The baseline must retain its original recording or `snapshot/` files. Earlier
PCPS/PCSW and available configuration/schema files must be unchanged byte
prefixes of the current capture. Matching sequence numbers alone cannot
establish that two recordings share a device or counter epoch.

Baseline metrics are replayed with the same current settings, with the earlier
report left intact. The report shows baseline, full capture and newly added
data. A novel interval ends after the baseline's last PPS; that pulse may be
used solely as the interval's left endpoint. New paired rises use the stricter
post-cutoff rising-edge population. The report records their different counts.

## Interpret the numbers

Mean clock error is accuracy relative to the observed GNSS PPS, in Hz,
cycles per GNSS second and ppm. At 16 MHz, 1 ppm is 16 Hz. Standard deviation
describes spread about a mean; RMS about zero also includes bias. Removing a
constant frequency error can greatly reduce RMS without changing short-term
scatter.

GNSS gate averages use complete disjoint groups of qualified intervals.
Different horizons can omit different tails. Overlapping Allan deviation is a
separate stability measure, retaining drift. Overlapping samples are correlated;
the 20-disjoint-two-tau-window support flag is a coverage heuristic, not a
confidence interval. Counts converted to equivalent cycles retain their stated
gate duration and meaning.

ISR service latency measures firmware service after a hardware capture. Direct
PPS has per-capture latency; IR `LT` traces are threshold-selected and `LTS`
records summarize intervals. An absent fast IR trace is not a measured zero
latency. Firmware `BUF` high-water marks are separate from the physical sensor
buffer, and are lifetime peaks rather than current queue occupancy.

## Production correction and averaging-window study

Residual metrology imports the maintained `pendulum_analysis.pps.timescale`
implementation. It uses its default 61-second centred quadratic phase fit and
piecewise-linear inverse-frequency integration, with no per-second pinning.
The actual module fingerprint and settings are recorded. No experiment-specific
copy of production code is shipped in this package.

Nominal and corrected residuals use identical qualified direct/IR support.
Long gate residuals sum consecutive calibrated intervals, preserving complete
counter wraps. Pulse widths use the same integrated time map; their variation
is measured pulse-width variability, not a certified error against an
independently known falling-edge time.

These residuals are non-causal, in-sample comparisons: direct PPS also supplies
the fit, and the sensor path shares the GNSS source and oscillator. They do not
independently establish absolute UTC accuracy, intrinsic TCXO noise or
unobserved sub-second errors. Boundary-truncated production fits and full-window
interior sensitivity have separate populations.

`--compare-windows` evaluates candidate odd fit windows on identical support
for the largest candidate. Its additional phase check withholds the centre
three observations from each quadratic prediction. That validation is separate
from the production method's gap handling. Different criteria may favour
different windows; Allan tau is not the quadratic-fit window. Confirm any
candidate on later data before changing production settings. This analysis
command never changes the production default.

Rate-dip and recurrence checks are descriptive. Five-minute plot sampling does
not demonstrate a five-minute physical recurrence. Both paths share the GNSS
reference, so common excursions do not identify a TCXO or environmental cause.

Every qualified finite one-second frequency point and its count/percentage
distribution now appear alongside the GNSS gate averages by default. There
is no point downsampling, added display jitter or fit in the raw panels.
For a one-second gate, count error in cycles equals frequency error in Hz.
Counter quantisation produces integer bands; changing band occupancy contains
the finer averaged rate information. The historical `--raw-scatter` flag is
accepted for command compatibility and does not add a duplicate plot.

## Reading quantisation in the plots

Raw HIGH and LOW width counts are shown before normalised widths, with an
integer reference count and a count distribution for each level. Local
PPS-normalised values are a separate calculation: width counts divided by
the local PPS count, multiplied by one second. Their fractional equivalent
cycles are derived values, not additional hardware capture resolution.
The report lists observed numerator/denominator combinations and their
populations so common and rare bands can be traced to actual counts.

A one-count numerator change corresponds to approximately one timer cycle;
a one-count denominator change affects a width in proportion to its duty
fraction. For a 10% HIGH and 90% LOW signal, these denominator effects are
approximately 0.1 and 0.9 cycles. Correlated count combinations can therefore
produce different numbers of common HIGH and LOW bands. The report derives
the combinations from each recording rather than assuming three or four.

Path separation uses canonical capture ticks, with nanoseconds on a secondary
scale. Production-corrected residuals use equivalent nominal cycles alongside
nanoseconds; their cumulative curves retain each continuity segment. A table
shows the raw interval-count totals behind the corrected bands. One nominal
cycle is `1e9 / nominal_hz` nanoseconds, or 62.5 ns at 16 MHz. Corrected
fractions and averaged frequencies do not improve individual capture resolution.
Allan deviation and averaged frequency remain in Hz; sensor-minus-direct gate
differences explicitly use millihertz.

## Count mix versus longer-timescale stability

The report separates the one-second count distribution from the time ordering
of those counts. For integer one-second totals with fractional mean `p` above
the lower adjacent integer, the minimum possible sample variance is
`p * (1 - p) * N / (N - 1)`. The report compares its square root with observed
one-second SD and retains the full count histogram. It uses the raw integer
counts, so a noninteger declared nominal frequency does not shift the count
lattice incorrectly.

Matching this minimum is an arithmetic property of an adjacent-count mixture.
It does not establish that physical TCXO or GNSS variations are absent, or
that every change in averaged frequency is a quantisation artefact. Identical
histograms can have different time ordering and Allan deviation. Variance
above the integer minimum is not an estimate of intrinsic oscillator noise.

Complete-gate frequency SD and overlapping Allan deviation are reported
separately, with their actual support and window bounds. A baseline permits
comparison of full capture, earlier full capture, new intervals and the
preceding comparable interval population; shortened or interrupted support
is disclosed. Mean offsets, ordinary drift and localised excursions must not
be confused with a sustained loss of stability.

Local rate excursions are descriptive flags in the GNSS-referenced gate
series. The report gives their bounds and magnitude, and may show a separately
labelled sensitivity calculation omitting padded event windows. The original
whole-window metrics remain primary. No calculation joins across an omitted
window, gap or unqualified interval. Flags are not statistical significance
tests; limited context and sparse long gates limit the conclusions.

Both PPS paths share the same oscillator and GNSS reference. A common
excursion cannot by itself distinguish TCXO variation from GNSS timing
variation, and healthy receiver qualification does not certify nanosecond
PPS phase accuracy. These distinctions are retained in subsequent updates
under `stability` in `summary.json` and `csv/stability_*.csv`.

## PPS/GNSS disruptions and diagnostic masks

Every report checks the preserved hardware data for pulse and sequence gaps,
internal unmatched edges, label discontinuities, loss of lock or holdover and
drop-counter increases. These checks remain independent of the host-clock
selection used for receipt statistics. Routine incomplete snapshot endpoints
and initial acquisition are shown separately from later disruptions.

Versioned `REF_EVT`, `ref`, `PPS_EVT` and `PPS_DIAG` records add reference
eligibility and PPS failure reasons. The report decodes their masks alongside
the optional receiver-input `rx` mask described in
[Timing_Diagnostics.md](../Development/Timing_Diagnostics.md). This can expose rejected frames,
invalid RMC reports, duplicate/backward timestamps, accepted timestamp gaps,
incomplete frames or unframed bytes even while the reference remains eligible.
Reserved bits, malformed records, unsupported versions, transition-sequence
discontinuities and diagnostic queue losses remain visible.

An absent `rx` field means **unavailable evidence**, not a healthy zero. A
present `00` means no listed receiver-input condition was recorded in that
accumulation window. Repeated periodic masks are observations of accumulated
bits, not counts of faulty sentences or separate incidents; an event can clear
the accumulator only after successful queueing. An accepted RMC timestamp gap
does not by itself prove a missing physical PPS or transmitted sentence.

The report separates full-run and new evidence where a retained wire position
supports that selection, preserves startup findings and identifies observations
whose scope or time cannot be established. GNSS labels around a status record
bound its recorded position, not the precise occurrence time of latched evidence
or a queued transition. Diagnostic masks do not change capture admission,
frequency qualification, estimator correction or any firmware settings.

The decoded observations and findings are retained in `summary.json` under
`disruptions` and in `csv/disruption_*.csv`. Missing telemetry limits the health
statement; pulse continuity and GNSS diagnostic coverage are reported separately.

## GNSS UTC labels and host receipt timing

The UTC analysis checks label availability, source, whole-second values and
progression against the unsigned 32-bit PPS sequence. It distinguishes missing
capture rows from incorrect label progression, handles sequence wraps, and
breaks chronology at resets or invalid sequences. Blank, malformed and
timezone-free timestamps are counted separately. It uses the same committed
PCPS byte prefix as the capture analysis; incomplete final rows remain evidence.

`receipt_utc - pps_utc` is **apparent delivery lag**. It includes host-clock
error, firmware foreground delivery, USB/serial buffering and recorder read
scheduling. Mean, sample standard deviation, percentiles and extrema are
reported for the full recording, new rows, latest retained hour and separated
clock regimes. Receipt interval variation is shown on both wall and monotonic
clocks. A new interval belongs to the new population when its right endpoint
follows the baseline, retaining the baseline pulse as its left endpoint.
The latest-hour population uses labels strictly after the last label minus
3,600 seconds; it is time-based rather than an assumed number of rows.

The standalone `tools/nano_capture.py` recorder timestamps each returned byte
chunk before parsing. It uses a 0.2-second serial read timeout and retains the
original CPS receipt timestamp when a supplementary RMC UTC annotation arrives
later. Its apparent delivery lag therefore does not measure RMC arrival or
CSV write delay. Other recorders can have different read and timestamp rules;
declare known behavior rather than inferring it from the lag distribution.

Adjacent wall-receipt intervals are compared with monotonic-receipt intervals
to flag changes of at least 5 ms. Monotonic resets are reported separately.
These are discontinuity candidates; sampling granularity and scheduling can
also affect the comparison. Full-history statistics can mix a formerly wrong
host clock with corrected operation. Supply known clock changes and logger
evidence explicitly with an optional JSON context file:

```json
{
  "analysis_start_utc": "2033-01-01T12:00:00Z",
  "clock_boundaries": [
    {"utc": "2033-01-01T12:00:00Z", "label": "Operator-recorded clock service change"}
  ],
  "receipt_context": {
    "recorder": "tools/nano_capture.py",
    "serial_read_timeout_seconds": 0.2,
    "receipt_rule": "Original CPS byte-chunk receipt, before later UTC annotation"
  }
}
```

Pass it with `--utc-context FILE`, or `utc_context=FILE` in `run_analysis`.
The original JSON bytes and hash are retained with the report. A declared
boundary starts a regime at the first GNSS label at or after that timestamp;
it does not change timestamps or correct a host clock. Generic reports do not
assume a particular clock service, network synchronisation state or read timeout.

When `analysis_start_utc` is supplied, UTC and receipt-timing statistics and
plots use only PPS labels at or after that inclusive boundary. This is useful
when an earlier host clock was known to be wrong. The boundary is selected
using GNSS labels, not the unreliable host receipt clock. Receipt intervals
and label-cadence pairs require both endpoints inside the selected period.
The first selected pulse does not import an interval from the excluded period.
Missing or invalid GNSS labels cannot establish eligibility for a UTC cutoff.

All original capture bytes and the complete `csv/utc_rows.csv` remain retained;
`analysis_included` marks which rows contribute. The report records its
configured and effective start and excluded row count. Earlier values do not
contribute to its UTC statistics or plots. This selection affects only UTC
and host receipt timing; valid hardware-counter path, width and TCXO data
retain their established capture-validity rules.

A later run using a verified report baseline inherits that report's retained
UTC context when `--utc-context` is omitted. Supply a context file explicitly
to replace it; an empty JSON object restores the full UTC period. Without an
explicit or inherited cutoff the package analyzes the full retained period.

Exactly one-second labels with zero cadence residual establish calendar-label
consistency. They do not measure physical PPS jitter or independently prove
the absolute UTC second. Current receipt offsets can support rough alignment,
subject to host-clock uncertainty. Hardware capture timing, oscillator
stability, ISR service latency and host delivery jitter remain separate
measurements. This offline package never queries or changes a host clock,
receiver, service or live serial connection.
