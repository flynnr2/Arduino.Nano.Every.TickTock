# Nano Every setup, builds and flashing

Use the [quick start](Nano_Every_Quick_Start.md) for the current production
recipe. This guide covers prerequisites, Arduino IDE choices, alternative
builds, hardware configuration and loading an identified binary. Detailed
settings remain in the [configuration reference](../Development/Config_Defines_Guide.md) and
[firmware settings guide](../Development/Firmware_Updates.md).

## Hardware companion

Select the hardware instructions by **PCB revision and assembly edition**.
The firmware guide owns software setup; the assembly guide owns connectors,
shunts, power, voltage limits and physical acceptance.

- **Reviewed A.11:** use the [illustrated assembly guide](../../Hardware/NanoEveryCarrier/A11/Reviewed/output/pdf/NanoEveryCarrier-Assembly-Guide-A11.pdf)
  and [commissioning notes](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md) for the 18 November 2026
  Reviewed board and schematic. Find the editable design and matching
  fabrication files in the [hardware index](../../Hardware/NanoEveryCarrier/README.md#nano-every-carrier-a11-reviewed).
- **A.9:** use the [hardware index](../../Hardware/README.md) and its assembly guide.
  The [A.9 quick start](../../Hardware/NanoEveryCarrier/A9/Quick_Start_A9.md) describes that revision's hardware;
  use this firmware guide for current compilation and receiver setup.
- **Discrete breadboard:** the [wiring guide](Wiring.md) describes a separate
  arrangement, including a Pi-owned GNSS UART. Check that UART ownership against
  the firmware build before connecting it.

For normal A.11 GNSS operation, follow its assembly guide's shunt schedule:
JP12 selects GNSS and JP13 leaves the source-mode input high. For external PPS,
both source selectors change together. J4 plug insertion alone does not select
external PPS on A.11. A.11 uses Nano Micro-USB power; A.9's J6/VIN instructions
do not apply. Verify the 16 MHz clock, actual receiver supply and USB load budget
before running the normal firmware. Do not copy jumper settings across revisions.

Record the board/assembly revision, receiver identity, optical polarity,
clock source/frequency, jumper state, firmware identity and saved settings.
The firmware [board acceptance checklist](../Development/Firmware_Updates.md#board-acceptance-on-arrival)
complements the assembly guide's electrical and mechanical checks.

## Get the source

Follow the [quick start](Nano_Every_Quick_Start.md#3-clone-and-install-the-board-package)
to clone the production repository and install the board package.

Clone the whole repository: the small `.ino` file depends on the complete
`Nano.Every/src` directory and the build tools. A ZIP download lacks the Git
identity required by the wrapper; use Git for the supported build path.
Choose the intended release/commit before building, record `git rev-parse HEAD`
and inspect `git status --short`. A revision must include the guide and wrapper
being followed; a hosted older snapshot may have different defaults.

## Prerequisites and libraries

| Item                                  | Required for                                | Installation / check                                                                       |
| ------------------------------------- | ------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Git                                   | Source and wrapper build identity           | [Git installer](https://git-scm.com/downloads); `git --version`                            |
| Python 3.9+ (3.11+ recommended)       | Build wrapper                               | [Python installer](https://www.python.org/downloads/); `python3 --version`                 |
| Arduino CLI                           | Supported production compile and upload     | [Installation](https://docs.arduino.cc/arduino-cli/installation/); `arduino-cli version`   |
| Arduino megaAVR Boards **1.8.8**      | Nano Every core, EEPROM, compiler, uploader | `arduino-cli core install arduino:megaavr@1.8.8`; `arduino-cli core list`                  |
| Arduino IDE 2                         | Optional editor and Serial Monitor          | [Arduino software](https://www.arduino.cc/en/software/)                                    |
| `pyserial`                            | Optional laptop capture; not firmware build | Install in a virtual environment as shown in the quick start                               |

There are **no additional Arduino libraries to install**. Arduino/EEPROM and AVR
headers come with the board package; GPS support is project-local code, not the
Adafruit GPS Library Manager package. Pi sensor/display packages, NumPy, Node
and the complete test environment are not prerequisites for compiling the Nano.

Core installation downloads its own AVR GCC and upload tools. Do not substitute
the similarly named **Arduino AVR Boards** package: Nano Every needs
**Arduino megaAVR Boards**. No third-party board-manager URL is needed.

The core is pinned because the wrapper verifies and instruments its UART files.
The earlier investigations used CLI 1.4.1; this documentation was also checked
with CLI 1.5.1. Record the CLI version used rather than assuming a future version
has been tested. On Windows use `python` for `python3`; all normal wrapper and
upload commands can be entered on one line in PowerShell.

## Arduino IDE and board options

In IDE 2, open **Tools → Board → Boards Manager**, search for **megaAVR**, and
install **Arduino megaAVR Boards by Arduino, version 1.8.8**. The
[Arduino Boards Manager instructions](https://support.arduino.cc/hc/en-us/articles/360016119519-Add-boards-to-Arduino-IDE)
explain package/version selection. Open `Nano.Every/Nano.Every.ino` in place and
select:

- **Board:** Arduino Nano Every.
- **Registers emulation:** **None (ATMEGA4809)**. Leave ATMEGA328 emulation off.
- **Port:** the intended Nano's USB port.

We keep emulation off to avoid legacy register aliases conflicting with native
ATmega4809 access; earlier firmware used `PORTB.PIN0CTRL` directly. This currently
saves no memory: production builds at `7d596cf` were byte-identical with emulation
on or off, using **48,966 flash bytes** and **3,225 static SRAM bytes** each.

These options exist in the CLI too. The wrapper explicitly selects
`arduino:megaavr:nona4809:mode=off` and sets `build.f_cpu=16000000L`.
With core 1.8.8, the bare
FQBN defaults to **ATMEGA328 emulation on**, so do not rely on that shorthand
for the intended configuration. Stock core 1.8.8 builds Nano Every at 16 MHz
and has no Clock menu. Portable commands therefore omit a `clock` FQBN option.
The [optional customization below](#optional-ide-clock-menu) adds that menu for
users who want it. Application code
subsequently switches to the external 16 MHz D2 clock when `USE_EXTCLK_MAIN=1`.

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

An installation made through IDE Board Manager is visible to CLI when both
use the same Arduino data directory. If CLI uses a different configuration,
point the installer at the IDE's Arduino CLI YAML with `--config-file`.
The IDE build reports its GNSS target in startup status. Use the CLI wrapper
when you also need an automatically stamped Git revision and build manifest.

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
[development guide](../Development/Development_and_Validation.md#nano-board-build).

### Optional IDE Clock menu

The development Mac has a local addition to `boards.txt` that exposes **Clock →
16MHz / 20MHz**. This is optional: a fresh Arduino megaAVR 1.8.8 installation
already builds Nano Every at 16 MHz. You do not need this menu to build or upload
the pendulum firmware, and adding it does not supply the compiler settings or
diagnostic core described above.

To reproduce the menu, use Arduino's
[boards.local.txt override mechanism](https://docs.arduino.cc/arduino-cli/platform-specification/#boardslocaltxt)
instead of editing the supplied `boards.txt`:

1. Find the installed **megaAVR 1.8.8 platform directory** in verbose compilation
   output, as described above. If your IDE already offers the Clock menu, the
   customization is already present and you can keep it.
2. Close the IDE. Create `boards.local.txt` alongside `boards.txt` with the
   settings below. If a local override file already exists, preserve its contents
   and add only the missing settings.
3. Restart the IDE, select **Arduino Nano Every**, **Registers emulation → None
   (ATMEGA4809)** and **Clock → 16MHz** for this project. Verify that the verbose
   compiler command contains `F_CPU=16000000L`.
4. Keep a copy of the override outside the installed package directory; package
   removal or replacement may remove local files. Recheck it after a core update.

```text
menu.clock=Clock
nona4809.menu.clock.16internal=16MHz
nona4809.menu.clock.16internal.build.f_cpu=16000000L
nona4809.menu.clock.16internal.bootloader.OSCCFG=0x01
nona4809.menu.clock.20internal=20MHz
nona4809.menu.clock.20internal.build.f_cpu=20000000L
nona4809.menu.clock.20internal.bootloader.OSCCFG=0x02
```

These entries change both the build frequency and the oscillator fuse used by
the core's Upload recipe. **Use 16MHz for the normal pendulum build and its
16 MHz external TCXO.** The 20MHz entry reproduces the local IDE customization;
it is not a validated configuration for this instrument. The menu does not
select the external D2 clock: that remains the firmware's `USE_EXTCLK_MAIN`
setting. Selecting the menu cannot make a 16 MHz external source run at 20 MHz.

With this override installed, CLI also recognizes `clock=16internal` or
`clock=20internal` as board options. Those options are absent on a stock core.
The repository wrapper keeps `mode=off` and the explicit 16 MHz build property
so it works with either installation.

## Choose a build

| Wrapper profile | Optical tick, optical tock and PPS latency output  |
| --------------- | -------------------------------------------------- |
| `production`    | 5 s summaries and every retained event             |
| `spike-only`    | 5 s summaries and events at or above the threshold |
| `capture-only`  | Latency trace and summary disabled                 |

The wrapper also accepts `latency-trace` as an alias for `production`.
Every-event builds retain the eight-field PPS record. The two reduced-output
profiles use the compact PPS record, which requires a recorder with
[`canonical_pps_v2` support](../Development/Protocol_Wire_Contract.md#pps-records).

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

**PPS only** uses the physical PPS input with interval validation and frequency
discipline. It needs no receiver UART configuration and produces no receiver
UTC labels. In this target, the physical signal drives qualification without
the GNSS/external source selector checks. Use it with a known PPS source.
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
