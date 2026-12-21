# Nano Every firmware quick start

Build and upload a production image, then make a short USB recording.
[Prefer Arduino IDE?](Nano_Every_Setup.md)

## Check the hardware

Follow the [Reviewed A.11 carrier guide](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md)
or [breadboard wiring](Wiring.md). The standard firmware needs a **16 MHz clock
on D2/PA0 at boot**. For a bare Nano, see the
[internal-clock bench build](../Development/Development_and_Validation.md#custom-arduino-cli-build).

Choose the target by how the receiver is wired.

- **Nano controls an Adafruit Ultimate GPS V3 or compatible PMTK receiver.**
  Use `adafruit`, the example below.
- **Pi controls the receiver UART, or the Nano receives PPS alone.** Use
  `pps-only`. On the carrier, route the intended PPS source to A3.
- **Nano controls another supported receiver.** Find its
  [target and saved profile](Nano_Every_Setup.md#choose-a-build).

## Build the firmware

Install [Git](https://git-scm.com/downloads), [Python 3.9+](https://www.python.org/downloads/)
and [Arduino CLI](https://docs.arduino.cc/arduino-cli/installation/). On Windows,
use `python` in place of `python3`. If you already cloned the project, start
in its root and skip the first two commands.

```sh
git clone https://github.com/flynnr2/Arduino.Nano.Every.TickTock.git
cd Arduino.Nano.Every.TickTock
arduino-cli core update-index
arduino-cli core install arduino:megaavr@1.8.8
python3 tools/build_nano.py --gnss-target adafruit --build-path build/nano-every
```

Replace `adafruit` with your chosen target. In `build/nano-every`, check that
`nano-build-manifest.json` has `status: succeeded` and the intended
`gnss_target`. Keep the manifest with `Nano.Every.ino.hex`.

## Upload the firmware

Uploading restarts the Nano and interrupts capture. For an existing instrument,
[save the current firmware and settings](../Development/Firmware_Updates.md#upload-and-rollback)
first. Close any serial monitor, recorder or other process using the port.

Connect the Nano with a Micro-USB data cable. Run `arduino-cli board list` and
replace `YOUR_PORT` with the Nano's port (for example, `/dev/ttyACM0` or `COM5`).

```sh
arduino-cli upload --fqbn arduino:megaavr:nona4809:mode=off --port YOUR_PORT --input-dir build/nano-every --verify --verbose Nano.Every
```

Check that verification succeeds. This command uploads the image from the build
directory. The IDE's Upload button compiles its own image.

## Check the Nano and make a trial recording

1. In Serial Monitor or another serial terminal, select **115200 baud** and
   **Newline**. Send `emit startup` and check `build_id` for the receiver target.
   For a wrapper build, also match the Git stamp, dirty flag and capabilities
   to the manifest.
2. Send `get opticalBlockedHigh` and check it against your sensor. The
   documented OPB912 wiring uses `1`. On `pps-only`, send
   `set opticalBlockedHigh 1` if needed and check for `STS,OK,set,...`.
   `reference status` reports `enabled=0,mode=legacy_pps` for this target.
   Continue to the recording below.
3. For the **Adafruit/OPB912** example, read `get receiverTimingMode`,
   `get receiverProfile` and `get externalPpsQualified`. Apply only the
   settings that differ, in the order below. Wait for `STS,OK,set,...` after
   each `set`, which saves immediately. Then send `reference restart`.

   ```text
   set receiverTimingMode 0
   set receiverProfile 5
   set opticalBlockedHigh 1
   set externalPpsQualified 0
   reference restart
   ```

   For another managed receiver, use `set receiverProfile N` with its
   [matching profile number](Nano_Every_Setup.md#choose-a-build). After the
   receiver is ready, check `reference status`. For the Adafruit example look
   for `src=gnss`, `cfg=4`, `err=0`, `eligible=1` and `pps_health=1`.
   The `pps` field reaches `2` (locked) after acquisition. See
   [reference status and UTC checks](../Development/Firmware_Updates.md#reference-status-interpretation)
   for commissioning.
4. Close the serial terminal and follow the
   [USB recorder quick start](../../tools/README.md#quick-start). With PPS
   present and the pendulum moving, check for rows in `PCPS.CSV` (PPS) and
   `PCSW.CSV` (complete periods). A fresh USB connection can reset the Nano.
   Let it regain lock, then confirm `pps_state_before=2` in PPS rows and check
   sequence continuity and drop counters. For continuous recording, see the
   [Raspberry Pi setup](../Raspberry.Pi/README.md).
