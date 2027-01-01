# Nano Every firmware quick start

Build and upload the firmware with the stock Arduino core, then make a short
USB recording.
[Prefer Arduino IDE?](Nano_Every_Setup.md)

## Check the hardware

Follow the [A.11 Carrier guide](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md)
or [breadboard wiring](Wiring.md). The standard firmware needs an **external
16 MHz clock on D2/PA0 at boot**. The A.11 Carrier already supplies this clock.

If your bench setup has no external 16 MHz clock on D2/PA0, follow the
[custom Arduino CLI build](../Development/Development_and_Validation.md#custom-arduino-cli-build)
and use `-DUSE_EXTCLK_MAIN=0` to select the Nano Every’s onboard oscillator.
Reserve this configuration for bench testing. The onboard oscillator lacks the
accuracy and stability needed for pendulum measurements. See the benchmarks in
the [project README](../../README.md).

Choose the target by how the receiver is wired.

- **Nano controls an Adafruit Ultimate GPS V3 or compatible PMTK receiver.**
  Use `adafruit`, the example below.
- **Pi controls the receiver UART, or the Nano receives PPS alone.** Use
  `pps-only`. On the carrier, route the intended PPS source to A3.
- **Nano controls another supported receiver.** Find its
  [build target](Nano_Every_Setup.md#choose-a-build).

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
python3 tools/build_nano.py --gnss-target adafruit --no-buffer-diagnostics --build-path build/nano-every
```

Replace `adafruit` with your chosen target. In `build/nano-every`, check that
`nano-build-manifest.json` has `status: succeeded` and the intended
`gnss_target`. Keep the manifest with `Nano.Every.ino.hex`. This target selects
the receiver profile used at startup.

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
   **Newline**. Send `emit startup` and match the Git stamp, dirty flag,
   receiver target, and capabilities in `build_id` to the manifest.
2. In the same terminal, follow steps 2–4 of the
   [live capture checks](Nano_Every_Setup.md#check-capture-in-serial-monitor).
   Then close it and follow the
   [USB recorder quick start](../../tools/README.md#quick-start). With PPS
   present and the pendulum moving, check for rows in `PCPS.CSV` (PPS) and
   `PCSW.CSV` (complete periods). A fresh USB connection can reset the Nano.
   Let it regain lock, then confirm `pps_state_before=2` in PPS rows and check
   sequence continuity and drop counters. For continuous recording, see the
   [Pi recording checklist](../Raspberry.Pi/SETUP_CHECKLIST.md).

For a quieter serial console, send `set verbosity 0`. Capture records and
transition reports still appear. The Nano starts in Full (`2`) on each boot,
including after a USB connection that resets it.
[Verbosity commands and levels](Nano_Every_Setup.md#adjust-diagnostic-verbosity)
