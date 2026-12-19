# Nano Every firmware quick start

Build and flash the Nano Every, then make a short USB recording. See the
[full setup guide](Nano_Every_Setup.md) for Arduino IDE, other receivers,
custom builds and troubleshooting.

## 1. Check the hardware first

- **Reviewed A.11 carrier.** Follow the [assembly and commissioning guide](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md).
  The example below assumes the Nano controls a PPS-capable Adafruit Ultimate
  GPS V3 or compatible PMTK receiver and uses a high-when-blocked OPB912 sensor.
- **Discrete breadboard.** Follow the [breadboard wiring guide](Wiring.md).
  When the Pi owns the GNSS UART, build the Nano for `pps-only`.

Both builds below require a **16 MHz clock on D2/PA0 at boot**. For a Nano
without that source, use the [internal-clock build](Nano_Every_Setup.md#internal-clock-and-other-custom-builds).
You can build before connecting hardware. Use a Micro-USB data cable for upload
and recording.

## 2. Install the build tools

- **Build and upload** — [Git](https://git-scm.com/downloads),
  [Python 3.9 or newer](https://www.python.org/downloads/),
  [Arduino CLI](https://docs.arduino.cc/arduino-cli/installation/) and Arduino
  megaAVR Boards **1.8.8**. Install the board package in step 3. It supplies
  the Arduino and EEPROM libraries, compiler and upload tools. The sketch
  supplies the GNSS drivers. Together they cover all firmware libraries.
- **Check the Nano over USB** — Use Arduino IDE 2’s Serial Monitor or another
  serial terminal that supports 115200 baud and newline-terminated commands.
- **Record on a computer** — Install `pyserial` in the Python environment in
  [step 7](#7-make-a-short-trial-recording).

On Windows, use `python` wherever this guide says `python3`.

## 3. Clone and install the board package

```sh
git clone https://github.com/flynnr2/Arduino.Nano.Every.TickTock.git
cd Arduino.Nano.Every.TickTock
arduino-cli core update-index
arduino-cli core install arduino:megaavr@1.8.8
```

Run the remaining commands from the repository root. If you already have the
checkout, use it and install the pinned core if needed.

## 4. Compile production

```sh
python3 tools/build_nano.py --gnss-target adafruit --build-path build/nano-every
```

Replace `adafruit` with `pps-only` for the Pi-owned breadboard arrangement.
For other receivers, see [supported targets](Nano_Every_Setup.md#choose-a-build).
The wrapper selects native ATmega4809 registers and 16 MHz, stamps the Git
identity, and prepares the diagnostic UART core. Keep `Nano.Every.ino.hex` and
`nano-build-manifest.json`. Check that the manifest reports `status: succeeded`
and the intended `gnss_target` before uploading.

## 5. Upload the binary you just built

On an existing instrument, [record the current identity and settings](Nano_Every_Setup.md#upload-and-rollback)
before uploading. Uploading restarts the Nano and interrupts capture. Close
Serial Monitor, the recorder and any other program using the port.

Connect the intended Nano and list ports:

```sh
arduino-cli board list
```

Replace `YOUR_PORT` with the Nano's listed port, such as `/dev/cu.usbmodem101`,
`/dev/ttyACM0` or `COM5`, then run this single-line command:

```sh
arduino-cli upload --fqbn arduino:megaavr:nona4809:mode=off --port YOUR_PORT --input-dir build/nano-every --verify --verbose Nano.Every
```

Check the upload verification output. Use this command to load the wrapper-built
image. The IDE Upload button builds a new image.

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

Compare the `build_id` Git stamp, dirty flag, target and capabilities with the
manifest. With `pps-only`, skip the receiver settings below. For the documented
OPB912 breadboard wiring, if `get opticalBlockedHigh` reports `0`, send
`set opticalBlockedHigh 1` and check the `STS,OK,set,...` reply. Record with PPS
present and the pendulum moving. In `PCPS.CSV`,
`pps_state_before=2` indicates locked frequency discipline before that capture.
The reference status line reports
`enabled=0,mode=legacy_pps` because Nano receiver control is disabled.

For the Adafruit/OPB912 recipe above, inspect the existing values first, then
change only values that differ, in this order:

```text
set receiverTimingMode 0
set receiverProfile 5
set opticalBlockedHigh 1
set externalPpsQualified 0
reference restart
```

Wait for `STS,OK,set,...` after each change. A successful `set` saves immediately.
A fresh Nano starts with `receiverProfile=0` (none). Profile 5 uses 38400 baud
on Serial1, while USB stays at 115200 baud.

After the receiver acquires a fix, use `reference status` again. Look for
`src=gnss`, `cfg=4` (ready), `err=0`, `eligible=1` and `pps_health=1`. The `pps`
field moves from `1` (acquiring) to `2` (locked) after the acquisition dwell.
Use the [reference status guide](../Development/Firmware_Updates.md#reference-status-interpretation)
to interpret the fields. Confirm absolute UTC association separately during
commissioning.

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

If auto-detection finds zero or multiple Nano ports, run
`python tools/nano_capture.py --list-ports` and add `--port YOUR_PORT`.
With PPS present and the pendulum moving, check for rows in `PCPS.CSV` and
`PCSW.CSV` and raw data in `wire_raw.log`. Stop with Ctrl+C. Check sequences,
resets and drop counters before starting a longer run in a new directory.
See the [capture guide](../../tools/README.md) for port selection or the
[Pi guide](../../Raspberry.Pi/README.md) for continuous recording.
