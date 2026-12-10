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

Individual one-second scatter is optional via `--raw-scatter`. It adds every
raw interval without additional averaging, curve fitting or display jitter.
Counter quantisation can produce integer-Hz bands; their changing occupancy
contains the finer averaged rate information.
