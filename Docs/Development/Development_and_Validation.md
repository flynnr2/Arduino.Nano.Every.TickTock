# Development setup and validation

Run these commands from the repository root. Use changed-path validation for
routine changes and full validation for releases and cross-component changes.

## Choose the environment

Full host validation requires Python 3.11 or newer, a C++11 compiler named
`c++`, and Node. Use Python 3.13 and Node 24 to match CI. For Nano compilation,
also install the [Arduino toolchain](#nano-board-build).

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test,seismic]' -e 'Raspberry.Pi[test]' 'Pillow>=10,<13'
```

For analysis or laptop capture, Python 3.9 or newer is sufficient. Install
`'.[test]'` for analysis tests. In Windows PowerShell, use `python` to create
the virtual environment and `.\.venv\Scripts\Activate.ps1` to activate it.
Full host validation uses POSIX process and socket facilities.

Pillow enables OLED tests and the seismic extra enables waveform tests. Supply
`GPSD_BIN` or put `gpsd` on `PATH` for the daemon integration test. The
historical baseline requires `PPS_67DAYS_DIR`. Local sockets and temporary
`/var/tmp` staging need permission. Check the skip summary before reporting
coverage. Record the interpreter, dependencies and toolchain for repeatable runs.

## Automated validation

```sh
python scripts/validation.py --plan
python scripts/validation.py
python scripts/validation.py --full
```

- The default compares against the merge base of `origin/main` and includes
  staged, unstaged and non-ignored untracked paths. Fetch first if you need a
  fresh base. Use `--base REF` to change it or `--head REF` to select checks
  from committed paths only. Tests run in the current checkout. Unknown source
  paths and shared tooling changes select the full suite.
- `--full` runs maintained Python and browser tests, the documentation audits,
  and nine Nano builds. The Nano driver runs the reconstruction sweep and
  pinned-core UART harness and checks the linked capture code in each build.
- Add `--only python`, `--only dashboard`, `--only docs` or `--only nano`
  for one type of check. Standalone Python validation runs the UART test if
  the pinned core is available. Split CI passes `--defer-board-host` when its
  Nano job owns that check.
- On macOS, `--components pi-platform --only macos` checks the backup schedule
  contract. The installed Pi package smoke builds wheels offline and checks
  replay, redaction and dashboard assets in a fresh environment.

The [GitHub workflow](../../.github/workflows/validation.yml) tests the exact push
range or the PR merge candidate. Scheduled and manual runs select all checks.
Normal CI uses Python 3.13. The manual compatibility option adds 3.11 and 3.14.
CI requires real gpsd when the selected tests include it, and runs the macOS job
for platform changes and full runs. The final gate checks every selected job.

Build and test reports are available in CI artifacts. Local board validation
writes `build/validation/` and `build/nano-every/TARGET-PROFILE/`.

## Fresh-checkout analysis example

With the analysis package installed, generate a report from the
[checked-in synthetic capture](../../examples/README.md).

```sh
python -m pendulum_analysis.suite examples/synthetic --out analysis_test/synthetic
```

Open `analysis_test/synthetic/report.html` and check for `"complete": true`
in `summary.json`. The sample exercises report generation. Use real recordings
for stability and physical acceptance checks. Use a fresh output directory when
changing inputs or settings. For options, see the
[analysis guide](../Analysis/Clock_Swing_Analysis.md).

## Existing test entry points

Run a subsystem and its declared consumers with `--components NAME`. The
[component registry](../../scripts/components.py) lists the available groups.

- `firmware-host` exercises compiled Nano logic on the host.
- `firmware` adds wire, metrology and Pi consumer checks and all Nano builds.
- `capture` covers laptop capture, wire schemas and downstream compatibility.
- `analysis` covers current analysis, pooled reports, browser behaviour and
  Pi consumers. `offline-report` targets offline reports and their controls.
- `historical-analysis` covers retained CLI and numerical regressions.
- `pi` runs Pi tests, browser checks and the offline prepared-response handoff.
- `tooling` and `publication` cover validation and export machinery.

```sh
python scripts/validation.py --components firmware-host
python scripts/validation.py --components offline-report --plan
```

Use the default changed-path selection to include other working-tree edits.
Browser checks use Node built-ins. For the generated pooled report’s explorer,
supply the report directory explicitly.

```sh
node tests/pooled_review/test_explorer_data.js /path/to/generated/report
```

When changing tests, preserve the observable contracts and use synthetic input
for public fixtures. Keep private recordings and original investigation evidence
outside the repository.

## Nano board build

For first installation, see the
[Nano quick start](../Nano.Every/Nano_Every_Quick_Start.md) and
[Arduino IDE guide](../Nano.Every/Nano_Every_Setup.md). The production wrapper requires
Arduino CLI and megaAVR Boards 1.8.8.

```sh
arduino-cli core update-index
arduino-cli core install arduino:megaavr@1.8.8
arduino-cli version
arduino-cli core list
python3 tools/build_nano.py --gnss-target adafruit --build-path build/nano-every
```

The wrapper selects `arduino:megaavr:nona4809:mode=off` and 16 MHz. It injects
the revision, dirty flag and diagnostic settings, verifies the core, and writes
a build manifest. Buffer diagnostics use a checked build-only UART overlay in
the sibling `<build-path>-core` directory. Use `--no-buffer-diagnostics` for
the stock core and `--dry-run` to inspect the exact compiler options.

Board validation builds all six receiver targets in production and three
additional Adafruit profiles. The
[profile inventory](Config_Defines_Guide.md#diagnostic-inventory-by-build-profile)
lists the diagnostics and schemas. Use `--gnss-target pps-only` when the Nano
receives PPS without a GNSS UART connection. For a managed GNSS receiver,
validate UTC association on the hardware before using its RMC labels as a UTC
reference.

For capture code or compiler changes, check the linked reads in the image
built above.

```sh
python tools/capture_reconstruction/check_reconstruction.py --build-dir build/nano-every
```

The checker finds `avr-objdump` in the build’s compilation database and tests
capture arithmetic and instruction timing. Check flash and static SRAM for the
exact build. On 9 December 2026, the three legacy forensic families fit
individually on `capture-only`. Combining them took 50,491 bytes against a
49,152-byte flash limit. Use current build output when changing those options.

### Wrapper build profiles

Every profile sends PPS and swing measurements over USB. The profile controls
capture latency diagnostics. `LTS` summarizes the delay between hardware capture
and the timer read by event type. `LT` reports the delay for an individual edge.

| Wrapper profile | Latency summary (`LTS`) | Per-edge latency trace (`LT`)        |
| --------------- | ----------------------- | ------------------------------------ |
| `production`    | Every 5 seconds         | Each retained optical or PPS edge    |
| `spike-only`    | Every 5 seconds         | Retained edges at or above threshold |
| `capture-only`  | Off                     | Off                                  |

`latency-trace` is an alias for `production`. The `spike-only` and `capture-only`
profiles use the [compact PPS format](Protocol_Wire_Contract.md#pps-records).
Choose the [receiver target](../Nano.Every/Nano_Every_Setup.md#choose-a-build)
separately from the telemetry profile. Use disposable, Git-ignored directories
such as `build/nano-production` and `build/nano-spike-only` for separate images.

```sh
python3 tools/build_nano.py --gnss-target adafruit --profile spike-only --build-path build/nano-spike-only
```

The manifest records the exact command. Use `--dry-run` to inspect it before
building. Specialized builds can use `--no-buffer-diagnostics` or
`--no-stack-canary`. On managed GNSS targets,
`--pps-utc-window-ms MIN MAX` sets the RMC arrival window. The default
40–850 ms comes from Adafruit at 38400 baud. Measure the window on the intended
receiver, baud and mode. Check the [diagnostics inventory](Config_Defines_Guide.md#diagnostic-inventory-by-build-profile)
when selecting flags. Static SRAM remainder alone does not establish stack
headroom.

### Custom Arduino CLI build

The stock megaAVR 1.8.8 core offers **Registers emulation → None (ATMEGA4809)**
and has no Clock menu. Keep these base flags in both C and C++ to retain the
production optimiser settings. The command uses the stock core, so it disables
buffer diagnostics. Copy the wrapper’s literal `GIT_SHA` and `BUILD_DIRTY`
defines if the image needs a recorded build identity.

```sh
nano_compile_flags="-Os -ffunction-sections -fdata-sections -flto -mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once -DENABLE_BUFFER_DIAGNOSTICS=0"
arduino-cli compile --fqbn arduino:megaavr:nona4809:mode=off \
  --build-property build.f_cpu=16000000L \
  --build-property "compiler.cpp.extra_flags=$nano_compile_flags" \
  --build-property "compiler.c.extra_flags=$nano_compile_flags" \
  --build-property 'compiler.c.elf.extra_flags=-Wl,--gc-sections -Wl,--relax -flto' \
  --build-path build/custom-nano Nano.Every
```

- The default build requires an external clock at D2/PA0 at the configured
  frequency. For a bare Nano bench build, append `-DUSE_EXTCLK_MAIN=0` to the
  C++ flags here or in the [stock-core IDE recipe](#compiling-entirely-in-the-ide-with-the-stock-core).
  Keep the core clock and `MAIN_CLOCK_HZ` equal to `F_CPU`. The external build
  expects a driven D2 at boot.
- For the deprecated Uno UART connection, append `-DENABLE_GNSS_CONTROL=0`,
  `-DDATA_SERIAL=Serial1` and `-DCMD_SERIAL=Serial1` to the C++ flags.
  Managed GNSS uses `Serial1`. The current receiver uses USB `Serial`.

### Compiling entirely in the IDE with the stock core

This is a **custom build with buffer diagnostics disabled**. Ordinary Verify
or Upload with unmodified default settings fails to link because the default
firmware requires the diagnostic UART core. For normal IDE builds, install the
[Pendulum Nano Every board](../Nano.Every/Nano_Every_Setup.md).

For a stock-core IDE build, use Arduino's
[platform.local.txt override mechanism](https://docs.arduino.cc/arduino-cli/platform-specification/#platformlocaltxt):

1. Enable verbose compilation in IDE preferences. Locate the selected megaAVR
   **1.8.8 platform directory** in the output. It contains `platform.txt` and
   `boards.txt`. Select **Arduino Nano Every** and **Registers emulation → None
   (ATMEGA4809)**.
2. With the IDE closed, create `platform.local.txt` alongside `platform.txt`,
   containing the four properties below. Preserve any existing local overrides
   before changing them; do not edit `platform.txt` itself.
3. Restart the IDE, select the board options from step 1 and Verify. Check the
   verbose command lines contain these flags, `F_CPU=16000000L` and no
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
integrity counters prevent fast reporting recovery. The source identity reports
unknown unless you supply `GIT_SHA` and `BUILD_DIRTY`. Use the wrapper for
reproducible identity stamping.
The equivalent stock-core CLI compile is documented in the
[custom Arduino CLI build](#custom-arduino-cli-build).

### Optional IDE Clock menu

For development builds, Arduino IDE can expose a Clock menu through
[boards.local.txt](https://docs.arduino.cc/arduino-cli/platform-specification/#boardslocaltxt)
in the installed megaAVR 1.8.8 platform directory.

1. Enable verbose compilation in IDE preferences and locate the selected
   platform directory containing `boards.txt`.
2. Close the IDE. Add these settings to `boards.local.txt` beside `boards.txt`,
   keeping any existing local entries.
3. Restart the IDE and select **Arduino Nano Every**, **Registers emulation →
   None (ATMEGA4809)** and **Clock → 16MHz**. Verify `F_CPU=16000000L` in the
   verbose build output.
4. Back up the override outside the package directory and check it again after
   a core update.

```text
menu.clock=Clock
nona4809.menu.clock.16internal=16MHz
nona4809.menu.clock.16internal.build.f_cpu=16000000L
nona4809.menu.clock.16internal.bootloader.OSCCFG=0x01
nona4809.menu.clock.20internal=20MHz
nona4809.menu.clock.20internal.build.f_cpu=20000000L
nona4809.menu.clock.20internal.bootloader.OSCCFG=0x02
```

The menu sets the build frequency and the oscillator fuse used by the core’s
upload recipe. The 20 MHz option is for experiments. Use 16 MHz with the
instrument’s 16 MHz TCXO. Firmware still selects external D2 through
`USE_EXTCLK_MAIN`. The local CLI accepts `clock=16internal` and
`clock=20internal` with the override. The production wrapper selects 16 MHz
and native registers.

## Deployment and hardware checks

On the target Pi, run the prerequisites check before installing.

```sh
bash Raspberry.Pi/deploy/install.sh --check
```

Follow the [Pi installation guide](../Raspberry.Pi/INSTALL.md) and verify the
installed revision separately from the checkout. Use the
[hardware acceptance checklist](../Raspberry.Pi/HARDWARE_TESTS.md) for power,
input levels, shared I²C, GNSS, storage and continuous operation. Record the
board, build, settings and measured results for the physical checks.

## Documentation verification

```sh
python scripts/validation.py --full --only docs
```

This checks local links, duplicates, selected stale paths and table alignment
in tracked and non-ignored files. Verify heading anchors, image targets and
claims against source separately. Apply table alignment to specific files with
`python scripts/markdown_tables.py --write` followed by the file paths.

See the [documentation review checklist](Documentation_Guide.md#documentation-governance)
for topic owners and evidence.
