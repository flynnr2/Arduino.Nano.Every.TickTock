# Pendulum Observatory

<a name="system-layout"></a>
<a name="what-is-this"></a>
<a name="why-does-it-exist"></a>

Measure a pendulum’s rate and stability. An Arduino Nano Every timestamps
optical crossings and GNSS reference pulses. A computer or Raspberry Pi records
the measurements for analysis.

1. [Capture pendulum data](#capture-pendulum-data)
2. [Analyse data offline](#analyse-data-offline)
3. [Set up a headless Pi](#set-up-a-headless-pi)

<a name="how-do-i-build-the-nano-firmware"></a>
<a name="how-do-i-run-it"></a>

## Capture pendulum data

Follow the [Nano Every quick start](Docs/Nano.Every/Nano_Every_Quick_Start.md)
to choose your carrier, build and flash the firmware, and make a short USB
recording on your computer. Check that `PCPS.CSV` and `PCSW.CSV` contain data
before starting a longer run. For Arduino IDE builds or a different hardware
configuration, see the [Nano setup guide](Docs/Nano.Every/Nano_Every_Setup.md).

## Analyse data offline

Use a USB recording, a [measurement export from the
Pi](Docs/Raspberry.Pi/STORAGE.md#summaries-and-analysis), or the
[bundled synthetic example](examples/README.md). To try the example, run these
commands from the repository root with Python 3.9 or newer:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
pendulum-analyze examples/synthetic --out analysis_test/synthetic
```

On Windows PowerShell, use `python` to create the environment and
`.\.venv\Scripts\Activate.ps1` to activate it. Open
`analysis_test/synthetic/report.html` in your browser. For your own data,
replace `examples/synthetic` and choose a new output folder. See the
[analysis guide](Docs/Analysis/Clock_Swing_Analysis.md) for inputs, options and
report interpretation.

## Set up a headless Pi

Use a Raspberry Pi Zero 2 W for continuous recording and a web dashboard on your
local network.

1. Set up Raspberry Pi OS Lite, Wi-Fi and SSH.
   [Pi setup checklist](Docs/Raspberry.Pi/SETUP_CHECKLIST.md)
2. Connect the Nano and install the recording and web services.
   [Wiring](Docs/Raspberry.Pi/WIRING.md) ·
   [Installation](Docs/Raspberry.Pi/INSTALL.md)
3. Open `http://pendulum.local:8080/` from another device, using your Pi’s
   hostname or IP address. Check that the dashboard shows live pendulum data and
   the Pi is saving recordings. [Pi receiver guide](Raspberry.Pi/README.md)

<a name="where-is-everything-else-documented"></a>

## Further documentation

[Documentation index](Docs/README.md) ·
[Carrier designs and assembly](Hardware/README.md) ·
[Development and tests](Docs/Development/README.md) ·
[Historical Uno R4 receiver](Docs/Z.Uno.R4.Deprecated/README.md)

Use `scripts/` for repository validation and CI, `tools/` for commands you
run on the host, and `tests/` for regression suites and fixtures.
