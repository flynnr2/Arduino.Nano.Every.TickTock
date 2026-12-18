# Nano Every firmware quick start

Clone, build, upload and check the Nano firmware using the current production
recipe. Allow a separate commissioning session for new hardware. For other
receivers, diagnostic builds, Arduino IDE compilation and troubleshooting, use
the [full setup guide](Nano_Every_Setup.md).

This recipe uses a **16 MHz external clock**, USB data/commands at **115200 baud**,
a high-when-blocked OPB912 optical sensor, and a **PPS-capable Adafruit Ultimate
GPS V3/compatible PMTK receiver in navigation mode**. These match the recorded
bench settings. The production build includes the current diagnostics; building
it does not establish what is already installed on an instrument.

## 1. Check the hardware first

Use the [hardware companion](Nano_Every_Setup.md#hardware-companion) to select
the assembly guide for your exact carrier revision. The reviewed **A.11 assembly
guide** owns A.11 wiring, shunts, power and electrical checks. Its power and PPS
selection differ from A.9. Complete those checks before applying power.

The normal binary needs a working **16 MHz clock on Nano D2/PA0 before boot**.
A bare Nano without that clock needs the full guide's internal-clock build.
Use a Micro-USB **data** cable. You can compile without connecting any hardware.

## 2. Install the build tools

Install [Git](https://git-scm.com/downloads), [Python](https://www.python.org/downloads/)
(3.11+ recommended; the wrapper requires 3.9+) and
[Arduino CLI](https://docs.arduino.cc/arduino-cli/installation/). Make sure each
command is available in a new terminal:

```sh
git --version
python3 --version
arduino-cli version
```

On Windows, use `python` wherever this guide says `python3`. Examples use one
command per line and work from the repository root.

**No Library Manager downloads are needed for the Nano firmware.** The board
package supplies Arduino, EEPROM, the AVR compiler and upload tools. The GPS
implementation is included in this repository. Python packages are needed only
if you also want the optional laptop recorder below.

## 3. Clone and install the board package

For the public source:

```sh
git clone https://github.com/flynnr2/Arduino.Nano.Every.TickTock.git
cd Arduino.Nano.Every.TickTock
arduino-cli core update-index
arduino-cli core install arduino:megaavr@1.8.8
arduino-cli core list
git rev-parse HEAD
git status --short
```

Use a release/revision containing this guide and `tools/build_nano.py`. If you
already have the full project checkout, open a terminal there instead of cloning
again. See the [full guide](Nano_Every_Setup.md#get-the-source) for that route.
Keep the core at **1.8.8**; the build checks that version and its UART source.
Internet access is needed for installation, not for an already provisioned build.

## 4. Compile production

```sh
python3 tools/build_nano.py --gnss-target adafruit --build-path build/nano-every
```

Wait for a successful exit and the flash/SRAM report. The wrapper selects Nano
Every, **Registers emulation off** and **16 MHz**, applies the required compiler
options, stamps the Git identity, and generates the diagnostic core overlay.
It leaves the installed board core unchanged. It does not upload anything.

Keep the build directory, especially `Nano.Every.ino.hex` and
`nano-build-manifest.json`. The manifest must report `status: succeeded`.
Uncommitted changes produce `dirty: true`; use a clean, identified source
revision for an installation you need to reproduce.

## 5. Upload the binary you just built

Uploading interrupts acquisition and restarts the Nano. On an existing
instrument, first record its startup identity and saved settings as described
in the [full guide](Nano_Every_Setup.md#upload-and-rollback). Close Serial Monitor,
the recorder and any other program using the port.

Connect the intended Nano and list ports:

```sh
arduino-cli board list
```

Replace `YOUR_PORT` with the Nano's listed port, such as `/dev/cu.usbmodem101`,
`/dev/ttyACM0` or `COM5`, then run this single-line command:

```sh
arduino-cli upload --fqbn arduino:megaavr:nona4809:mode=off --port YOUR_PORT --input-dir build/nano-every --verify --verbose Nano.Every
```

Check the upload and verification output. This command uses the existing
binary; it does not compile again. If using the IDE to view the project, do not
press its Upload button to load this wrapper-built image.

## 6. Check identity and select the receiver

Open Arduino IDE Serial Monitor (or another serial terminal) on that port at
**115200 baud**, with **Newline** line ending. Opening the port may reset the
Nano. Send one command at a time:

```text
emit startup
get opticalBlockedHigh
get receiverProfile
get receiverTimingMode
get externalPpsQualified
reference status
```

Compare the `build_id` Git stamp, dirty flag, `gnss_target=adafruit` and
capabilities with the build manifest. Receiving records alone does not identify the loaded firmware.

For the Adafruit/OPB912 recipe above, inspect the existing values first, then
change only values that differ, in this order:

```text
set receiverTimingMode 0
set receiverProfile 5
set opticalBlockedHigh 1
set externalPpsQualified 0
reference restart
```

Wait for each successful `STS,OK,set,...` reply. **Each successful `set` saves
immediately**; no separate save command is needed. A fresh Nano defaults to
`receiverProfile=0` (none), so simply flashing production does not select GPS.
Do not use `reset defaults` as a normal startup step.

Use `reference status` again. Allow the receiver to identify, configure and
acquire a valid fix; check GNSS source, receiver readiness, eligibility and PPS
health. Profile 5 operates at **38400 baud on Serial1**, independently of the
115200-baud USB monitor. PPS lock may take about a minute after admission.
Healthy reference output includes `src=gnss`, `cfg=4` (Ready), `err=0`,
`eligible=1` and `pps_health=1`. The separate `pps` field moves from `1`
(acquiring) to `2` (locked); these fields can take time to settle. See
[reference status interpretation](../Development/Firmware_Updates.md#reference-status-interpretation).
Regular pulses alone do not establish a valid reference. The production
Adafruit UTC pairing window is provisional; absolute UTC validation remains a
separate commissioning check.

## 7. Make a short trial recording

Close Serial Monitor. For an optional laptop recording, install `pyserial` in a
virtual environment and start the recorder:

```sh
python3 -m venv build/capture-venv
```

Activate it with `source build/capture-venv/bin/activate` on macOS/Linux, or
`.\build\capture-venv\Scripts\Activate.ps1` in Windows PowerShell. Then:

```sh
python -m pip install pyserial
python tools/nano_capture.py --out workbench/recordings/my-first-recording
```

With PPS present and the pendulum moving, check that `PCPS.CSV`, `PCSW.CSV` and
`wire_raw.log` receive data. Stop with Ctrl+C. Check continuity, unexpected
resets and increases in capture-drop counters before starting a long run in a
new folder. See the [capture guide](../../tools/README.md) for port selection and
file handling, or the [Pi guide](../../Raspberry.Pi/README.md) for continuous logging.
