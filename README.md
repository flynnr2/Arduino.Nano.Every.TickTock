# Pendulum Observatory

<a name="system-layout"></a>
<a name="what-is-this"></a>
<a name="why-does-it-exist"></a>

Pendulum Observatory measures a clock pendulum’s rate and stability.
1. An Arduino Nano Every with an external oscillator (see notes) uses a single timeline to timestamp

   - The optical crossings by the pendulum using a sensor
   - A pulse-per-second (PPS) reference

2. Data can be recorded over USB on a computer or by a Raspberry Pi. The Pi also
   provides a web dashboard and other features.

3. Captured data can be further investigated with an offline analysis suite

Notes
- Pendulum Observatory relies on some specific features of the Arduino Nano Every

  - It can latch edges from the sensor and PPS in hardware, minimizing latency
  - A higher quality external oscillator on pin D2 (EXTCLK) can replace the onboard oscillator (INTCLK)

- Using the Arduino Nano Every with its onboard oscillator is very much **NOT** recommended as it is neither accurate nor stable; sample benchmarking of the onboard oscillator vs. a 16 Mhz ECS-TXO-5032-160-TR shown in the table below


| Oscillator Metric      | Obvservations | Avg. time error   | Std dev         |
| :--------------------- | ------------: | ----------------: | --------------: |
| Onboard raw err        | 83,111        | 942.176 µs/s      | 216.454 µs/s    |
| Onboard pps adj err    | 83,111        | -3.704 µs/s       | 129.282 µs/s    |
| 16 Mhz ECS raw err     | 73,090        | 890.063 ns/s      | 54.688 ns/s     |
| 16 Mhz ECS pps adj err | 73,090        | 1.125 ns/s        | 43.625 ns/s     |

## Getting Started

0. [How it works](#how-it-works)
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
   [A.11 Carrier guide](Hardware/NanoEveryCarrier/README.md).
2. Build and flash the firmware for your clock and receiver.
   [Nano Quick Start](Docs/Nano.Every/Nano_Every_Quick_Start.md)
   Production reports latency summaries and traces spikes. For full edge traces
   or RMC timestamp statistics, see the
   [diagnostic build profiles](Docs/Development/Development_and_Validation.md#wrapper-build-profiles).
3. For a computer recording, follow the [first recording guide](tools/README.md).
   Check for PPS rows in `PCPS.CSV` and period capture rows in `PCSW.CSV`.
   To record on a Pi, follow the [headless Pi setup](#set-up-a-headless-pi).

## Analyse data offline

Generate an HTML report from a computer recording or a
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
(**under development**)

Use a working Raspberry Pi Zero 2 W to record the Nano over USB and view
the dashboard on your local network.

- [First recording checklist](Docs/Raspberry.Pi/SETUP_CHECKLIST.md)
- [Update an installed receiver](Docs/Raspberry.Pi/INSTALL.md)
- [Try the Mac demo](Raspberry.Pi/README.md#try-it-on-the-mac-without-hardware) · [All Pi guides](Docs/Raspberry.Pi/README.md)

<a name="where-is-everything-else-documented"></a>

## Further documentation

[Documentation index](Docs/README.md) ·
[Hardware and assembly](Hardware/README.md) ·
[Development and tests](Docs/Development/README.md) ·
[Historical Uno R4 receiver](Docs/Z.Uno.R4.Deprecated/README.md) ·
[MIT licence](LICENSE)
