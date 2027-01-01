# Build and upload with Arduino IDE

Use Arduino IDE 2 to build, upload, and check live capture in Serial Monitor.
Add the GNSS receiver menu with one plain-text settings file. The build uses
the stock megaAVR core with UART buffer diagnostics disabled.

<a id="hardware-companion"></a>

## Before you start

Wire the [A.11 Carrier](../../Hardware/NanoEveryCarrier/A11/A11_Assembly.md)
or [breadboard](Wiring.md). The standard build needs a **16 MHz clock on D2/PA0 at
boot**. The A.11 Carrier already supplies this clock. Use a Micro-USB data cable.

1. In Arduino IDE 2, open **Boards Manager** and install **Arduino megaAVR
   Boards by Arduino**, version **1.8.8**.
2. [Download the project ZIP](https://github.com/flynnr2/Arduino.Nano.Every.TickTock/archive/refs/heads/main.zip)
   and extract the whole archive. You can also use an existing checkout.

<a id="compiling-entirely-in-the-ide-with-the-stock-core"></a>

## Add the GNSS receiver menu

Quit the IDE. In your [Arduino15 folder](https://support.arduino.cc/hc/en-us/articles/360018448279-Open-the-Arduino15-folder),
open `packages/arduino/hardware/megaavr/1.8.8`. Copy [boards.local.txt](boards.local.txt)
from the project into that folder beside `boards.txt`, or save the text below
as **`boards.local.txt`**. Back up any existing local file first. To add MAX-M8Q
to an existing six-choice menu, append just the last two lines. Arduino loads this file as a
[local board override](https://docs.arduino.cc/arduino-cli/platform-specification/#boardslocaltxt).

```text
nona4809.build.f_cpu=16000000L
nona4809.compiler.cpp.extra_flags=-mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once -DENABLE_BUFFER_DIAGNOSTICS=0 -DGNSS_TARGET={build.gnss_target}
nona4809.compiler.c.extra_flags=-mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once -DENABLE_BUFFER_DIAGNOSTICS=0
nona4809.compiler.c.elf.extra_flags=-Wl,--relax
menu.pendulum_gnss=GNSS receiver
nona4809.menu.pendulum_gnss.adafruit=Adafruit
nona4809.menu.pendulum_gnss.adafruit.build.gnss_target=5
nona4809.menu.pendulum_gnss.pps-only=PPS only
nona4809.menu.pendulum_gnss.pps-only.build.gnss_target=0
nona4809.menu.pendulum_gnss.neo-m8t=NEO-M8T
nona4809.menu.pendulum_gnss.neo-m8t.build.gnss_target=1
nona4809.menu.pendulum_gnss.neo-f10t=NEO-F10T
nona4809.menu.pendulum_gnss.neo-f10t.build.gnss_target=2
nona4809.menu.pendulum_gnss.max-m10s=MAX-M10S
nona4809.menu.pendulum_gnss.max-m10s.build.gnss_target=3
nona4809.menu.pendulum_gnss.zed-f9t=ZED-F9T
nona4809.menu.pendulum_gnss.zed-f9t.build.gnss_target=4
nona4809.menu.pendulum_gnss.max-m8q=MAX-M8Q
nona4809.menu.pendulum_gnss.max-m8q.build.gnss_target=6
```

<a id="internal-clock-and-other-custom-builds"></a>

If your bench setup has no external 16 MHz clock on D2/PA0, append
`-DUSE_EXTCLK_MAIN=0` to the `nona4809.compiler.cpp.extra_flags` line before
saving. This selects the Nano Every’s onboard oscillator. Reserve this
configuration for bench testing. The onboard oscillator lacks the accuracy and
stability needed for pendulum measurements. See the benchmarks in the
[project README](../../README.md).

## Build and upload

1. Reopen the IDE and open `Nano.Every/Nano.Every.ino` from the extracted
   project. In **Tools → Board**, select **Arduino Nano Every**. Under
   **Tools → Registers emulation**, select **None (ATMEGA4809)**.
2. In **Tools → GNSS receiver**, select the [entry for your wiring](#choose-a-build).
   If the menu or a new entry is missing, [reload the board data](#if-the-ide-cannot-build-or-upload).
   Click **Verify** and check that the build fits within the Nano Every’s
   49,152-byte program-storage limit.
3. For an existing instrument, [save the working build and settings](#restore-a-previous-ide-build) first.
   Select the Nano’s USB port, close Serial Monitor, and stop any recorder on
   that port. Click **Upload**.

## Choose a build

Choose **PPS only** when the Pi controls the receiver UART or the Nano
receives PPS alone. On the carrier, route the intended PPS source to A3.
For a Nano-controlled receiver, choose its matching target. The compiled
target selects the receiver profile and setup runs automatically at startup.

| GNSS receiver menu | Startup `gnss_target` | `get receiverProfile` value |
| ------------------ | --------------------- | --------------------------- |
| Adafruit           | `adafruit`            | `5`                         |
| PPS only           | `pps-only`            | `0`                         |
| NEO-M8T            | `neo-m8t`             | `1`                         |
| NEO-F10T           | `neo-f10t`            | `2`                         |
| MAX-M10S           | `max-m10s`            | `3`                         |
| ZED-F9T            | `zed-f9t`             | `4`                         |
| MAX-M8Q            | `max-m8q`             | `6`                         |

`get receiverProfile` reports the compiled ID. Firmware ignores receiver
profile selections saved by older builds and rejects `set receiverProfile`.
At startup the firmware uses a compatible saved timing mode and falls back to
navigation when the target does not support the saved mode.

For **MAX-M8Q**, confirm the module marking. Some M8 receivers report only
their firmware family. The Nano starts discovery at 9600 baud and uses
navigation mode. See
[receiver setup and source behavior](../Development/Firmware_Updates.md#receiver-and-source-behavior)
for other modes and source qualification.

## Check capture in Serial Monitor

1. Open **Serial Monitor** at **115200 baud** with **Newline**. Send
   `emit startup` to the Nano. In `build_id`, check `gnss_target` against the
   table above. Confirm the matching ID with `get receiverProfile`. An IDE
   build reports `git=unknown`. Keep the source ZIP or revision and
   `boards.local.txt` with your build record.
2. Send `get opticalBlockedHigh`. If needed, send `set opticalBlockedHigh 1`
   for a sensor that goes high when blocked, or `set opticalBlockedHigh 0`
   for one that goes low. The documented OPB912 wiring uses `1`. Wait for
   `STS,OK,set,...` after each change, which is saved immediately.
3. For **PPS only**, go to step 4. For a Nano-controlled GNSS installation,
   send `get receiverTimingMode` to check the active mode. For a new
   installation intended to use navigation, use `set receiverTimingMode 0` if
   needed. Leave `externalPpsQualified` at `0` until you have checked the
   connected external reference. Once the receiver is ready, send
   `reference status`. With GNSS selected, look for `src=gnss`, `cfg=4`,
   `err=0`, and `eligible=1`.
4. With valid PPS present and the pendulum moving, look for one `CPS` line
   per reference pulse and one `CSW` line per complete pendulum period. Let
   PPS acquire lock, then look for `2` in the third value after `CPS`, as in
   `CPS,<sequence>,<timestamp>,2,...`. This check also works with **PPS only**.

## Adjust diagnostic verbosity

In Serial Monitor, send `get verbosity` to read the current level. Use
`set verbosity 0` for **Quiet**, `set verbosity 1` for **Normal**, or
`set verbosity 2` for **Full**. For example, setting Quiet returns
`STS,OK,set,verbosity,0`.

Measurements, startup metadata, command replies, warnings, errors and
transition reports are available at every level. Normal and Full also
provide periodic reference and PPS snapshots where supported. The level
is held in RAM. A reset or power cycle restores Full.
[Diagnostic output by level](../Development/Config_Defines_Guide.md#runtime-diagnostic-verbosity)

## If the IDE cannot build or upload

- **GNSS menu missing or an undefined UART diagnostic symbol.** Check the
  exact filename `boards.local.txt`, core version **1.8.8**, and board
  selection. If a menu or entry is missing, select **Tools → Reload Board Data**.
  If that command is unavailable, quit and reopen the IDE. After reloading,
  recheck **Tools → Registers emulation** and select **None (ATMEGA4809)** if
  it changed. Then choose the GNSS receiver for your wiring. In verbose Verify
  output, look for `F_CPU=16000000L`, `-DENABLE_BUFFER_DIAGNOSTICS=0` and the
  numeric `-DGNSS_TARGET` for the chosen receiver.
- **Port missing or busy.** Check the data cable, USB permissions and whether a
  monitor or recorder owns the port.
- **Upload succeeds but the Nano is silent.** Check the D2 clock, board
  power and USB baud rate.

To return to the standard settings for other Nano Every sketches, restore
your previous `boards.local.txt` or remove this copy, then restart the IDE.
Save a copy before changing the core version.

<a id="upload-and-rollback"></a>

## Restore a previous IDE build

Before replacing a working IDE build, keep its source, core version, local
settings file, and receiver menu selection. Save its `emit startup` response
and inspect `get receiverProfile`, `get receiverTimingMode`,
`get externalPpsQualified`, and `get opticalBlockedHigh`. To restore the
previous build, reopen that source and repeat Verify and Upload with the
saved build settings. Read back the receiver and optical settings after upload.
