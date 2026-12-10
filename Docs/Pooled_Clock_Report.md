# Pooled clock report

The supported daily analysis package is `pendulum_analysis.review`. It is the
maintained version of the reviewed pooled Synchronome report. The underlying
suite and PPS packages still calculate and verify native measurements; this
package presents those measurements in one report.

## Open a completed daily dataset

```sh
pendulum-analyze RUN
# Equivalent from a checkout or installed package:
python -m pendulum_analysis.review RUN
```

`RUN` is a completed audited daily dataset containing its selection audit, receipt
provenance, independent analyses and pooled products. The command builds
`RUN/analysis_report/report.html` and finishes. An unchanged, complete result is
reused; changed source evidence, analysis code or report assets causes a rebuild.

Open `report.html` for the saved report, recording views and source record details.
Open **Open report.command** in the same folder for the local calculator, or run:

```sh
python -m pendulum_analysis.review RUN --serve --open-browser
```

The calculator serves only on the local computer. Select recordings and apply
the selection to recalculate. Results are cached by selected recordings, timing
reference, historical-comparison choice, source evidence and calculation code.
The first calculation can take a few minutes for long recordings; cached
selections reopen immediately. Closing the server leaves the saved report usable.
Use `--out DIRECTORY` to put the report outside the dataset.

## Export both reports as offline PDFs

Install Chromium or Chrome locally, then use the directory of a verified daily
run that contains both completed reports:

```sh
pendulum-analyze RUN --format pdf --out DIRECTORY
```

The command writes `swing-analysis.pdf` and `acquisition-system-diagnostics.pdf`.
It reads the verified local summaries and chart files and prints static A4
reports. The PDF renderer works offline and uses a temporary browser profile.
Exact values and source rows remain available in the run's companion exports.

The pendulum analysis PDF covers all recordings. Use `--scope part-0001` for an
individual pendulum recording. It includes the scope’s thermal residual chart when
that chart is available in the verified run. The acquisition edition covers the
audited run. Use `--chromium PATH` if the executable is outside the usual
installation locations.
The default output directory is `RUN/pdf`. Choose a new directory when the two
filenames already exist, so earlier PDFs are preserved.

## Read the report

- **Operating assessment:** supported hourly gain or loss, mean rate at the same
  rating setting, and estimated one-sided pendulum arc. The report states the
  averaging population; it differs from the live display's latest 300 periods.
- **General horology:** individual periods and swings, speed, estimated
  semi-amplitude, complete-cycle rate, Allan and Hadamard stability, local
  15-period means and trailing two-minute range/standard deviation. Folded optical
  evidence includes adjacent-pair A/D, normalized phase profiles, directional and
  blocked-time asymmetry, phase evolution and 24-hour interval distributions with
  actual coverage. Environmental evidence includes observed/fitted/residual
  plots, coefficients, centres, rank, sensitivity and later-hour checks;
  amplitude² models compare identical supported hourly populations. Separate
  recordings and unverified gaps remain separate.
- **Synchronome:** **Phase pattern and contributions** restores the full 15-phase
  profile, recording comparison, phase distributions, weekly/five-minute
  evolution and full-width signed contributions versus nominal and each
  continuous segment's own phase medians. It also includes impulse-aligned
  swing positions, motion around the impulse cycle and individual swing distributions.
  Unanchored recordings remain available for ordinary timing.
- **PPS** and **Data quality:** collapsed at the bottom. Exceptions at the top
  link to the reasons for exclusions and the supporting source records. PPS
  environmental response uses its independent selected-window clock population.

The same format serves pooled and individual recording views. Full-period phase
history uses every eligible period in each five-minute bin, retaining the median
and observed minimum and maximum. Source records load on demand. The raw overview
is explicitly sampled; focused windows can load every row. Static distributions
retain individual swing populations, counts and tail identities. Swing positions
0–1 share one pooled central-99% x range and 2–29 another, with common bin width;
each view has its own common percentage y scale.

Local-variation interval controls load complete 15-period mean series only when
opened. Statistics use every supported row in the requested interval. Drawing
retains each pixel's first, minimum, maximum and last observation within each
continuous run, so a brief dip survives reduction. The standard view marks tails
outside its central display range; full-range figures and complete numeric
exports remain available. Missing support is stated in place of an omitted section.

Diagnostics are calculated once per recording and timing convention, then pooled
or filtered for each view. Mechanical tick/tock labels are aligned before paired
diagnostics; original capture-side labels and source ownership remain in the
source inspector. No cycles or rolling windows are formed across recordings,
gaps or calibration boundaries. A coverage inventory in `build.json` and
independent source verification protect against silently losing report sections.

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

Keep independent capture validation, native computation/reuse, pooled science
products, source guards and final daily verification. Then, from the bound clean
production checkout, run:

```sh
python -m pendulum_analysis.daily RUN report
```

This builds the midpoint report, independently checks it against the recorded
intervals and receipt provenance, and makes `RUN/report.html` open it. It preserves
the former dataset index as `recording-audit.html` and records the new verification
under `analysis-report.json` and `final-verification.json`. Native measurement
products and their computation origins remain intact. Publish the latest-result
link only after this step succeeds. The daily schedule and retention policy are
unchanged.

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

Raw captures, collections and PPS-only inputs still use the suite through
`pendulum-analyze` or `python -m pendulum_analysis.suite`. They produce the checked
measurement products required by the daily report.
