# Arduino Pendulum Timer

Capture firmware, logging and display software, and analysis tooling for high-precision pendulum timing.

## System Layout

```text
Arduino.Pendulum.Timer/
├── Nano.Every/         Precision capture firmware
├── Uno.R4.Deprecated/  Deprecated Uno receiver, retained for reference
├── Raspberry.Pi/       Pi Zero 2 W receiver, sensors, OLED and web
├── Docs/               System, protocol and component documentation
├── tests/              Capture, Pi, analysis and deprecated Uno tests
├── tools/              Minimal Nano serial capture tool
└── pendulum_analysis/  Offline clock and pendulum analysis
```

This is the combined repository for the complete Arduino Pendulum Timer (A.P.T)
system. The Nano Every timestamps pendulum and PPS events. A receiver handles storage,
environmental measurements, display and network access. The deprecated Uno receiver
and the Raspberry Pi replacement live here alongside the capture firmware.

- [Deprecated Uno R4 setup and validation](Uno.R4.Deprecated/README.md)
- [Raspberry Pi receiver and quickstart](Raspberry.Pi/README.md)
- [Hardware designs and prototype build files](Hardware/README.md)
- [Display repository import and provenance](Docs/Uno.R4.Deprecated/IMPORT.md)

The former `Arduino.Pendulum.Timer.Display` repository provides historical reference;
all maintained system components now belong here.

## What Is This?

The firmware captures pendulum beam-crossing edges and GPS PPS pulses on a shared ATmega4809 timer base, then emits serial timing records for host capture and offline analysis.

The repository also includes `pendulum_analysis`, a local PCPS clock and PCSW period analysis suite.

## Why Does It Exist?

The project is intended to measure pendulum rate, stability, jitter, impulse-cycle structure, and clock/timebase health while preserving raw timing evidence for later reinterpretation.

## How Do I Build the Nano Firmware?

Start with the [Nano Every quick start](Docs/Nano_Every_Quick_Start.md) for
clone, tool installation, production compilation, upload and first recording.
The [full setup guide](Docs/Nano_Every_Setup.md) covers IDE builds, other build
profiles and the hardware-guide handoff. No extra Arduino libraries are needed.

Use the command below for [the Nano Every firmware](Nano.Every/Nano.Every.ino); it includes the compiler options used to retain flash headroom and stamps the Git revision automatically. Board acceptance is tracked in [the firmware update guide](Docs/Firmware_Updates.md).

The default build uses an external main clock on **D2/PA0**. Supply that clock
before boot at the frequency selected by the build (`F_CPU`), or build with
`USE_EXTCLK_MAIN=0` for the internal-clock path. See [wiring](Docs/Wiring.md).

The [development and validation guide](Docs/Development_and_Validation.md)
records build prerequisites, the tested board core and separate host/board checks.
With Arduino megaAVR core 1.8.8 installed, compile from the repository root:

```bash
python3 tools/build_nano.py --gnss-target adafruit --build-path build/nano-every
```

The wrapper explicitly disables ATMEGA328 register emulation and selects
16 MHz. To build in the IDE, install the **Pendulum Nano Every** board
definition and use **Tools → GNSS receiver**. See the [IDE setup](Docs/Nano_Every_Setup.md#build-in-arduino-ide-with-the-receiver-menu).

The default production build emits five-second latency summaries and an LT
trace for every retained optical or PPS capture event. `--profile capture-only`
omits latency diagnostics for baseline testing. `--profile latency-trace` is a
compatibility alias for `production`. All profiles include compact startup
identity. Select one GNSS model or PPS only at build time. See the
[diagnostic inventory](Docs/Config_Defines_Guide.md#diagnostic-inventory-by-build-profile).

## How Do I Run It?

Flash the firmware and connect the Nano to a laptop with a USB data cable.
Data and commands default to USB **`Serial` at 115200 baud**. The
[Nano capture tool](tools/README.md) writes files for later analysis:

```bash
python3 -m pip install pyserial
python3 tools/nano_capture.py --out ./my-recording
```

Use Python 3.9 or later (`python` on Windows). A single identified Nano Every
port is selected automatically; use `--list-ports` and `--port PORT` when needed.
The tool requests `emit meta` automatically, preserves received bytes in a raw
log, and writes `PCPS.CSV` and `PCSW.CSV` after validating the capture metadata.
Stop with Ctrl+C. Choose a new output directory for each recording: existing
output files are never overwritten, and storage management is yours.

The firmware emits canonical capture records for host calculation and offline
PPS calibration:

- `CFG` and `STS` metadata/status rows
- `SCH` schema declarations
- `CSW` period rows
- `CPS` PPS rows

For continuous logging, sensor enrichment, OLED and Wi-Fi monitoring, use the
[Raspberry Pi receiver](Raspberry.Pi/README.md), with its
[OS Lite setup checklist](Raspberry.Pi/SETUP_CHECKLIST.md),
[installation guide](Raspberry.Pi/INSTALL.md), [wiring schedule](Raspberry.Pi/WIRING.md),
[GPS/chrony timekeeping plan](Raspberry.Pi/TIMEKEEPING.md) and
[recording contract](Raspberry.Pi/DATA_FORMAT.md). Its software has automated
coverage; physical Pi acceptance remains to be completed. OLED, dashboard and
ThingSpeak share a PPS-calibrated 300-period mean. On a 2 s pendulum, each period record spans
two swings (tick and tock), so this averages about 10 minutes and the clock
makes 60 beats/min. The Synchronome impulse cycle is 15 periods, or 30 swings.
The [record guide](Docs/Pendulum_Data_Record_Guide.md#pendulum-timing-terms)
explains how the photogate measures these intervals. Optional
[individual-period forecast diagnostics](Raspberry.Pi/OBSERVATORY.md#individual-period-forecast-diagnostics)
learn a configurable repeating cycle and score predictions before learning.
They remain available through status, saved results and replay tools; the
dashboard prediction section has been removed.

The default daily analysis is the [pooled clock report](Docs/Pooled_Clock_Report.md),
with optical midpoint timing, recording selection, individual period and swing
inspection, and collapsed PPS and data-quality sections. After a completed audited
daily run, `pendulum-analyze RUN` builds `RUN/analysis_report/report.html` and an
`Open report.command` launcher for the local calculator. The daily workflow makes
this report the main `Data/pendulum0_latest/report.html` entry point.

Acquisition System Diagnostics is the standard combined PPS report at
`RUN/pps_analysis/report.html`. Its three timing tabs cover PPS ISR and
oscillator behaviour, IR ISR and oscillator behaviour, and the IR/PPS ISR
comparison. Supporting sections cover Nano telemetry, Pi health, and recording
events and sources. The report shows which evidence was saved for each view.
See [refreshing acquisition diagnostics](Docs/Clock_Swing_Analysis.md#acquisition-system-diagnostics).

For experiments feeding the same PPS into the direct and sensor inputs, use
the dedicated [dual-PPS analysis package](Docs/Dual_PPS_Analysis.md). It compares
capture paths, pulse widths, clock stability and production PPS correction
residuals, with optional baseline and averaging-window comparisons. Its tracked
code is under `pendulum_analysis/dual_pps/`; recordings and generated reports
remain private analysis artifacts.

Try the underlying capture analysis with the checked-in synthetic recording, from the repository
root (Python 3.9 or newer):

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
pendulum-analyze examples/synthetic --out analysis_test/synthetic
```

Or run directly from this checkout:

```bash
python -m pendulum_analysis.suite examples/synthetic --out analysis_test/synthetic
```

Open `analysis_test/synthetic/report.html`. On Windows, activate with
`.venv\Scripts\Activate.ps1` in PowerShell. This small synthetic example checks
the workflow; it cannot demonstrate long-run stability or environmental models.
Replace `examples/synthetic` with your recording directory for real analysis;
without `--out`, output goes into its `analysis_suite` directory. Local recordings
under `Data/` are not distributed with the repository. The [examples guide](examples/README.md)
shows current CSVs for the Nano build profiles and a runnable operator annotation.

The commands default to one shared report across recording sessions and gaps.
Calibrated observations and valid local calculations feed shared PPS and period
panels; gaps remain visible. Add `--detail-reports` to also render independent
run reports, or `--collection-mode separate` for the legacy view. Add
`--impulse-alignment` to compare mechanical phase across epochs; each epoch must
establish its own anchor. Use `--regimes FILE` to declare operating conditions
for regressions with shared slopes and separate epoch/regime baselines. See [combining datasets across breaks](Docs/Clock_Swing_Analysis.md#combining-valid-datasets-across-breaks).

Mechanical adjustments stay inside a continuous recording. Add
`--operator-context FILE` to either analysis command to retain dated operator
annotations without resetting PPS calibration, phase or complete cycles. See
[adjustment annotations](Docs/Clock_Swing_Analysis.md#mechanical-adjustments-are-annotations)
for the JSON format and the limits of comparisons across changed settings.

PCPS is required; PCSW adds the period analysis. This is the standard pendulum
analysis, available through `pendulum-analyze`. Its default report includes
PPS-calibrated periods using optical entry/exit midpoint timing, phase evolution,
phase-15 distributions, signed phase contributions, and rolling average/local variation with Allan/Hadamard stability.
Midpoint timing estimates sensor-centre passage, not calibrated bottom dead centre.
Use `--timing-reference exit` for falling-exit timing; both references remain
exported and the report includes their comparison. Open and blocked measurements
keep their acquisition-edge definitions.
Local variation tables include peak-to-peak range and median local standard
deviation over the same two-minute windows. Each dataset supplies its own scales
and references; interval controls do not select quiet periods automatically.
Temperature + CIPM-2007 air density is the preferred environmental model in
shared and individual suite reports. Temperature, humidity, pressure, all-three
and other density models remain comparisons, with chronological checks and
explicit coverage. Preference does not imply a win on every held-out comparison. The four pendulum analysis
components follow the behaviour overview; environmental analysis follows them,
with capture-clock support and exposure folded away. Tables use compact display
precision and exact counts; exports retain full precision. Sections collapse
individually, with an expand/collapse-all control. Add
`--detail-start-hours 24` for a local 90-second component view,
`--autocorrelation` for persistence, `--period-pca` or `--period-spectra` for optional
investigations, and `--diagnostics` for extra supporting tables/charts. Raw phase
charts require `--raw-phase-charts`; polar charts require `--phase-polars`.
Neither is included by default, even with `--diagnostics`.
The fourth component adds passage speed and estimated semi-amplitude timelines,
an interactive interval explorer, complete-cycle averages, 30-position swing profiles,
phase evolution and amplitude/period associations. Optical geometry is provisional:
`--optical-path-mm` defaults to 3.79 and `--pivot-to-beam-mm` to 1242.
Amplitude is a near-BDC harmonic estimate of centre-to-peak angle; tick/tock do
not establish physical left/right. Matched environmental comparisons test whether
mean squared amplitude improves prediction of later hours.
The motion component also shows adjacent tick/tock pair averages and differences,
their evolution and blocked-duration asymmetry, separated by continuous section.
Add `--motion-distributions` for split box/violin views (elapsed intervals set by
`--motion-split-hours`), `--motion-pairing-checks` for shifted adjacent pairs,
or explicitly select ranges with `--motion-tail-pairs FIRST LAST` and
`--motion-decay-pairs FIRST LAST` for line-reference and smooth-evolution checks.
See [paired response definitions and options](Docs/Clock_Swing_Analysis.md#adjacent-pair-response-and-blocked-duration-asymmetry).
`--no-pendulum-components` omits the four components. Full CSV statistics
remain available. HTML charts and overview interactive data are embedded.
Long recordings load individual motion details in bounded chunks from the
companion `plots` folder; keep the complete report folder for detailed inspection
and downloadable CSV/JSON files.

For scheduled refreshes, [reuse completed receiver reports](Docs/Analysis_Reuse.md)
while rebuilding the active receiver and pooled views.

See [Clock and pendulum analysis](Docs/Clock_Swing_Analysis.md) for the input contract,
bin/component mapping, settings and validation. This replaces the earlier
canonical-v2 and capture-only commands; old configuration and output schemas are
not translated. Historical analysis modules remain only for regression reference.

For tests, use the [validation guide](Docs/Development_and_Validation.md).
Whole-repository tests require Python 3.11 or newer and both packages' test
dependencies; the analysis-only installation above is not sufficient.

## Where Is Everything Else Documented?

Start with [Docs/README.md](Docs/README.md).

Primary owners:

- Wire protocol: [Docs/Protocol_Wire_Contract.md](Docs/Protocol_Wire_Contract.md)
- Data-record semantics: [Docs/Pendulum_Data_Record_Guide.md](Docs/Pendulum_Data_Record_Guide.md)
- Analysis suite: [Docs/Clock_Swing_Analysis.md](Docs/Clock_Swing_Analysis.md)
- Firmware architecture: [Docs/Implementation_Overview.md](Docs/Implementation_Overview.md)
- Hardware wiring: [Docs/Wiring.md](Docs/Wiring.md)
- Development setup and checks: [Docs/Development_and_Validation.md](Docs/Development_and_Validation.md)
