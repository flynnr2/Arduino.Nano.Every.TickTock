# Clock and pendulum analysis

Run `pendulum-analyze INPUT` to analyse raw PCPS and optional PCSW recordings.
If `INPUT` contains `selection-audit.json`, the command selects the
[pooled report](Pooled_Clock_Report.md) for a completed audited daily run. Use
`python -m pendulum_analysis.suite` to select the raw-recording workflow explicitly.

## Run

### Requirements

- Python 3.9 or newer with `venv` and `pip`, plus a complete repository checkout.
- The `pendulum-analysis` package. The install command brings in Matplotlib,
  NumPy, pandas and SciPy. [Python package and version list](../../pyproject.toml)
- A web browser and a PCPS recording. Add PCSW for pendulum analysis, or use
  the synthetic sample below to try both.

Run these commands from the repository root.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
pendulum-analyze examples/synthetic --out analysis_test/synthetic
```

In Windows PowerShell, use `python` to create the environment and
`.\.venv\Scripts\Activate.ps1` to activate it.

Open `analysis_test/synthetic/report.html` and check the recorded coverage.
`summary.json` should contain `"complete": true`. The short synthetic sample
checks the workflow. Use a longer recording to assess stability or environmental
effects. See [sample CSVs](../../examples/README.md).

The default output is `analysis_suite/` under the input directory, or beside
the input file. Open `report.html` and keep its companion files for interactive
detail, CSV and JSON exports, and the Markdown report's PNGs. Use `--out PATH`
to select another directory.

Use `--nominal-hz` to override the measurement manifest's counter frequency.
The fallback is 16 MHz. Other common options are `--nominal-period` (2 s by
default), `--timing-reference midpoint|exit` (default `midpoint`),
`--phase-origin` (default 0), `--stale-seconds` (default 3600), and
`--export-intervals` for full derived CSV exports. Run `--help` for all options.

### Optical timing reference

One PCSW row measures one period (two swings). For the Synchronome, the
15-period impulse cycle contains 30 swings. One swing is nominally 1 s.
The [record guide](Pendulum_Data_Record_Guide.md#pendulum-timing-terms)
defines the units used in this report. Some stable file and option names
use the historical word `swing` for the period analysis.

The default midpoint is the mean of the beam-block entry and exit timestamps.
Electrical edge polarity depends on the optical configuration. Time a swing
between successive midpoints and a period between corresponding midpoints two
passages apart. This estimates passage through the optical centre. Physical
bottom dead centre requires separate calibration of sensor position and geometry.

Use `--timing-reference exit` for the original beam-exit reference. The
selected reference feeds the main period, phase, variation and environmental
analyses. Open and blocked durations retain their original acquisition-edge
definitions. Both timing references remain available in the derived frame and
`csv/swing_timing_comparison.csv`; the report shows their counts, means and
standard deviations separately for each epoch and raw/PPS-calibrated timebase.
Their populations can differ, so a difference in spread alone does not establish
jitter reduction on matched observations. `summary.json` records the selected
reference and method. Source captures are never rewritten.

For the tick swing, the ending centre is `(edge1 + edge2) / 2`; its starting
centre comes from the preceding contiguous source record's final blocked
passage. The tock swing runs from that centre to `(edge3 + edge4) / 2`. Arithmetic uses
unwrapped capture coordinates; PPS-calibrated centres use the supported PPS
timescale. Equivalently, each midpoint swing duration equals its exit-based duration minus half the
change in blocked duration between its ending and starting passages. Missing,
excluded or discontinuous support leaves that midpoint interval unavailable;
it never bridges a gap. Impulse alignment retains the same reference while
reconstructing periods from eligible adjacent swings.

### Optional Synchronome impulse alignment

Add `--impulse-alignment` with the Synchronome profile to put the two adjacent
impulse-associated swings at swing positions 0 and 1, together forming period
position 0. The default remains the original sequence-based convention. This mode
uses the operator-established positive half-period signature as an impulse
proxy; it does not measure force, contact angles or physical left/right.

```sh
python -m pendulum_analysis.suite RUN --out RUN/impulse_aligned \
    --profile synchronome --impulse-alignment --export-intervals
```

Each capture epoch is assessed independently using eligible PPS-calibrated
exit-based swing durations to keep the same phase identity under both timing references.
The accepted anchor is frozen before midpoint projection. A template from the
first third of observed ten-minute windows proposes
an anchor. After removing each direction's median, the two largest positive
phase means must be adjacent. Their smaller excess must exceed six background
scales, and its separation from the largest other phase must exceed three.
The scale is the maximum of the background robust spread, the median sampling
standard error and 1 µs. Each phase needs at least ten eligible observations.
At least three windows, covering at least 80% of all observed windows, must
independently confirm the same clear pair. A confident conflicting pair in any
window triggers fallback. Ambiguous windows are retained in the audit and
reported as a warning; they do not change the frozen anchor. Stability checks
never shift individual windows to fit a changing signal.

If a clear, stable anchor is unavailable, the command prints a warning and
continues that epoch with its original `--phase-origin` phases and full periods.
The report prominently labels this fallback. `summary.json`,
`csv/swing_impulse_anchors.csv` and `csv/swing_impulse_stability.csv` record
status, reasons, candidates and window checks. Mixed aligned/fallback epochs
remain separate. Unaligned phase numbers are not mechanically comparable with
aligned phase numbers. Timing and optical-validity exclusions still apply.

An even swing-position anchor rotates the phase labels. An odd anchor reconstructs
each full period as **tock(n) + tick(n+1)**, with its start shifted to the beginning
of tock(n). Reconstruction requires adjacent source rows and extended sequences,
the same capture epoch, a matching shared edge and eligible source records; it
never bridges a gap or reset. The last unsupported pair is ineligible.
Tick/tock keep their original acquisition identities; their even/odd swing
positions reverse for an odd anchor. Directional passage times, phase statistics,
cycle grouping, motion views and phase colours use this common reconstruction.
Environmental context averages screened readings from both contributing records.

In the derived frame, `seq`, `source_row` and `edge*_tcb0` retain the first
source capture. `tick_source_row`, `tock_source_row` and the corresponding
`*_source_sequence` columns identify the contributing swings. `original_phase15`
and `original_elapsed_cycles` preserve the original coordinates; `phase15`,
`tick_phase30`, `tock_phase30` and `analysis_cycle` describe the analysis grouping.
With `--export-intervals`, `swing_source_intervals.csv.gz` preserves all original
derived source intervals alongside reconstructed `swing_intervals.csv.gz`.
Capture-quality events remain in original source coordinates. Source files are
never modified.

## Rotated Pi recordings

Pass a recording collection, session directory, extracted web export or
`catalogue.json` directly to the suite. It joins completed contiguous segments
with the same receiver session and measurement contract, including gzip CSVs.
Each segment must contain both PCPS and PCSW. A single recording can be PPS-only.
Active, interrupted and expired segments appear as exclusions. The report
preserves source hashes and row mappings. Assembly uses temporary disk space,
and each assembled group must fit in the analysis computer's memory.

File rotation retains the session identity. Startup, serial loss, rejected
metadata, sequence restarts or queue overflow can split it. The suite keeps
separate sessions and missing segments as separate computation groups.
`previous_session` identifies a predecessor only. Use separate mode to inspect
groups with incompatible contracts.

### Mechanical adjustments are annotations

Opening a case or changing a rating weight changes the operating conditions;
it does not itself interrupt capture. Keep a verified continuous recording in
one input for both PPS and period analysis. Its PPS fit, phase origin, half
pairing, complete mechanical cycles and rolling windows continue through an
adjustment. Actual resets, invalid captures, missing segments and unknown joins
retain their normal boundaries and exclusions.

Use `--operator-context FILE` for observations. Each event needs a time with an
explicit timezone, a description and a boolean `approximate` flag. `kind` and
`id` are optional descriptive text.
For example, this deliberately synthetic observation is also supplied in
[examples/operator-context.json](../../examples/operator-context.json):

```json
{
  "schema": "pendulum-operator-context.v1",
  "events": [
    {
      "receipt_utc": "2001-02-03T00:00:40Z",
      "approximate": true,
      "kind": "adjustment",
      "event": "Synthetic rating adjustment"
    }
  ]
}
```

With audited receipt mapping, calendar plots mark observations at their receipt
times. Otherwise they appear as report text. Receipt times do not establish the
Nano event's UTC.

```sh
pendulum-analyze examples/synthetic --out analysis_test/synthetic-context \
    --operator-context examples/operator-context.json
python -m pendulum_analysis.pps.historical_main examples/synthetic \
    --out analysis_test/pps --operator-context examples/operator-context.json
```

Combined reports inherit and deduplicate observations, and summaries retain
their hashes. To compare periods before and after a known change in rating
setting, use [explicit operating regimes](#explicit-operating-regimes-and-pooled-regressions).
The primary continuous analysis keeps valid cycles crossing the marker.

### Combining valid datasets across breaks

Both commands now default to `--collection-mode combined`, including single
inputs with multiple epochs. Each capture group produces calibrated observations
and local analysis products; shared panels consume those products directly.
Independent HTML reports are rendered only with `--detail-reports`.
`--collection-mode separate` retains the legacy detail view. The Python APIs keep
`collection_mode='separate'` as their compatibility default; pass `'combined'`
explicitly for the shared workflow.

Shared period panels cover phase, variation, stability, optical motion and
environment. Individual phase distributions use matched complete cycles. Pooled
phase distributions use eligible aligned spots. Requested PCA uses a common
basis over aligned complete cycles. Spectra use eligible local windows.

The combined PPS report opens [Acquisition System Diagnostics](#acquisition-system-diagnostics).
It pools latency, timing, stability and coverage from separate epochs. The wrap
comparison uses raw `edge_tcb0`, with `cap16` coverage reported separately.
`--detail-reports` includes individual PPS and period reports.

The default local-variation scale uses P1–P99 for signed deviations and zero
to P98 for range and standard deviation, with 10% padding. Combined bounds
include each epoch's limits. Small populations retain their full range. Crosses
flag off-scale observations without excluding them. Full-range plots, interval
statistics and exports retain their values.

Filled stability markers indicate at least ten disjoint three-block spans.
Open markers indicate smaller support. Pooled markers remain unconnected when
contributing epochs can differ.

Environmental tables separate fit RMSE and R² from chronological prediction
scores. Local R² weights matched hourly means equally. Pooled R² weights samples
and measures within-group variation after removing epoch/regime offsets.

Computed local products live under `data/run-NNNN/` without an HTML report;
`--detail-reports` instead retains `part-NNNN/` with its report. Keep the complete
output directory for provenance and local exports.

```sh
python -m pendulum_analysis.suite RECORDINGS --out analysis_test/combined \
    --collection-mode combined --profile synchronome --impulse-alignment
python -m pendulum_analysis.pps.historical_main RECORDINGS --out analysis_test/pps \
    --collection-mode combined
```

Combined collections automatically export derived intervals. Already analysed
datasets can instead be combined explicitly, including audited partial/interrupted
captures selected by an external retrieval process:

```sh
python -m pendulum_analysis.combined REPORT_A REPORT_B --out COMBINED_REPORT
```

Those computation products or detail reports must be complete and have full
interval exports (`--export-intervals` for legacy separate reports).
PPS and period reports are combined separately. Conflicting measurement settings,
overlapping session/sequence identities and duplicate anonymous inputs are errors.
The combiner reads completed results; it does not recalibrate concatenated clocks.
Calibration, half pairing, complete cycles, rolling windows and stability
differences remain inside each original epoch/run. It never manufactures an
interval, cycle or absolute mechanical phase across a reset or unknown gap.

Each epoch must independently pass impulse alignment to enter pooled mechanical
phase profiles. Original anchors are displayed, even when they differ. Fallback
epochs remain in descriptive timing statistics and their detail reports, but
their sequence phase labels are excluded from mechanical phase pooling. Overall
means and distributions use eligible observations, with no clipping; pooled
spread includes differences between epochs. Stability pools existing squared
differences by their Allan-pair/Hadamard-triple counts at comparable cadence
(within 0.1%); those overlapping counts are not independent degrees of freedom.
Environmental fits use cycle-weighted, within-epoch variation with separate
intercepts and chronological training/holdout populations within each epoch.
They describe association rather than establish a physical cause or correction.

A common calendar axis requires explicit per-record receipt provenance. Optional
`PCPS_provenance.csv` and `PCSW_provenance.csv` companions use CSV-record
`source_row` (header is row 1), matching `seq`, and `selection_epoch` or
`host_receipt_epoch` in UTC epoch seconds; `utc_basis` and `source_session` retain
inference and capture identity. Rotated collections retain these witnesses with
adjusted assembled row numbers. A missing/incomplete mapping gets a separate
elapsed-time panel; times are never invented from manifest dates or counter
subtraction across boots. Receipt labels, including explicitly inferred clock
repairs, are not independently verified event UTC. Gaps stay visible and receipt
separation is not a measurement of physical PPS outage duration. Keep the whole
combined report directory and any linked independent report directories together.

### Acquisition System Diagnostics

The standard combined PPS report opens at `RUN/pps_analysis/report.html` in a
daily run. Three primary tabs cover the timing evidence.

- **PPS ISR & oscillator** presents the historical pooled PPS capture latency,
  timer phase, oscillator frequency and stability. Environment, quality and
  other existing PPS results remain available with the stored analysis products.
- **IR ISR & oscillator** shows the recorded IR capture-service latency and
  optical timer phase against TCB0 wrap. Oscillator frequency and stability
  measurements remain in the PPS source tab.
- **IR ISR & PPS ISR** compares retained tick, tock and PPS events in a shared
  trace window, with separate counts and coverage for each channel. The signed
  scatter relates latency to the nearest opposite-path edge. The ±100 µs
  close-up appears when that window contains bracketed arrivals. A window
  without close arrivals leaves near-coincident contention untested. Matches
  require continuity and bracketing. The comparison includes plot populations, trace
  continuity and pair exports. Rings flag target latency at 90 cycles or
  higher away from TCB0 wrap and at 150 cycles or higher near wrap. The
  near-wrap threshold is provisional. The table and exports give each flag
  count with its matched population and retain the 160-cycle firmware spike
  count separately. The plot colours mark wrap proximity for either capture
  in the pair, while the analysis threshold uses the target capture.

The IR phase view measures elapsed time from the actual preceding PPS edge in
the verified bracket to each matched IR target. It uses tick and tock targets
classified as away from TCB0 wrap. The timeline uses PPS-derived capture UTC
when consecutive, explicitly labelled PPS captures bracket the IR edge and
the trace can be aligned to the canonical capture. Otherwise the timeline
uses recorded host receipt UTC when available. The vertical scale uses the 0.5th and 99.5th percentiles when at
least 200 dated sub-second captures are available. Smaller samples use the full
sub-second range. Edge triangles mark captures outside the scale, with purple
triangles for waits of at least one second. If every wait reaches one second,
the timeline uses the full observed range. The exact pair export retains the
measured elapsed times. Separate tick and tock flag rates use the 90-cycle
threshold and divide by matched targets in each 50 ms bin. Capture counts show that support,
including an explicit overflow bucket for elapsed times at or above 1,000 ms.
The **IR flag rates and capture counts by PPS phase CSV** carries the complete
bin results.

The same section includes three views across the selected trace window when
supported. **Unwrapped IR phase** shows cumulative lead against the configured
nominal period and the residual from a linear fit. It uses the aligned swing
capture and leaves gaps in PPS and swing support open. **IR arrival phase
density** counts bracketed captures by time and by phase within a PPS second.
**Closest arrivals** shows signed separation for IR captures within ±100 µs
of the nearest PPS, with outlines at the firmware's 160-cycle threshold.
The axis identifies the time basis for each plot. The offline acquisition PDF
includes the views available in the verified report.

Both source tabs place local capture-counter phase charts, coverage tables and
CSV links in the same collapsed section. Capture plot populations use the same
labels across the timing tabs. Firmware drop tables show counts and
reconciliation results, with individual firmware summaries and window records
in the diagnostic evidence JSON.

The supporting overview identifies the evidence windows. Nano health, Pi health,
and events and sources carry available telemetry, host evidence and recording
context. Supplied clock audits distinguish host receipt-clock steps from gaps in
hardware capture. Reuse provenance retains the original computation revisions.

IR timing distributions and comparisons require a recorded firmware build mask
with latency diagnostics and every-event tracing enabled (bits 3 and 4). The
report discloses trace coverage and missing evidence. Spike-only traces represent
selected threshold crossings. Latency summaries and spike traces can describe
that evidence, but they cannot supply an unbiased event histogram. The firmware
build mask and status records are documented in the [diagnostic inventory](../Development/Config_Defines_Guide.md#diagnostic-inventory-by-build-profile).

For an existing complete combined PPS output, refresh the report from the stored
analysis and any saved diagnostic evidence.

```sh
python -m pendulum_analysis.diagnostic_presentation RUN/pps_analysis --context-run RUN
```

A daily output at `RUN/pps_analysis` can pick up available run evidence and
audits from `RUN`. Use `--context-run RUN` for another output location and
repeat `--diagnostic-source DIRECTORY` to include saved recording evidence from
additional directories. Recording directories can contain `STS.CSV` for Nano
telemetry, `RAW.jsonl` for receipt timestamps, `PI.CSV` for Pi application
events, and `manifest.json` for segment identity and committed file lengths.
Use `--host-health FILE` for a saved Pi host-health JSONL log. Saved diagnostics
can cover different periods from the historical PPS population. The report
shows coverage for each evidence source. When first building combined results,
`pendulum_analysis.combined --context-run RUN` sets the daily context explicitly.
The `pendulum_analysis.pps_presentation` module also accepts the refresh command
and writes the same diagnostics report.

The refresh writes `report.html`, `report.md`, separate `diagnostics/` assets and `presentation.json`, which
records the presentation implementation and evidence. Stored PPS calculations,
exports, plots and independent receiver reports retain their original bytes and
computation origins. Refresh an already verified historical run in a separate
copy when the verification binds its earlier report documents.

### Explicit operating regimes and pooled regressions

`--regimes FILE` accepts a separate operating-regime definition. Operator-context
notes remain annotations: they never silently assign a regime or exclude data.
Each regime has a unique `id`, timezone-aware `start_utc`, optional exclusive
`end_utc`, and optional `label`. Ranges must not overlap. For example, this public
example is deliberately synthetic:

```json
{
  "schema": "pendulum-analysis-regimes.v1",
  "regimes": [
    {"id": "setting-a", "start_utc": "2001-02-03T12:00:00Z", "end_utc": "2001-02-04T12:00:00Z"},
    {"id": "setting-b", "start_utc": "2001-02-04T12:00:00Z"}
  ]
}
```

Receipt provenance assigns regimes; missing or uncovered times are unclassified.
Declared ranges affect regression populations, not capture validity or the spot,
phase and local variation panels. Complete cycles or PPS intervals spanning a
regime boundary are excluded from regime-specific regression aggregates. This
does not invent a disturbance duration around an approximate operator event.

Regressions rebuild matched sensor/response populations from the calibrated
intervals. Hourly aggregates keep continuity runs and regimes separate. Common
slopes use within-group variation with separate epoch/regime intercepts, with
rank/conditioning checks and per-regime sensitivity fits. Chronological holdouts
use training-only coefficients and centres; there are no independent-sample
p-values. Sensor coverage and unavailable fits remain explicit. With no explicit
regimes the baselines are epoch-specific; notes alone do not establish stable
operating conditions. Outputs are `pooled_environment_*` under `csv/`.

Temperature + CIPM-2007 air density (`temperature_density`) is the preferred
environmental model throughout shared and individual suite reports. It appears
first in model summaries and supplies the individual suite's observed/fitted and
remaining-variation panels. This presentation preference changes no fitted
coefficients, matched populations, thresholds or validation split, and does not
promise the best held-out score. All other sensor and density models remain
available for comparison, including their chronological validation results.
`preferred_environment_model` and `preferred_environment_model_status` identify
the policy and actual availability in JSON summaries. Missing or insufficient
preferred fits remain explicit; no comparison model silently replaces them.
The dedicated legacy PPS diagnostic fits temperature only and labels the
preferred temperature + density model unavailable.

The density predictor uses the CIPM-2007 equation over 0–40 °C for observatory
analysis, with 400 ppm CO₂ assumed. Values outside the published 15–27 °C
range are extrapolated. Both ranges use 600–1100 hPa absolute pressure and
0–100% RH. A grid comparison at 23,001 points against CoolProp 7.2's
ASHRAE RP-1485 humid-air model found a maximum relative density difference
of 49.2 ppm over the observatory range. This compares equations, independent
of sensor calibration.

For an operator-declared clean-period boundary, select the requested population
before analysis or declare it explicitly as a regime. A regime definition labels
populations and does not filter away other recorded data. Windows spanning that
boundary must remain disclosed.

## Inputs and validity

PCPS.CSV supplies the PPS sequence, timestamp, state, holdover age and drop
counter. The three capture diagnostics are optional. Compact PPS records
leave `cap16`, `latency16` and `now32` blank. Optional PCSW.CSV supplies one
period record per sequence number, with five edge timestamps and the optical
and period-record drop counters. In measurement CSV v1 these timestamps are
`edge_tick` and `edge0_tick` through `edge4_tick`; older recordings and
internal calculations use `*_tcb0`. The historical counter name `drop_swing`
counts lost period records. See the [measurement headers](../Raspberry.Pi/DATA_FORMAT.md#measurement-csvs)
for the exact recorded columns and receipt-time semantics.

File-name case is ignored, but ambiguous case variants fail. The input may
be a run directory or its PCPS.CSV. STS.CSV is preserved as metadata. The
versioned recording manifest can supply the nominal counter frequency.

Source files are never changed or sorted. `source_row` counts CSV records with
the header as 1. Syntax failures, duplicate headers and missing columns fail
the command. Invalid required fields are retained as events, with
parsed field values in the invalid-fields table. Pandas type and missing-value
inference occurs before this export, so it is not a byte-for-byte preservation
of the original CSV text. Invalid sequence values have no phase
assignment. Missing observations are never filled with zero.

Timelines use unsigned modular differences. A sequence gap selects additional
whole counter wraps only if elapsed time agrees with the expected sequence
duration to within 10% of one period. Resets, invalid rows and ambiguous
chronology start new epochs. A forward period interval shorter than half a
counter wrap retains chronology even if its mechanical duration is abnormal.
Observed elapsed time joins known spans; unknown time between epochs is not UTC.

Clock frequency requires consecutive sequence numbers, locked status at both
endpoints, no new cumulative PPS drop and a duration within 5% of one nominal
second. When a PPS record supplies the capture diagnostics, all three fields
must be valid and `(now32-edge) mod 2^32 = latency16` must hold. Compact records
qualify on the timing and continuity checks, with the raw cross-check unavailable.
Existing historical drop counts do not disqualify every later observation.
The arithmetic identity does not prove physically accurate capture timestamps.

Raw period eligibility requires valid integers, ordered edges, total duration
strictly inside ±25% of the configured pendulum period, no new reported drops and consistent
edge4-to-next-edge0 ownership for consecutive sequences. This wide mechanical
bound retains the impulse pattern; there is no global robust outlier deletion.
The first period is excluded if any initial drop count is nonzero; later periods
are checked for changes in cumulative counts. Duplicate or ambiguous events are
also excluded. All components of a period use the same population.

The default `--profile synchronome` excludes suspected optical-clearance loss
from raw and calibrated results. It checks whether either blocked interval
exceeds 20% of its swing (`--max-blocked-fraction`) or either swing differs
from nominal by more than 25% (`--half-period-tolerance`). These are validity
guards. Valid periods after recovery keep their original sequence phase.
`--profile generic` skips the Synchronome-specific guards. See
`swing_sensor_runs.csv` for episodes and interval exports for measured durations.
In the archived 67-day recording, the operator identified its final episode as
coast-down with incomplete optical clearance.

## The 15/30-bin mapping

For extended period sequence `s` and fixed origin `o`, `phase15` indexes the 15 period positions and `*_phase30` the 30 swing positions in the impulse cycle:

```text
phase15 = (s - o) % 15
tick_phase30 = 2 * phase15
tock_phase30 = 2 * phase15 + 1
```

| Measurement  | Owned interval | Bin          |
| ------------ | -------------- | ------------ |
| Period       | edge0 → edge4  | phase15      |
| Tick open    | edge0 → edge1  | tick_phase30 |
| Tick blocked | edge1 → edge2  | tick_phase30 |
| Tick swing   | edge0 → edge2  | tick_phase30 |
| Tock open    | edge2 → edge3  | tock_phase30 |
| Tock blocked | edge3 → edge4  | tock_phase30 |
| Tock swing   | edge2 → edge4  | tock_phase30 |

The table describes acquisition-edge ownership and the `exit` timing reference.
With the default `midpoint` reference, period and swing endpoints move to the
corresponding blocked-passage centres; their phase ownership stays as shown.
Open and blocked endpoints stay as shown. The same phase mapping is used in
aggregation, plots and ownership examples. A missing period record removes its two swing measurements and never shifts later phase bins.
Using `seq % 30` alone would cover 30 periods. The swing positions use both the period position and the tick/tock identity. PCPS sequence and row number are never mechanical phase indices.

Every phase-coloured chart uses the same fixed 15-colour key as **Pendulum
behaviour over time**, including static figures and interactive explorers.
Swing positions `2p` (tick) and `2p+1` (tock) inherit period phase `p`'s colour;
circles/solid lines identify tick and triangles/dashed lines identify tock.
Swing-position boxplots use plain tick boxes and hatched tock boxes. Complete-cycle
means combine all 15 phases and use neutral motion lines. Heatmap shading still
encodes the labelled numerical value; coloured phase-axis labels retain the
shared phase key.

Counter sequence wrap is extended before modulo phase; resets have separate
epochs with independent phase origins. Shared mechanical phase pooling requires
accepted impulse alignment in each epoch. Phase zero is only the documented sequence
convention until a physical impulse anchor is independently established.

The supported suite does not output a calibrated physical sensor offset.

## Clock calibration

Raw durations divide captured cycles by nominal frequency and remain available
as a distinct view. The PPS-calibrated view uses the common PPS package's
`canonical_metrology` timescale: a centred, non-causal local quadratic fit of
raw PPS phase estimates counter frequency across many observations. The default
window is 61 seconds, configurable with `--pps-window-seconds`; it is a default,
not an automatically selected optimum for every oscillator. Estimator settings
and coverage are recorded in report metadata.

PCPS and PCSW align through shared TCB0 hardware timestamps and their observed
ranges. Parser-local epoch numbers are not cross-file identities. Missing PPS
captures are cadence/coverage anomalies and do not by themselves reset the
counter timeline. Counter resets and ambiguous chronology remain boundaries.
If a period range overlaps more than one PPS counter epoch, calibration is
unavailable even when one epoch covers more complete periods. Extra overlap is
not evidence of epoch identity after a reboot. Analyse receiver sessions
separately to resolve that ambiguity; never concatenate them to establish a
shared calibration. Within one counter epoch, whole-wrap translations still
require a unique maximum overlap.
Lock, capture validity and calibration coverage are separate from continuity.
Periods crossing unusable PPS coverage are excluded from calibration, with no
fallback to nominal durations in the calibrated view. Calibration can resume
when adequate valid PPS observations return.

The recorded PPS state describes the instant before the current edge. A
locked pair alone cannot establish acceptance. For each contiguous run of
valid locked rows with stable drop counts, the calibration gate reconstructs
a reference from the median of the first five intervals within the 5% cadence
screen (at least three in that initial window, otherwise nominal). It applies
the Nano's inclusive ±20,000-tick gate and integer 1/64 reference update.
An early extra leaves the candidate in place. A late edge starts a new
candidate. A fit cannot cross a rejected edge or use a longer candidate
interval spanning an extra raw edge.

This reconstruction is independent of UTC labelling. The raw file does not
carry the exact internal reference or per-edge decision, so a late join
near a threshold can differ from the live validator. Compare the recorded
PPS diagnostics when investigating such boundaries.

The estimator does not declare every observed PPS interval to be exactly one
second. This avoids directly injecting individual PPS interval jitter into
pendulum periods. It uses raw captures, leaving projection corrections diagnostic.
Unknown whole-wrap offsets or indistinguishable reset histories cannot be
resolved from raw counters alone; ambiguous associations remain unavailable.
Both files must describe the same hardware recording, subject to the alignment
assumptions recorded in the output.

The historical timer-projection normalization remains a separately labelled
PCPS diagnostic. It does not silently modify the reference timestamps used for
period calibration.

## Absolute UTC of captured edges

The suite can timestamp each recorded optical edge using the optional `pps_utc`
and `pps_utc_source` columns in PCPS. The `nmea_rmc` source identifies a GNSS UTC
second associated with the specific hardware-captured rising PPS edge by the
receiver and recorder. The [measurement format](../Raspberry.Pi/DATA_FORMAT.md#measurement-csvs)
describes how these labels reach PCPS.

The shared TCB0 range establishes the counter alignment for both the UTC mapping
and period metrology. UTC is then interpolated linearly between adjacent valid
PPS captures labelled one UTC second apart. The mapping requires continuous PPS
sequence, plausible pulse spacing and an unchanged PPS drop count. It leaves
unsupported edges blank at the ends of coverage, around missing labels or pulses
and across resets or ambiguous counter alignments. Unlabelled historical files
still support relative PPS calibration. The UTC mapping and the centred PPS
frequency fit have independent validity and can cover different edges or periods.

With `--export-intervals`, the native `swing_intervals.csv.gz` and
`swing_source_intervals.csv.gz` contain `edge0_utc` through `edge4_utc`. These UTC
timestamps refer to the physical edge counts on the same source row, including
when optical-midpoint timing or odd-anchor pairing is selected. The corresponding
native products are also saved in combined mode. The archived canonical-v2
analysis includes these fields in `pcsw/csv/01_derived_intervals_sampled_v2.csv`.

- `utc_valid` indicates that all five source edges have UTC timestamps.
- `utc_basis` identifies the source as `pps_utc:nmea_rmc` when any edge has UTC.
- `utc_reason` records the UTC alignment result, including incomplete coverage.

An individually supported edge is retained even when the period has incomplete
UTC coverage. The suite reports full and partial coverage in
`summary.json` under `swings.capture_utc`. The `clock_timescale.csv` table records
accepted PPS labels and the intervals eligible for UTC interpolation. Combined
calendar axes and receipt-based selection continue to use `receipt_utc`, the
host receipt time or its recorded selection provenance.

## Pendulum time series

`swing_time_series.png` shows every eligible calibrated full period and a
separate panel of nonoverlapping complete 15-period averages. A group contains
sequence phases 0 through 14 exactly once, with all source rows consecutive,
within one epoch, and all periods measurement-valid and PPS-calibrated. Its mean
is the sum of its 15 period durations divided by 15; periods containing an impulse contribute
normally. Partial ends, missing observations and exclusions make the whole
group unavailable. Later groups retain their sequence assignment. Lines break
at unavailable or missing groups and epoch boundaries; no smoothing or gap
filling is applied. `swing_cycles.csv` retains group coverage and source IDs.
Period error is expressed in microseconds relative to the configured nominal
period; the individual and average panels use separate vertical scales.

Every eligible calibrated individual period is plotted, without sampling.
Colours identify `(extended sequence - phase_origin) mod 15`, using the same
phase assignment as the statistics, so missing rows never shift later colours.
A discrete colour key shows all 15 phases.

The individual/average period timeline and pendulum frequency timelines use a
display-only rule for isolated extremes: the central 99% range (0.5th to 99.5th
percentiles), with 10% of that span added at each end. Individual periods use the
union of per-phase ranges, preserving the regular impulse bands. Groups with fewer than
20 finite values retain their full range; constant populations get a small
nonzero margin. Bounds are applied only when observations remain off-scale.
Each off-scale point is marked by a black X at its actual time and the upper
or lower chart edge, with counts in the legend. This is a display flag, not a
classification of bad measurements. The original observations remain in all
statistics and exports. `swing_plot_offscale_points.csv` records their actual
values, identifiers, bounds and panel (period panels use µs; frequency panels
use ppm). Phase profiles, heatmaps, polar charts, local component details and
environmental charts retain their full scales.

Available environmental panels use hourly PCSW readings, screened for invalid
and stale values on PCSW's own timeline. This avoids assuming that the PCPS and
PCSW recording starts or parser epochs are identical. The readings provide
context without a fitted correction. Long timing exclusions are shaded red.

Each epoch also has a calibrated mean 15-phase full-period profile and a
phase-versus-time heatmap. The profile includes every eligible calibrated
period. The heatmap uses only complete 15-period groups, so every phase has equal
exposure in each time group. It subtracts the equal-phase mean within each time
group; the separate rate timeline retains the overall changes. Empty time
groups remain blank. Hourly, six-hour, daily or weekly groups are selected to
keep about 96 or fewer time groups for the recording. Values, exposure, group
boundaries and the selected width are exported in `swing_phase_evolution.csv`
and recorded in `summary.json`. This is descriptive analysis of observed
patterns; it does not identify physical direction, release timing or cause.

The optional detail chart shows full periods plus the four open/blocked edge
intervals over the requested window. Acquisition-order labels (edge 0 to 1,
1 to 2, 2 to 3 and 3 to 4) avoid assigning physical direction. Lines break at
missing sequences, exclusions and epochs. An unavailable window is labelled.

Optional autocorrelation centres each epoch’s series of 15-period averages on its mean and uses
a biased estimator: each lag's sum of paired products is divided by the full
epoch sum of squared deviations. Pairs must belong to one uninterrupted run;
missing groups are never compressed. At least 20 pairs support a lag, up to
120 cycles (about one hour at the nominal period). Lag seconds use observed
mean separation. Drift remains included, with no significance bounds or claim
of a physical cause. Constant or insufficient series are unavailable. The
values and pair counts are exported as `swing_autocorrelation.csv` when requested.

## Rolling variation and complete-cycle stability

The former automatic four-hour frequency section is replaced by the variation
component. Its 15-period arithmetic mean advances by one period; a separately
labelled alternative emits once per complete phase-0..14 cycle. Both use only
consecutive, eligible PPS-calibrated support, with gaps left unfilled. Plotting
frequency is a units option, using `(nominal_period / mean_period - 1) * 1e6`
ppm, with no arbitrary mean offset removed.

Local peak-to-peak range is max minus min over `(t-120 s, t]` of those mean
periods. The table's median local SD is the median of the population standard
deviations about each complete two-minute window's own mean. Drift remains
included. Sparse and dense cadence values stay separate; the points overlap
and their count is not an independent-sample count. After every gap, a fresh
uninterrupted two-minute span is required. CSVs retain every available value.

Select an interval explicitly, inspect its two-minute detail and four-hour
context, and read range, RMS, slope and explicitly labelled detrended RMS for
that selection. No interval is labelled quiet automatically. The plots retain
drift; detrending affects only that labelled statistic.

Allan/Hadamard estimates use nonoverlapping complete-cycle measurements, with
all contributing differences inside eligible uninterrupted runs. Hollow markers
flag fewer than ten disjoint three-block spans; they are not confidence intervals.
The optional PCA is ordinary covariance PCA in unscaled microseconds, fitted
separately per dataset. Optional Welch spectra retain physical mean-period power
in µs²/Hz and disclose segment duration, coverage and cadence approximation.
No ranked peak is automatically interpreted as a mechanical oscillator.

## Passage speed and estimated amplitude

The fourth default component follows variation/stability and precedes environment.
It uses the existing eligible PPS-calibrated five-edge measurements. Invalid
chronology, drops, calibration gaps and optical-clearance exclusions remain gaps;
no missing measurement is carried forward. Epochs are analysed separately.

For each tick/tock blocked passage, speed is `w / B` in mm/s, where `w` is the
effective optical blocked path and `B` its PPS-calibrated blocked duration. This
is a passage-averaged speed magnitude, not signed velocity or a direct measurement
of instantaneous BDC speed. Estimated angular semi-amplitude is
`A = v * P / (2*pi*r)` in radians, converted to degrees, using that record's full
calibrated period `P` and pivot-to-beam radius `r`. It describes centre-to-peak
angle, not peak-to-peak travel. The near-BDC harmonic model can be inaccurate for
an offset gate or a passage overlapping the impulse. Tick/tock do not identify
physical left/right, and phase zero does not locate a mechanical impulse.

`--optical-path-mm` defaults to the provisional effective blocked path of 3.79 mm;
`--pivot-to-beam-mm` defaults to 1242 mm. Both must be finite and positive and are
recorded in settings and `summary.json` motion metadata. Absolute scale uncertainty
from optical switching thresholds is not represented by the observed passage
spread. A common duration-scale change affects speed inversely and cancels from
the amplitude ratio. The definitions match the Pi's harmonic motion model;
offline values use the offline PPS calibration and need not equal live values.

Every individual estimate is calculated before averaging: mean speed is the
mean of `w/B`, not `w/mean(B)`. Complete 15-period cycle means require all 15
consecutive, eligible, calibrated records, covering every phase once. Tick/tock
means remain separate. Squared amplitude is calculated per passage, then averaged
over all 30 passages; the square of mean amplitude is not substituted.

The overview aligns speed and semi-amplitude on one time axis, showing all
individual passages and complete-cycle means. The embedded interval explorer
switches between those populations and between absolute units and percentage
change from each epoch/side's whole-epoch eligible individual arithmetic mean.
It also shows blocked duration and full-period detail for individual records.
Above 100,000 source periods, the explorer initially shows complete-cycle means.
Individual records are stored losslessly in 16,384-record companion script chunks,
loaded only for the selected interval; at most four chunks form a selected view
and two decoded chunks remain cached. Choosing individual passages at whole-run
scale selects a 90-second central detail; explicitly requested wide individual
intervals fall back to cycle averages with a visible explanation. Every individual
passage remains available on zooming in, in the static overview and in CSV exports.
The companion scripts also load when opening the report directly from disk.
This bounds browser memory instead of decoding millions of redundant observations
when the report first opens. Short recordings retain embedded individual data.
Selected means, sample SD and peak-to-peak statistics use every finite value in
the interval. Pixel-column first/last/min/max reduction affects only drawing,
not statistics or exports. The static local view respects `--detail-start-hours`
and `--detail-duration-seconds`; by default it starts at the epoch's first record.

Swing-phase profiles use complete cycles only and show the mean plus
observed 5th–95th percentile spread, not confidence intervals. Counts and SD are
exported. `same_direction_change_pct` compares each phase's mean with the preceding
same-direction phase's mean (two swing positions earlier, wrapping within the
profile); it is descriptive, not an impulse detector or a measured loss law.
Phase evolution heatmaps use the same time-bin width as period phase evolution.
Colours show percentage deviation from each side's equal-phase mean in each time
bin. Missing bins are blank. Absolute timelines retain the drift removed by this
heatmap centring.

Amplitude/period plots pair complete-cycle period with mean squared estimated
amplitude. Fits use hourly averages of those paired cycles. Each hour requires
30 nominal minutes of complete cycles; fits require 24 eligible hours. An
amplitude-only fit uses the motion population. The environment-only and
environment-plus-amplitude fits use exactly the same cycles, with all 15 readings
passing existing physical/stale screening for all three environmental sensors.
Their common hours, chronological split and constant baseline make later prediction
errors comparable. The earliest 70% train the final 30%, with at least 24 training
and 12 test hours. Training alone supplies scaling, coefficients and the constant
baseline. Adjusted slopes are withheld if centred/scaled predictors lack full
rank or have condition number above 30. Velocity is not another predictor because
it derives from the same optical measurements.

These fits are descriptive associations. Shared capture edges, use of period in
the amplitude estimate, drift and escapement effects can produce associations;
the fitted slope is not automatically a circular-error coefficient. No periods
are corrected, and no independent-sample significance claims are made.

`csv/swing_motion_observations.csv.gz` retains source rows, extended sequences,
epochs, phase, passage times, calibrated blocked durations, period, eligibility,
estimates and relative changes. Unavailable values stay missing. Companion
`swing_motion_cycles`, `swing_motion_summary`, `swing_motion_phase`,
`swing_motion_evolution`, `swing_motion_hourly`, `swing_motion_fits`,
`swing_motion_validation` and `swing_motion_predictions` CSVs retain full precision,
coverage and model status. Predictions distinguish full-run descriptive fits
from held-out predictions. Geometry, formulas and population definitions are
recorded in the report and summary. Motion tables remain exported with
`--no-pendulum-components`, which suppresses the component figures and explorer.

### Adjacent-pair response and blocked-duration asymmetry

The motion component also includes these default views:

- Adjacent-pair speed average `(v_tick + v_tock)/2` and difference
  `v_tick - v_tock`, with means, medians and observed 5th–95th percentile spread.
  Absolute mm/s and shared-cycle normalized values are shown together.
- Paired-profile evolution heatmaps and an interval selector for overlaid phase
  inspection. These average individually normalized pairs; no per-phase baseline
  or fitted decay is removed.
- A blocked-duration asymmetry timeline: raw `B_tick - B_tock` in microseconds,
  fractional difference and mean blocked duration for speed context.

These views require existing complete valid 15-period cycles. Each epoch and
uninterrupted complete-cycle section (`pair_run`) has its own summaries. Static
figures show the longest section, labelled with its exposure and bounds. The
interactive section selector exposes the others without pooling them. A gap,
ineligible cycle, missing cycle or epoch boundary ends a section. No pair is
formed across a cycle boundary. Source tick/tock identity and the difference sign
are retained if accepted odd-half alignment makes tock occur before tick.
Phase zero follows the report's alignment status; sequence-based phase is not
labelled as a measured mechanical impulse.

For each cycle, `base` is the arithmetic mean of all 30 passage speeds. The
normalized average is `100*(pair_average/base - 1)` and normalized difference is
`100*speed_difference/base`. Both use that same baseline: separate directional
normalization would remove part of the response being inspected. There is no
per-phase centring. Uniform optical-path or duration-scale factors cancel from
these percentages.

Blocked-duration timelines first calculate each complete cycle's mean difference
and mean blocked duration. Fractional difference is their ratio, then averaged
across cycles in each time bin. This cancels a common multiplicative duration
scale; it does not isolate sensor movement. Adjacent passages occur at different
times, so both speed and duration differences include within-period evolution as
well as direction-dependent effects. No displacement, settling time, ringing
frequency or mechanical mode is inferred.

Optional diagnostics are explicit, independent switches:

- `--motion-distributions` adds box/violin views, with box and whiskers selected
  initially in the interactive view. Choose every phase in one interval or one
  phase across all elapsed intervals. Boxes use quartiles, median and the most
  extreme observed values within 1.5 IQR; outlier counts are retained in hover
  labels and exports. Violin densities use a Gaussian bandwidth of 0.22 times
  the whole-section sample SD, fixed in absolute units for each phase/metric
  across its intervals. A density needs at least five nonconstant values; a box
  remains available for sparse or constant samples. Density widths are scaled
  separately, not proportional to counts, and no modes are counted.
- `--motion-split-hours 24` sets elapsed-time distribution intervals within each
  section. Whole cycles are assigned by their midpoint; the final interval may
  be shorter. Splits start at the first cycle midpoint, not UTC midnight. Width
  is widened by an integer factor when needed to keep at most 96 intervals per
  section. Actual bounds, width and exposure are exported. Recordings/epochs are
  already separate; these splits do not combine different recording runs.
- `--motion-tail-pairs FIRST LAST` adds a per-cycle straight-line reference on an
  explicitly selected inclusive range of pairs 0–14 (at least three pairs).
  The reference is extrapolated over the cycle and subtracted from the normalized
  profiles. Raw profiles remain visible; residuals use percentage points. There
  is no default tail range and no claim that a selected range is free or quiet.
- `--motion-pairing-checks` compares ordinary swing-phase pairs `(2p, 2p+1)` with
  shifted pairs `(2p+1, 2p+2)` at their respective passage midpoints. Shifted pairs
  omit pair 14 and use the original 30-speed cycle baseline. Difference signs
  and source passage identities remain explicit.
- `--motion-decay-pairs FIRST LAST` checks an explicitly selected inclusive range
  0–13. It linearly interpolates first-direction blocked durations between their
  bracketing passage times to the second-direction time, within the same cycle.
  Raw and interpolated asymmetry use the same complete selected ranges. This
  assumes locally smooth duration evolution; it is a diagnostic, not a correction
  to the source data or a universal decay model.

`csv/swing_motion_pairs.csv.gz` retains every selected pair, source passage IDs,
shared baseline, raw and normalized values and optional reference residuals.
`swing_motion_pair_runs`, `_phase`, `_evolution`, `_cycles`, `_timeline` and
`_splits` CSVs retain exposure and full statistics. Optional `_distributions`
contains the exact box statistics, KDE grids and densities. Optional
`swing_motion_pair_shifted.csv.gz` and `_shifted_phase.csv` retain the shifted
comparison; `swing_motion_pair_decay.csv.gz` and `_decay_cycles.csv` retain
interpolation weights, matched observations and cycle completeness. Formulas,
sign conventions, selected ranges and smoothing assumptions appear in
`summary.json` under motion `adjacent_pairs`. Optical-centre inference, automatic
mode/shoulder detection, bootstrap investigations and research-specific contrasts
remain in the workbench.

## Pendulum period and environmental readings

The four pendulum analysis components follow the behaviour overview; environment and
closed exposure/support sections follow them. Display tables use four
significant figures for general estimates and retain exact integer counts.
Period summaries use milliseconds to 1 µs and spread in microseconds
to 0.01 µs. Full-precision exports are unchanged.

A single **Environment and remaining variation** section leads with the
pendulum response. The three sensor associations share a response axis;
preferred temperature + air-density observed/fitted and remaining-variation
traces share a time axis.
Repeated single-sensor residual charts are omitted. The visible table keeps
coverage, residual RMS and later-hour fit/constant prediction errors together.
Capture-clock associations remain in a closed supporting subsection, because
they measure oscillator response against PPS rather than pendulum sensitivity.
Methods are explained once; slopes and validation populations are available
in expandable detail. Every plotted response keeps its own dataset's scales.

Default tables fit each of temperature, humidity and pressure separately to
PPS-calibrated period, using only complete 15-period groups. For each channel,
all 15 sensor readings in a group must be physically valid and pass the existing
retrospective stale-value screen. Period and sensor means use exactly the same
groups; no unmatched environmental observations contribute. Each group is
assigned to its midpoint hour on the PCSW timeline. Hourly period and sensor
means weight complete groups equally. Hours require at least 30 nominal
minutes of eligible groups; fits require at least 24 eligible hours in one
epoch for local detail fits. Shared report fits use the pooled regime-aware
method above; sensor readings are never interpolated.

Separate single-sensor least-squares fits have an intercept and export slope
(µs per °C, percentage point RH or hPa), full-run R², hourly/group coverage,
sensor range and observed elapsed span. These are descriptive associations:
shared time trends or correlation among sensors can create a fit, and the
single-sensor slopes are not independent environmental effects. The measured
periods are not environmentally corrected. Independent-sample p-values are
omitted because hourly values can remain serially correlated.

A chronological 70/30 check trains on the earliest eligible hours and predicts
the latest, requiring at least 24 training and 12 test hours. It compares test
RMSE against the mean period of the same training population. Both use only
training data. Lower RMSE is better; a fit that loses to this constant baseline
has not transferred to later hours. Full coefficients, paired hourly values,
coverage and validation are exported in `swing_environment_fits.csv`,
`swing_environment_hourly.csv` and `swing_environment_validation.csv`.
Unavailable/constant sensors and insufficient coverage are labelled explicitly.

The all-three comparison model uses only cycles with all three sensors screened-valid
on all 15 periods. It is not a join of unmatched single-sensor hourly means.
Adjusted slopes and predictions follow the same rank/conditioning and chronological
policies as the clock associations. Expanded results are in
`swing_environment_all_fits.csv`, `swing_environment_all_validation.csv`,
`swing_environment_joint_hourly.csv` and `swing_environment_predictions.csv`.

## Summaries and optional distribution diagnostics

When `--phase-polars` is requested, `swing_eN_pps_calibrated_phase_polars.png` places period
(15-phase) and swing (30-phase) medians side by side, with matching jitter
charts below them, per epoch. Jitter is the sample standard deviation of
individual eligible durations within each phase; slow drift remains included.
All four charts retain full scales, including extreme phase values. Period bars are
deviations from the pooled period median. Swing bars use separate
pooled tick and tock medians, preserving each direction’s pattern despite a
large offset between opposite-direction swings. References are printed in milliseconds; bars are
in microseconds. Tick and tock labels refer to acquisition order, not travel
direction. Swing deviations here are measured differences in µs. Some historical
reports explicitly double a swing deviation to express it on a period-equivalent
scale. Divide those historical values by two to recover the swing deviation.
Missing statistics are marked with a cross, including jitter for
bins with fewer than two events. No mean panel, raw comparison or duplicate
robust-spread chart is added to this combined layout.

Each eligible event is formed before statistics are calculated. In particular,
the median full duration is not the sum of component medians. Every expected
phase bin appears, including empty bins, with record, eligible and excluded counts.

The HTML and Markdown reports also summarise periods, tick and tock swings, and
beam-open and beam-blocked intervals for every epoch. Raw populations are included
only with `--raw-phase-charts`; `--diagnostics` adds detailed statistics. The
default shows calibrated count, mean and sample standard deviation. Diagnostic rows show count, mean,
median, sample standard deviation, robust spread (1.4826 × MAD), 5th and 95th
percentiles, minimum and maximum. Reported durations are in milliseconds and
spreads in microseconds; CSV statistics remain in seconds;
spread includes slow drift and phase structure. Empty populations are labelled
unavailable, as is sample standard deviation for a single event. The existing
`swing_component_summary.csv` retains full precision and gains `p05` and `p95`.
Full-precision statistics remain in the CSV exports.

The phase-15 distribution component is included by default, with full-population
moments and clearly marked scale exceptions. Scale hints use isolated phase
median offsets relative to typical phase IQR, rather than assigning an impulse
identity; dispersed offsets keep shared scales. All hints are dataset-local and
the viewer can override each phase. Zoom discloses exact hidden counts.

`--diagnostics` adds calibrated boxes and cancellation views. Adding
`--raw-phase-charts` enables the raw counterparts; `--phase-polars` requests
polar views. Together these options provide:

- 15-bin period mean and median polar bars;
- 30-bin swing, open and blocked component mean/median polar bars;
- corresponding standard deviation and scaled-MAD polar bars;
- 15-bin period and 30-bin swing box-and-whisker plots;
- paired tick/tock cancellation density plots;
- full component statistics in the 15-bin table, including tick and tock;
- exposure, weekly pattern and minute/hour/day period summaries.

Mean/median polar charts show signed deviations from a fixed pooled median,
using the same scale in the paired charts. Swing and component charts use
separate pooled tick/tock references, printed below the chart. Grey rings mark
zero, inward/outward bars indicate shorter/longer durations, and absolute means
and medians remain in the CSV. This retains phase structure while avoiding
dominance by the constant directional asymmetry. Blue/even bins are tick;
orange/odd bins are tock. Empty bins are marked, not plotted as zero values.

Standard deviation is centred on the bin mean; scaled MAD is 1.4826 times the
median absolute deviation from the bin median. Raw jitter includes slow drift.
No per-phase baseline is subtracted before displaying the mean/median pattern.
The separate weekly persistence heatmap removes each week's directional centre
and explicitly identifies that transformation.

Box-and-whisker charts use individual eligible durations in milliseconds. Boxes
span Q1–Q3, the line is the median, whiskers reach the furthest sample within
1.5 × IQR, and dots show all outliers. Missing phase bins are marked with a cross;
they do not shift later events. Tick and tock alternate in the 30-bin chart.

Cancellation charts pair the tick and tock swings from the same period. One panel
subtracts each direction's epoch mean; the other subtracts each direction's
phase-bin mean. Both retain all finite eligible pairs and apply no time
detrending. Negative correlation indicates opposing swing deviations;
the dashed line shows exact cancellation in their sum. Each panel reports the
sample standard deviations of both halves and their sum, plus the hypothetical
independent-halves spread `sqrt(σ_tick² + σ_tock²)`. These are descriptive
statistics, not evidence of causation or a confidence interval. Constant residuals
have unavailable correlation, and fewer than two eligible pairs produce no
cancellation chart. Singleton phase bins contribute zero within-phase residuals.

Raw and PPS-calibrated populations and epochs remain separate. The report's
data links include `plots/half_cancellation_statistics.csv`, which retains headers
even when no eligible pairs are available. Existing polar charts, summaries and
exports are unchanged.

## Clock phase, stability and environment

The default HTML and Markdown reports include compact PPS data quality,
GPS state/holdover and mean/standard-deviation frequency summaries, plus
classified event counts. Detailed diagnostics with `--diagnostics` include
PPS summary tables for data quality,
the sequential interval-filter counts, GPS state counts and lock/holdover health,
raw and diagnostic-normalized timing distributions, capture/ISR latency and
cap16 phase coverage. Matching `clock_*` CSV exports retain full precision,
population definitions, standard deviation, MAD, scaled MAD, IQR and percentiles.
Interval statistics use the same eligibility mask as the clock analysis;
capture latency and phase coverage use all records with valid required fields.
The optional `pps_jitter_ticks` channel is labelled unavailable when absent.

Latency event tables use the existing historical threshold of strictly more
than 485 cycles; the report shows the eight largest and exports all of them.
Large-latency runs stop at sequence gaps and epoch boundaries. cap16 coverage
uses 256 equal bins across the full 16-bit timer, with a circular empty-gap
measure and descriptive uniform-bin ratios. These capture-system diagnostics
are not pendulum-performance scores or statistical significance tests.

The default clock plots show measured frequency against PPS and the raw
gap-aware Allan deviation. Environmental associations and remaining variation
show all three sensors, the preferred temperature + air-density fit and retained
comparison models. The old clock/environmental-validity plot and accumulated
phase plot are omitted from the report. Minute/hour/day summaries and legacy
phase columns remain exported for diagnosis.

Overlapping Allan deviation compares adjacent m-sample averages separated by m
seconds. Every contributing 2m window must be valid and within one epoch. Gaps
are never compressed, and no rolling-median detrending changes the raw result.
Each point needs at least 20 disjoint supporting pairs. Approximate 95% intervals
resample squared-difference blocks of at least one day or 4τ, requiring eight
blocks. They preserve within-block dependence but are not formal metrological
confidence guarantees. Raw and diagnostic-normalized curves remain distinct.

Environmental channels are checked separately. An unchanged recorded run lasting
at least `stale_seconds`, with enough observations, is retrospectively marked
stale from its first unchanged reading. Invalid/stale values are excluded from
fits and retained visibly for diagnosis. This is a screening rule, not direct
sensor-age telemetry; a genuinely constant signal could also be flagged.

Environmental validity checks and clock models use optional channels on PCPS;
environmental columns present only on PCSW do not feed these models.

Clock associations require at least 1800 matched one-second observations per
hour. All-three hourly means and timing responses use the exact same underlying
valid observations. Single-sensor models keep each sensor's own valid population.
The combined model standardises predictors to inspect rank and conditioning;
adjusted slopes are withheld if rank is deficient or condition number exceeds
30, matching the dashboard policy. A combined prediction may still be shown.
Fits require 24 eligible hours; the chronological 70/30 check requires 24 training
and 12 test hours. Local detail fits retain separate epochs; the shared report
uses epoch/regime baselines. No independent-sample p-values are used.
Legacy temperature candidate-model CSVs remain available, but the report's
environmental sections and residual plots lead with the preferred temperature + air-density implementation; all-three fits remain comparisons.

## Outputs and validation

`summary.json` records settings, counts, exclusions, models, input-file and suite-source hashes,
runtime versions, plot names and completion. `csv/` contains clock aggregates,
phase summaries, stability estimates, environmental validity/models, period
component/phase/weekly tables and events. `swing_bin_examples.csv` shows original
IDs and component phases at the start of PCSW and around every period event. All counts
and statistics use the complete input; plots use summaries, not random sampling.

Source hashes cover the suite and shared PPS analysis implementation, not a
firmware binary or every external dependency. Firmware information is retained only
when supplied in STS metadata. Report generation stages files before copying
them into the output directory; reusing a directory overwrites matching names
but does not delete obsolete files from previous runs. Use a fresh `--out`
directory when changing inputs or settings to keep the output set unambiguous.

Use the [development and validation guide](../Development/Development_and_Validation.md) for
the analysis-only environment, affected checks and the maintained `analysis`
component group.

Focused tests cover missing rows, sequence/counter wraps, resets, component
ownership, tick/tock parity, empty bins, medians of complete events, cumulative
drops, paired lock status, invalid clock coverage, gap-aware Allan deviation,
sensor staleness, forward-only fitting and report generation. The older analysis
modules and their explicitly historical entry points remain regression references;
the supported `pendulum-analyze` command selects the reviewed report for audited
runs and the current suite for raw timing inputs. The complete component group
includes named Pi consumers and requires the complete host environment. An
unrestricted pytest run also collects Pi tests requiring Python 3.11+ and the
Pi package's dependencies.
