# Pendulum Observatory

<a name="system-layout"></a>
<a name="what-is-this"></a>
<a name="why-does-it-exist"></a>

Pendulum Observatory measures a clock pendulum’s rate and stability. An Arduino
Nano Every timestamps optical crossings and a pulse-per-second (PPS) reference
on one timer. Record over USB on a computer or run a Raspberry Pi recorder and
dashboard.

1. [Capture pendulum data](#capture-pendulum-data)
2. [Analyse data offline](#analyse-data-offline)
3. [Set up a headless Pi](#set-up-a-headless-pi)

## How it works

```mermaid
flowchart LR
    Optical[Optical sensor] --> Nano[Nano Every]
    PPS[GNSS or external PPS] --> Nano
    TCXO[16 MHz TCXO] -->|External clock| Nano
    Nano -->|USB serial| Laptop[Computer recorder]
    Nano -->|USB serial| Pi[Pi recorder and dashboard]
    Laptop -->|CSV recording| Analysis[Offline analysis]
    Pi -->|CSV export| Analysis
```

<a name="how-do-i-build-the-nano-firmware"></a>
<a name="how-do-i-run-it"></a>

## Capture pendulum data

1. Start with the [breadboard wiring](Docs/Nano.Every/Wiring.md) or the
   [Reviewed A.11 carrier guide](Hardware/NanoEveryCarrier/README.md).
2. Build and flash the firmware for your clock and receiver.
   [Nano setup](Docs/Nano.Every/Nano_Every_Setup.md)
3. Record over USB. Check for PPS rows in `PCPS.CSV` and period capture rows in
   `PCSW.CSV`. [First recording](tools/README.md)

## Analyse data offline

Generate an HTML report from a USB recording or a
[Pi measurement export](Docs/Raspberry.Pi/STORAGE.md#summaries-and-analysis).
To try the built-in example, run these commands from the repository root with
Python 3.9 or newer.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
pendulum-analyze examples/synthetic --out analysis_test/synthetic
```

Open `analysis_test/synthetic/report.html`. For your own recording, pass its
directory and choose a fresh output folder. On Windows PowerShell, use `python`
to create the environment and `.\.venv\Scripts\Activate.ps1` to activate it.
[Analysis guides](Docs/Analysis/README.md)

## Set up a headless Pi

Use a Raspberry Pi Zero 2 W to record continuously and view the clock’s live
rate, history, and receiver health on your local network.

- [Install and commission the Pi receiver](Docs/Raspberry.Pi/README.md)
- [Try the demo](Raspberry.Pi/README.md#try-it-on-the-mac-without-hardware)

<a name="where-is-everything-else-documented"></a>

## Further documentation

[Documentation index](Docs/README.md) ·
[Hardware and assembly](Hardware/README.md) ·
[Development and tests](Docs/Development/README.md) ·
[Historical Uno R4 receiver](Docs/Z.Uno.R4.Deprecated/README.md) ·
[MIT licence](LICENSE)
