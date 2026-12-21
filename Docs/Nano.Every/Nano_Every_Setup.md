# Build and upload with Arduino IDE

Use Arduino IDE 2 to select a receiver, build and upload. For a production
image with a stamped Git revision and build manifest, use the
[CLI quick start](Nano_Every_Quick_Start.md).

<a id="hardware-companion"></a>

## Before you start

Wire the [Reviewed A.11 carrier](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md)
or [breadboard](Wiring.md). The standard build requires a **16 MHz clock on
D2/PA0 at boot**. Use a Micro-USB data cable.

Install [Arduino IDE 2](https://www.arduino.cc/en/software/), [Git](https://git-scm.com/downloads),
[Python 3.9+](https://www.python.org/downloads/) and
[Arduino CLI](https://docs.arduino.cc/arduino-cli/installation/). The one-time
installer calls `arduino-cli` on your PATH to find the board package. After
registration, you can build and upload from the IDE. On Windows, use `python`
in place of `python3`.

## Install the Pendulum Nano Every board

1. In IDE 2, open **Boards Manager** and install **Arduino megaAVR Boards by
   Arduino**, version **1.8.8**.
2. Clone the complete repository and open a terminal at its root.

   ```sh
   git clone https://github.com/flynnr2/Arduino.Nano.Every.TickTock.git
   cd Arduino.Nano.Every.TickTock
   ```

3. Find **Sketchbook location** in IDE Settings. Run the installer with that
   location, then restart the IDE.

   ```sh
   python3 tools/install_nano_ide.py --sketchbook "/path/to/Arduino"
   ```

## Build and upload

1. Open `Nano.Every/Nano.Every.ino` from the checkout. Select **Pendulum Nano
   Every** in the board picker. In **Tools → GNSS receiver**, choose the
   [entry for your wiring](#choose-a-build).
2. Click **Verify** and check that the build fits. On an existing instrument,
   [prepare for rollback](../Development/Firmware_Updates.md#upload-and-rollback)
   before uploading.
3. Select the Nano's USB port, close Serial Monitor and stop any recorder using
   that port. Click **Upload** and wait for it to finish.
4. [Check the Nano and make a trial recording](Nano_Every_Quick_Start.md#check-the-nano-and-make-a-trial-recording).
   Check the receiver target in `build_id`. Expect `git=unknown` with a standard
   IDE build. Keep a record of the source revision for that installation.

## Choose a build

Choose **PPS only** if the Pi controls the GNSS UART or the Nano receives only
PPS. The Nano uses the pulse to discipline frequency. On a carrier, route the
intended signal to A3. For a Nano-controlled receiver, match the saved
`receiverProfile` to the compiled target.

| IDE selection | CLI target | Saved `receiverProfile` |
| ------------- | ---------- | ----------------------- |
| Adafruit      | `adafruit` | 5                       |
| PPS only      | `pps-only` | Ignored                 |
| NEO-M8T       | `neo-m8t`  | 1                       |
| NEO-F10T      | `neo-f10t` | 2                       |
| MAX-M10S      | `max-m10s` | 3                       |
| ZED-F9T       | `zed-f9t`  | 4                       |

Profile 0 leaves a managed receiver unconfigured. An incompatible profile
leaves GNSS ineligible. See [receiver setup and source behavior](../Development/Firmware_Updates.md#receiver-and-source-behavior)
for other modes and source qualification.

## If the IDE cannot build or upload

- **Board missing or UART diagnostic symbol undefined.** Install the board and
  select **Pendulum Nano Every**. The installer copies the pinned core and adds
  the required UART diagnostics. The stock board uses a separate custom recipe.
- **Core not found or rejected.** Check that megaAVR 1.8.8 is installed and
  unmodified. If the IDE uses a different Arduino data directory, pass its
  Arduino CLI YAML with `--config-file`. Use `--dry-run` to see the installation
  plan or `--replace` to refresh an existing Pendulum board installation.
- **Port missing or busy.** Check the data cable, USB permissions and whether a
  monitor or recorder owns the port.
- **Upload succeeds but the Nano is silent.** Check the 16 MHz input at D2,
  power and the USB baud rate. For sensor or receiver checks, use the
  [commissioning checklist](../Development/Firmware_Updates.md#board-acceptance-on-arrival).

<a id="upload-and-rollback"></a>
<a id="compiling-entirely-in-the-ide-with-the-stock-core"></a>
<a id="internal-clock-and-other-custom-builds"></a>

## Firmware updates and custom builds

- [Updating an instrument and uploading a saved HEX](../Development/Firmware_Updates.md#upload-and-rollback)
- [Stock-core IDE build](../Development/Development_and_Validation.md#compiling-entirely-in-the-ide-with-the-stock-core)
- [Internal-clock bench build and other custom builds](../Development/Development_and_Validation.md#custom-arduino-cli-build)
- [Wrapper build profiles and diagnostics](../Development/Development_and_Validation.md#wrapper-build-profiles)
