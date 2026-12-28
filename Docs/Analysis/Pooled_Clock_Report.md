# Pooled clock report

Daily Swing Analysis opens with the latest completed GMT day's rate,
semi-amplitude, temperature and coverage. Its interactive period explorer,
stability, environmental and Synchronome phase charts cover seven completed
GMT days. Daily Acquisition System Diagnostics uses the PPS and oscillator,
IR and oscillator, and IR and PPS tabs for the latest completed GMT day. The
Nano and Raspberry Pi health sections use that same day's available evidence.
Both reports use the audited receipt cutoff, even when the scheduled run
follows local time. Missing measurements appear as gaps.

## Request other dates

Use the audited run and inclusive GMT dates. The output directory should be
new and outside the audited run.

```sh
python -m pendulum_analysis.review.daily_publication RUN swing \
    --from 2026-12-15 --through 2026-12-21 --out DIRECTORY
python -m pendulum_analysis.review.daily_publication RUN acquisition \
    --from 2026-12-21 --through 2026-12-21 --out DIRECTORY
```

## Request a detailed report from a combined dataset

```sh
pendulum-analyze RUN --out DIRECTORY
```

Use a separate directory to keep the published daily report in place. A
complete detailed report can be reused when the source evidence, timing
settings, code and assets match.

Use the **View** menu to open an individual recording for diagnostics.
For custom dates or an interactive recording selection, launch
`Open report.command` or run:

```sh
python -m pendulum_analysis.review RUN --out DIRECTORY --serve --open-browser
```

The calculator runs locally. Custom dates use GMT and include both selected
calendar days. Apply a selection to recalculate, or reopen a cached result for
the same inputs, dates, timing and comparison settings.
Use `--out DIRECTORY` to keep the report outside the dataset.

## Export both reports as offline PDFs

Install Chromium or Chrome locally, then use the directory of a verified run
that contains both completed reports:

```sh
pendulum-analyze RUN --format pdf --out DIRECTORY
```

The command writes `swing-analysis.pdf` and `acquisition-system-diagnostics.pdf`.
It reads the verified local summaries and chart files and prints static A4
reports. The PDF renderer works offline and uses a temporary browser profile.
Exact values and source rows remain available in the run's companion exports.

The PDFs use the published report coverage. For a legacy detailed report pair,
`--scope part-0001` exports an individual pendulum recording with its thermal
residual chart when available. Use `--chromium PATH` if the executable is outside
the usual installation locations.
The default output directory is `RUN/pdf`. Choose a new directory when the two
filenames already exist, so earlier PDFs are preserved.

## Read the detailed report

- **Operating assessment** shows hourly gain or loss, mean rate at the same
  rating setting, and estimated one-sided pendulum arc. Use the displayed
  averaging population when comparing with the Pi's latest 300 periods.
- **General horology** shows periods, swings, speed, estimated semi-amplitude,
  complete-cycle rate, local variation, Allan/Hadamard stability and the
  environmental fits and holdouts.
- **Synchronome** shows the 15-phase profile, signed contributions versus nominal
  and local phase medians, impulse-aligned swing positions and motion. Unanchored
  recordings remain available for ordinary timing.
- **PPS** and **Data quality** hold the independent clock results, exclusions,
  coverage and supporting source records.

Five-minute phase history uses every eligible period and retains the median and
extrema. The raw overview is sampled. Open a focused interval for all supported
rows and use the full-range view for outlying values. Statistics use every
supported row in the selected interval. Original tick/tock labels and source
ownership remain in the inspector after mechanical alignment. Computation
keeps recordings, gaps and calibration boundaries separate. See `build.json`
for coverage and source hashes.

## Timing and interpretation

Optical midpoint-to-midpoint timing is the default. Each midpoint is halfway in
time between the recorded beam entry and exit:

**Swing duration = preceding blocked duration / 2 + open duration + following blocked duration / 2.**

This removes changes in the exit delay as passage speed varies. It remains an
optical crossing estimate, without a fitted correction to bottom dead centre.
Original edges, open/blocked durations, source ownership and accepted phase
anchors are preserved. Unsupported midpoint boundaries are excluded explicitly.
Exit timing remains selectable, with both conventions in the source record inspector
and the selected convention identified in calculated CSV exports.

Passage speed continues to use effective optical path divided by blocked duration.
The estimated harmonic semi-amplitude uses the selected full period. Optical
geometry and the harmonic approximation still limit its physical interpretation.

Historical comparison is optional and off by default. Its earlier period must
have operator-bounded support inside the dataset. Missing support does not block
rate, stability or period analysis. Flags describe a historical change; they are
neither accepted clock tolerances nor a diagnosis.

## Thermal lag and residuals

Under **Environmental response**, compare temperature and CIPM-2007 air density
with the same model plus a fixed two-hour thermal term. The term is smoothed air
temperature minus current air temperature. It uses earlier matched complete
cycles and resets at a diagnostic-segment or rating-setting boundary or after a
gap exceeding 15 minutes between matched cycles. Both fits use the same hourly
periods and cycle weights.

The pooled comparison omits recordings shorter than 12 hours and a recording
already in progress when the archive is clipped at the declared start of clean
data. The recording views fit their own slopes where the matched hours and
predictor variation permit.
If a recording contributed to the pooled fit but cannot support a separate fit,
its view labels the residuals calculated with pooled slopes. Later-hour curves
use the earlier 70% of distinct observed hours within each continuous segment
and setting to fit the equations. A check needs at least eight training hours
and four test hours, with both models supported.

The report shows the two residual traces, fit and later-hour errors, and
descriptive adjacent-hour correlation for the thermal residual. The CSV retains
the matched hourly predictions and residuals. The JSON gives fit support,
coefficients and group centres. The thermal term uses air measurements to
estimate the pendulum’s delayed response.

## Daily workflow

Keep independent capture validation, native computation and reuse, source
guards, native seals and the recording audit. From the bound clean production
checkout, run:

```sh
python -m pendulum_analysis.daily RUN report
```

This builds both bounded reports and independently checks their counts against
the source receipts. It records the verified results in `analysis-report.json`
and `final-verification.json`. Publish the latest-result link only after checks
of both pages succeed. The builder can run after native sealing without the
two archive combines. A runner that still calls those combines will still pay
their cost.

For a scheduled compact publication, keep the existing retrieval, native
verification, sealing and trace evidence steps. Run the compact report action
after those steps, then check both pages before moving the latest link. The
report paths used by the publisher remain `analysis_report/report.html` and
`pps_analysis/report.html`. Browser checks can look for **Latest completed GMT
day**, **Seven-day trend**, and **Acquisition System Diagnostics**.

To refresh only the report with a newer merged presentation revision, retain the
dataset's original `production-checkout.json` and supply a separate clean-checkout
binding explicitly:

```sh
python -m pendulum_analysis.daily RUN report --presentation-source PRESENTATION_BINDING.json
```

The newer revision must already be merged into `origin/main`. Native computation
requests, runtime settings and source seals must still match exactly. The old
report stays in place until the new candidate passes verification; provenance
records native production and report presentation separately.

Daily performance summaries reuse matching GMT days from the preceding
verified publication. Evidence or calculation changes refresh affected days.
The detailed timing charts use the selected days' observations. The nightly
report action builds a seven-day swing view and a one-day acquisition view.

### Acquisition trace coverage and Nano builds

All four acquisition tabs use the preceding completed GMT day by default.
The shared overview shows receipt windows, trace counts and observed coverage.
The build summary above the tabs shows the recorded Nano revisions, flags, trace
modes and counts. The overview also includes gaps and a recording breakdown.

- **TCB0 wraps** opens first and shows wrap-phase and latency distributions for
  the available IR and PPS captures.
- **IR/PPS arrivals** compares arrivals paired within each continuous counter run
  before pooling the results.
- **PPS ISR & oscillator** shows frequency and Allan deviation from eligible
  sealed PPS intervals and the local TCB2 phase of validated captures.
- **IR ISR** shows local TCB1 phase and capture continuity from eligible
  every-event IR traces.

Nano build identity comes from the recorded `build_id` in STS or the matching
RAW stream, and can carry through a recording boundary when the saved capture
cursor and timing evidence establish continuity. A Nano startup extract can
confirm which boot emitted a build identity if it can be tied to the recording.
The report defaults to assuming the same build for eligible trace groups whose
identity remains missing, and marks that assumption in the coverage. Recorded
build changes and build modes are retained. Spike-only telemetry is excluded
from the full latency distributions.

Add `--assert-same-build` to the daily `report` action or an explicit acquisition
report to fail if recorded build identities disagree. A conflict leaves the
previous verified publication in place.

```sh
python -m pendulum_analysis.review.daily_publication RUN acquisition \
  --from YYYY-MM-DD --through YYYY-MM-DD --out REPORT_DIRECTORY --assert-same-build
```

Raw captures, collections and PPS-only inputs still use the suite through
`pendulum-analyze` or `python -m pendulum_analysis.suite`. They produce the checked
measurement products required by the daily report.
