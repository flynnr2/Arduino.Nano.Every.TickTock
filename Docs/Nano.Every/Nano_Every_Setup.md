# Nano Every setup, builds and flashing

Use the [quick start](Nano_Every_Quick_Start.md) for a first build and recording.
Use this guide for Arduino IDE, alternate builds, upload and rollback.

## Hardware companion

- **Reviewed A.11 carrier** — The [assembly and commissioning guide](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md)
  covers power, connectors, shunts and first power-up.
- **Discrete breadboard** — [wiring and firmware selection](Wiring.md). Select
  `pps-only` for the wiring in which the Pi owns the GNSS UART.

Record the board revision, clock, receiver, optical polarity, shunts, firmware
identity and saved settings. Use the [firmware acceptance checklist](../Development/Firmware_Updates.md#board-acceptance-on-arrival)
after the assembly guide's electrical checks.

## Get the source

[Clone the full repository and install the board package](Nano_Every_Quick_Start.md#3-clone-and-install-the-board-package).
The sketch uses `Nano.Every/src` and the wrapper uses Git to identify the build.
Before compiling, record `git rev-parse HEAD` and `git status --short`.

## Prerequisites and libraries

| Item                                  | Required for                                | Installation / check                                                                       |
| ------------------------------------- | ------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Git                                   | Source and wrapper build identity           | [Git installer](https://git-scm.com/downloads); `git --version`                            |
| Python 3.9+ (3.11+ recommended)       | Build wrapper                               | [Python installer](https://www.python.org/downloads/); `python3 --version`                 |
| Arduino CLI                           | Supported production compile and upload     | [Installation](https://docs.arduino.cc/arduino-cli/installation/); `arduino-cli version`   |
| Arduino megaAVR Boards **1.8.8**      | Nano Every core, EEPROM, compiler, uploader | `arduino-cli core install arduino:megaavr@1.8.8`; `arduino-cli core list`                  |
| Arduino IDE 2                         | Optional editor and Serial Monitor          | [Arduino software](https://www.arduino.cc/en/software/)                                    |
| `pyserial`                            | Optional laptop capture; not firmware build | Install in a virtual environment as shown in the quick start                               |

Install **Arduino megaAVR Boards**, which includes Arduino, EEPROM, the AVR
compiler and upload tools. GPS support is built into this project. The wrapper
checks and instruments the UART files from core 1.8.8. Record the CLI version
used for a firmware installation. On Windows use `python` for `python3`.

## Arduino IDE and board options

In IDE 2, open **Tools → Board → Boards Manager**, search for **megaAVR**, and
install **Arduino megaAVR Boards by Arduino, version 1.8.8**. The
[Arduino Boards Manager instructions](https://support.arduino.cc/hc/en-us/articles/360016119519-Add-boards-to-Arduino-IDE)
explain package/version selection. Open `Nano.Every/Nano.Every.ino` in place and
select:

- **Board:** Arduino Nano Every.
- **Registers emulation:** **None (ATMEGA4809)**. Leave ATMEGA328 emulation off.
- **Port:** the intended Nano's USB port.

The CLI wrapper selects `arduino:megaavr:nona4809:mode=off` and
`build.f_cpu=16000000L`. The bare FQBN defaults to ATMEGA328 emulation on.
Stock core 1.8.8 builds at 16 MHz. Firmware selects the external D2 clock at
startup when `USE_EXTCLK_MAIN=1`.

### Build in Arduino IDE with the receiver menu

Install **Arduino megaAVR Boards 1.8.8** as above. Find **Sketchbook location**
in Arduino IDE Settings, then run this command from the repository root, with
the actual sketchbook path:

```sh
python3 tools/install_nano_ide.py --sketchbook "/path/to/Arduino"
```

The installer adds **Pendulum Nano Every** to that sketchbook's hardware
platforms. It copies and checks the pinned core and adds the UART diagnostics
used by the production build. Use `--dry-run` to see the destination. After a
project/toolchain update, run it with `--replace` to refresh an existing
project installation.

Restart the IDE, open `Nano.Every/Nano.Every.ino`, and select **Pendulum Nano
Every** in the board picker. In **Tools → GNSS receiver**, choose **Adafruit**,
**PPS only**, **NEO-M8T**, **NEO-F10T**, **MAX-M10S** or **ZED-F9T**. The board
definition sets native registers and 16 MHz and enables every-event traces,
stack watermark and buffer diagnostics. Use **Verify** to build and check
the size. For an intentional firmware installation, select the intended port
and follow the [upload and rollback guidance](#upload-and-rollback).

The IDE build reports its GNSS target at startup. Use the CLI wrapper for an
automatically stamped Git revision and manifest. If the IDE and CLI use different
Arduino data directories, pass the IDE's Arduino CLI YAML to the installer with
`--config-file`.

### Compiling entirely in the IDE with the stock core

This is a **custom build with buffer diagnostics disabled**. Ordinary Verify
or Upload with unmodified default settings fails to link because the default
firmware requires the wrapper-generated diagnostic UART core. To keep the
production diagnostics, use the wrapper instead.

For a stock-core IDE build, use Arduino's
[platform.local.txt override mechanism](https://docs.arduino.cc/arduino-cli/platform-specification/#platformlocaltxt):

1. Enable verbose compilation in IDE preferences. Locate the selected megaAVR
   **1.8.8 platform directory** in the output. It contains `platform.txt` and
   `boards.txt`. Check that you have selected Nano Every as above.
2. With the IDE closed, create `platform.local.txt` alongside `platform.txt`,
   containing the four properties below. Preserve any existing local overrides
   before changing them; do not edit `platform.txt` itself.
3. Restart the IDE, select the board options above and Verify. Check the verbose
   command lines contain these flags, `F_CPU=16000000L` and no
   `AVR_NANO_4809_328MODE` definition. Check both flash and SRAM fit.
4. Upload using the ordinary IDE Upload button only if this custom build is
   the intended image. Record the source revision, local properties and resulting
   binary. Direct IDE builds do not automatically receive a Git identity stamp.
5. Restore/remove your local override file when finished and restart the IDE.
   These platform properties affect other builds using this installed core and
   may be lost when the package is replaced.

```text
build.f_cpu=16000000L
compiler.cpp.extra_flags=-Os -ffunction-sections -fdata-sections -flto -mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once -DENABLE_BUFFER_DIAGNOSTICS=0
compiler.c.extra_flags=-Os -ffunction-sections -fdata-sections -flto -mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once -DENABLE_BUFFER_DIAGNOSTICS=0
compiler.c.elf.extra_flags=-Wl,--gc-sections -Wl,--relax -flto
```

This uses the Adafruit source default and retains latency, UTC association
and stack watermark. The stock core omits `BUF` reports, and missing UART
integrity counters prevent fast reporting recovery. Identity reports unknown unless you separately inject
`GIT_SHA` and `BUILD_DIRTY`; use the wrapper for reproducible identity stamping.
The equivalent stock-core CLI compile is documented in the
[development guide](../Development/Development_and_Validation.md#custom-arduino-cli-build).

## Choose a build

**Every build profile and receiver target sends PPS and swing measurements
over USB**, including `capture-only` and `pps-only`.

- `CSW` carries the optical timestamps for each completed pendulum period
  (two swings).
- `CPS` carries the PPS timestamp, sequence, reference state, holdover age and
  drop count. `production` adds three raw timer fields. `spike-only` and
  `capture-only` use the [compact PPS format](../Development/Protocol_Wire_Contract.md#pps-records).

The table compares the extra **capture latency diagnostics**. Capture latency
is the delay, in timer ticks, from a hardware edge capture to the firmware’s
timer read. When enabled, `LTS` reports the edge count, latest, minimum and
maximum delay, and spike count since the previous report. It gives those
statistics separately for optical tick, optical tock and PPS. `LT` reports
the delay for an individual edge.

| Wrapper profile | Latency summary (`LTS`) | Per-edge latency trace (`LT`)        |
| --------------- | ----------------------- | ------------------------------------ |
| `production`    | Every 5 seconds         | Each retained optical or PPS edge    |
| `spike-only`    | Every 5 seconds         | Retained edges at or above threshold |
| `capture-only`  | Off                     | Off                                  |

The wrapper also accepts `latency-trace` as an alias for `production`.

Compile from the repository root, keeping each build in its own directory:

```sh
python3 tools/build_nano.py --gnss-target adafruit --build-path build/nano-every/production
python3 tools/build_nano.py --profile spike-only --build-path build/nano-every/spike-only
python3 tools/build_nano.py --profile capture-only --build-path build/nano-every/capture-only
```

The build profile controls telemetry. Select the compiled receiver with
`--gnss-target`. Adafruit is the default. Each target has the same production
trace and diagnostics defaults.

| CLI target | IDE selection | Required receiverProfile |
| ---------- | ------------- | ------------------------ |
| `adafruit` | Adafruit      | 5                        |
| `pps-only` | PPS only      | Ignored                  |
| `neo-m8t`  | NEO-M8T       | 1                        |
| `neo-f10t` | NEO-F10T      | 2                        |
| `max-m10s` | MAX-M10S      | 3                        |
| `zed-f9t`  | ZED-F9T       | 4                        |

For example, build the F10T image with:

```sh
python3 tools/build_nano.py --gnss-target neo-f10t --build-path build/nano-every/neo-f10t
```

All GNSS targets share RMC recovery and UTC labels, with their own receiver
configuration and validity checks. Select the matching saved profile to enable
the receiver, or use profile 0 to leave it unconfigured. An incompatible
saved profile leaves GNSS ineligible and preserves other settings. External
PPS remains available through the qualified selector on GNSS builds.

**PPS only** validates the physical PPS input and disciplines frequency without
receiver UART, receiver UTC labels or D3 source qualification. Select it for the
Pi-owned breadboard GNSS UART or another known PPS source. On a carrier, follow
its hardware guide to route the intended PPS signal to A3.
See the [diagnostic inventory](../Development/Config_Defines_Guide.md#diagnostic-inventory-by-build-profile)
and the [persistent settings](../Development/Firmware_Updates.md#persistent-settings).

The wrapper generates a hash-checked core copy beside each output directory,
stamps source identity and retains the exact compile command in the manifest.
Use `--dry-run` to inspect a plan without compiling. Build directories must be
disposable and, inside the repository, Git-ignored; the supplied `build/` paths
meet that requirement. Static SRAM remainder is not measured stack headroom.

The wrapper supports `--no-buffer-diagnostics` and `--no-stack-canary` for
specialized builds. PPS UTC association is included on every GNSS target.
Use `--pps-utc-window-ms MIN MAX` to set a measured RMC start-lag window.
The provisional **40–850 ms** default comes from the 38400-baud Adafruit
setup. Verify the arrival window on the receiver, baud and mode in use. Consult the development and configuration guides for
retained forensic options and their flash requirements.

### Internal-clock and other custom builds

For a bare Nano with no driven D2 clock, set **`USE_EXTCLK_MAIN=0` at compile
time**. Keep the selected core clock and `MAIN_CLOCK_HZ` equal to `F_CPU`.
This supports bench operation; it does not provide the external TCXO's stability.

The wrapper has no general extra-flags option. For a custom build, use the
stock-core CLI recipe in the development guide (adding `-DUSE_EXTCLK_MAIN=0`
to its C++ flags), or add that definition to the IDE C++ property above.
Preserve the compiler/linker options and document the custom identity. Never
load the external-clock build onto an unclocked board expecting it to fall back.

Historical Uno UART builds additionally need `ENABLE_GNSS_CONTROL=0` and the
documented `Serial1` transport overrides. Normal firmware reserves `Serial1`
for GNSS; do not connect another transmitter or Pi-owned UART to it.

## Upload and rollback

Before updating an existing instrument, save `emit startup`, `reference status`
and the current `get` values through a serial terminal. Retain the previous
known-good HEX, manifest and receiver settings for rollback. Compilation and
successful upload do not establish that EEPROM values match the desired recipe.
Opening USB, uploading or power cycling can interrupt capture; record the
maintenance boundary and start a new recording afterwards.

1. Complete the hardware guide's power/clock checks and connect the Nano using
   a USB data cable. Identify it with `arduino-cli board list`.
2. Close every other process using its port. If a Pi normally owns USB, stop
   its acquisition through the Pi operating procedure before updating it.
3. Upload the selected output directory. For example, replace `YOUR_PORT`:

```sh
arduino-cli upload --fqbn arduino:megaavr:nona4809:mode=off --port YOUR_PORT --input-dir build/nano-every/production --verify --verbose Nano.Every
```

CLI upload **does not compile**. Match the directory to the successful manifest
you reviewed. For an exact saved image, use `--input-file /absolute/path/to/image.hex`
in place of `--input-dir ...`. Use normal Upload, not Burn Bootloader, for this
procedure. Keep the verbose verification log with the installation record.

After upload, reconnect at **115200 baud** and request `emit startup`. Match
`build_id` to the manifest, read back saved settings and check `reference status`.
For the Adafruit recipe use the quick start's ordered setup commands. A successful
`set` is durable immediately; there is no separate save step. Avoid routine
`reset defaults`, which overwrites the saved configuration.

To roll back, upload the retained known-good HEX, verify its startup identity
and inspect settings again. Receiver RAM/baud configuration and EEPROM schema
compatibility can also affect recovery; loading an older image alone is not
proof of restoration. Follow the [EEPROM recovery contract](../Development/Firmware_Updates.md#eeprom-layout-and-recovery).

## Troubleshooting and validation

| Symptom                              | Check                                                                                                        |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| Missing Arduino/AVR/EEPROM headers   | Install/select megaAVR 1.8.8 and Nano Every, not AVR Boards or classic Nano                                  |
| Undefined UART diagnostic symbol     | Build with the wrapper overlay, or explicitly disable buffer diagnostics for a stock-core build              |
| Core hash or version rejected        | Restore the stock megaAVR 1.8.8 package; remove unintended local core edits before regenerating the overlay  |
| Missing source header                | Clone the complete repository and open the original sketch directory                                         |
| Program too large                    | Preserve both C/C++ outlining flags and linker relaxation; remove unsupported custom diagnostic combinations |
| No port / cannot open port           | Check data cable, OS USB/serial permissions and whether another program owns the device                      |
| Upload succeeds, application silent  | Check the external 16 MHz D2 clock, power, selected image and USB baud                                       |
| GNSS never eligible                  | Inspect saved receiver profile (0 means none), mode, source selectors, UART wiring and receiver validity     |
| PPS present, no optical periods      | Check sensor alignment, polarity, conditioning and complete pendulum cycles                                  |

Run the [documented software checks](../Development/Development_and_Validation.md#nano-board-build)
for custom timing/toolchain changes. The reconstruction checker verifies linked
capture instructions; physical capture, load, continuity and stack-margin checks
remain separate. A short healthy trial recording is the final startup check,
followed by the assembly and firmware acceptance procedures for a new instrument.
