# Development setup and validation

Run commands from the repository root. Use the shared validation runner for
normal development; source and tests define behavior. The three validation routes
below serve different purposes: affected checks, complete software checks, and
explicit deployment or physical acceptance.

## Choose the environment

The complete host environment requires Python 3.11+, a C++11 compiler available
as `c++`, and Node. Create a new environment rather than changing the Python
version of an existing one in place:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test,seismic]' -e 'Raspberry.Pi[test]' 'Pillow>=10,<13'
```

The test extras include the wheel-building backend. The installed-package smoke
builds both Pi wheels offline, installs them in a fresh environment outside the
checkout, and checks CLI replay, redaction and packaged dashboard assets without
the scientific stack. Host-installed runtime dependency files seed that temporary
environment; `pip check` verifies the resulting dependencies. Hardware extras are
for Pi deployment and are not required for host tests.

For an analysis-only environment:

```sh
python -m pip install -e '.[test]'
python -m pytest tests/test_suite.py tests/test_recording_collection.py
```

Analysis and laptop capture support Python 3.9+, while the complete repository
requires Python 3.11+. Windows capture support does not imply that the complete
POSIX test suite runs on Windows; host integration uses pseudo-terminals, sockets,
filesystem locks and shell scripts. Use `python` and `.venv\Scripts\Activate.ps1`
for an analysis-only Windows environment.

Pillow enables OLED tests. The seismic extra enables waveform checks. Local real
gpsd integration uses `GPSD_BIN` or `gpsd` on `PATH`; the external historical PPS
baseline uses `PPS_67DAYS_DIR`. Read the skip summary: an unavailable dependency or
recording does not establish that check passed. Socket tests require permission
to bind local TCP and Unix sockets; checkpoint tests use temporary `/var/tmp`
staging. A restricted execution sandbox may block those integration checks.

Dependencies use ranges. Retain `python --version`, `python -m pip freeze`, test
results and toolchain versions when reproduction matters.

## Automated validation

For everyday changes, preview or run the checks selected from changed paths:

```sh
python scripts/validation.py --plan
python scripts/validation.py
```

Selection compares with the merge base of `origin/main`, including staged,
unstaged and non-ignored untracked files. Fetch first when a current comparison
is needed; the runner does not fetch. `--base REF` chooses another base and
`--head REF` excludes working changes. `--comparison exact` compares two trees;
CI uses it for the complete main-push range. PR validation uses
`--comparison merge-candidate` to verify and test the merged tree. Missing refs,
unexpected merge relationships, shared dependency/configuration changes and
unclassified source paths select the complete suite.

Documentation helpers select their audit tests, and the prepared-response
renderer and viewer select the offline handoff tests. The standalone PPS UTC,
forecast replay, Nano IDE installer and buffer decoder tools select their
direct regression tests. The Nano validation driver selects its own tests and
board checks. Workflow, selector and shared component-registry changes exercise
full validation.

For scheduled checks, releases, or changes spanning several subsystems, run the
complete software validation:

```sh
python scripts/validation.py --full
```

This runs all maintained Python tests, all self-contained browser scripts,
documentation audits, all six production targets and the alternate
Adafruit profiles. The Nano driver runs the independent reconstruction sweep
and pinned-core UART harness once, then checks the linked capture instructions
for each image.
Builds require Arduino CLI and megaAVR 1.8.8, as described below; the runner
neither installs tools nor uploads firmware. Reports and manifests are retained
under `build/validation/` and `build/nano-every/TARGET-PROFILE/`.

Use `--full --only python`, `--full --only dashboard`, `--full --only docs`, or
`--full --only nano` to investigate one check type. Standalone Python validation
retains the UART host check when its pinned core is available. A combined full
run defers that check to the core-capable Nano driver. Split CI uses the explicit
`--defer-board-host` option for the same ownership, avoiding a duplicate build.
Local gpsd and external-recording checks remain conditional on availability.

The [repository workflow](../../.github/workflows/validation.yml) uses the same
selector and complete Nano driver. PRs and main pushes run affected checks;
Monday 04:17 UTC and manual runs select the full maintained suite. Python 3.13
matches the deployed Pi major/minor runtime last verified on 8 November 2026.
The optional manual `compatibility` input adds Python 3.11 and 3.14. It does not
certify the separate Python 3.9 analysis promise or the private 67-day recording.

CI provisions gpsd only when its test is selected and fails if that required
executable is missing. The GPS-health group includes the real passive gpsd
stream check. A selected macOS job exercises the actual backup schedule utilities
on platform changes and full runs. Linux skips those platform cases. The final
`Validation result` gate requires every selected job to succeed. Exact main-push
ranges are retained independently; newer PR runs may supersede older PR runs.
Interpreter/dependency versions, Python results and every available Nano profile
report are retained, including reports from failed builds.

The third route is [deployment and hardware acceptance](#deployment-and-hardware-checks).
It verifies the installed revision, services and physical behavior. Host tests,
package smoke checks, installer `--check` and board compilation each supply
specific evidence; their success does not complete physical acceptance.

## Fresh-checkout analysis example

The [checked-in example](../../examples/README.md) contains current-format PCPS and PCSW CSVs.

```sh
python -m pendulum_analysis.suite examples/synthetic --out analysis_test/synthetic
```

Open `analysis_test/synthetic/report.html`. Expect `summary.json` with
`complete: true`, report tables and figures. This short synthetic recording
exercises loading and report generation; missing coverage or unavailable
long-duration statistics are legitimate results. A constant synthetic signal
can also produce a plotting warning about nonpositive values on a logarithmic
axis. It is not physical acceptance data.

`Data/67Days` and other local `Data/` recordings cited in investigations are
ignored and are not included in a fresh checkout. Use your own recording for
those investigations. Use a fresh output directory when inputs or settings
change: generation overwrites matching names but does not remove obsolete
outputs. See [analysis semantics](../Analysis/Clock_Swing_Analysis.md).

## Existing test entry points

Use the affected-path command before submitting a change. For a deliberate
subsystem check, `--components NAME` runs the declared group and its consumers:

- `firmware-host`: compiled host firmware scenarios, without a board build.
- `firmware`: firmware host scenarios, named wire/metrology/Pi consumers and all
  eight board builds. Pi command/tunable registries and diagnostic readers remain
  part of this cross-component contract.
- `capture`: laptop capture, emitted wire/schema and named metrology/Pi contracts.
- `analysis`: current analysis, pooled reports, browser behavior and named Pi
  consumers, including capture-to-analysis compatibility.
- `offline-report`: current analysis/report tests and the three offline browser
  scripts, without the unrelated Pi suite or firmware builds.
- `historical-analysis`: retained historical CLI/numerical regressions. Relevant
  historical sources, shared PPS resources, profiles and synthetic/golden inputs
  select these in addition to current consumers; full runs always include them.
- `pi`: all Pi Python/browser checks and the offline prepared-response handoff.
  Existing narrower groups include `logbook`, `logbook-ui`, `pi-thingspeak`,
  `pi-time-health`, `pi-cycle-ui`, `pi-motion-ui` and `pi-platform`.
- `tooling` and `publication`: validation machinery and publication boundaries.

For example:

```sh
python scripts/validation.py --components firmware-host
python scripts/validation.py --components offline-report --plan
```

Explicit groups do not inspect other edited paths. The default changed-path
command unions every changed component and its consumers, deduplicating targets.
The [registry](../../scripts/components.py) keeps validation aliases separate from
source ownership: narrowing tests cannot change service restarts, deployment
permissions or backup/recovery policy. Shared Pi sources remain broad until
specific consumers have been reviewed. Unknown nested test layouts fall back to
full discovery; the historical Uno and private workbench remain excluded.

The shared browser runner discovers `test_*.cjs` and declares the self-contained
review `.js` scripts. It uses Node built-ins and isolated DOM/VM substitutes;
there is no npm setup. Python-driven controls that first render synthetic data
remain in their Python tests. The generated-report explorer check is a separate
artifact acceptance command, requiring the report being assessed:

```sh
node tests/pooled_review/test_explorer_data.js /path/to/generated/report
```

Its generated-input requirements differ from the self-contained host checks.
Visual browser and physical Pi acceptance remain explicit.

When changing tests, preserve an observable failure or external contract. Reuse
compiled binaries when only runtime inputs vary, and reuse immutable generated
reports when assertions inspect the same inputs. Keep at least one real export
and bitmap-rendering smoke for each maintained report path. Prefer numerical,
wire, filesystem and service outcomes over incidental source spelling or markup
order. Add dependency/setup requirements alongside each new check. Verify named
cross-component consumers before narrowing selection, then run the complete
software checks. Record timing changes without treating test-count reduction as
an objective. One-off investigations and their original evidence belong under
`workbench/`; frozen hardware releases remain unchanged.

## Nano board build

For first installation, start with the [Nano quick start](../Nano.Every/Nano_Every_Quick_Start.md)
or [full setup guide](../Nano.Every/Nano_Every_Setup.md), including IDE alternatives and flashing.

The capture investigations used Arduino CLI 1.4.1 and Arduino megaAVR core
1.8.8 for `arduino:megaavr:nona4809`. Install the core if absent, then record the
actual CLI/core versions:

```sh
arduino-cli core update-index
arduino-cli core install arduino:megaavr@1.8.8
arduino-cli version
arduino-cli core list
python3 tools/build_nano.py --gnss-target adafruit --build-path build/nano-every
```

The wrapper now explicitly uses
`arduino:megaavr:nona4809:mode=off` and `build.f_cpu=16000000L`: native ATmega4809
registers and a 16 MHz build. Stock core 1.8.8 has no Clock menu or `clock` FQBN
option. The equivalent IDE register setting is **Registers emulation → None
(ATMEGA4809)**. Core 1.8.8's bare FQBN defaults to ATMEGA328 emulation on.
The application's external-clock handoff remains controlled by `USE_EXTCLK_MAIN`.

The compile-only wrapper preserves `-Os -ffunction-sections -fdata-sections
-flto -mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once` for both C and C++, with
`-Wl,--gc-sections -Wl,--relax -flto` at link through the platform's
`compiler.c.elf.extra_flags` property. It never uploads or installs a core. It stamps
Git revision/dirty status, rejects unsafe build locations and writes a build
manifest. Use `--dry-run` to inspect the exact command without compiling.
Keeping functions that have one caller out of line also avoids large AVR
caller frames under LTO; recheck linked capture reads when compiler flags change.

All wrapper profiles enable buffer diagnostics by default. The wrapper checks
that Arduino CLI selected megaAVR 1.8.8 and verifies the installed UART
source hashes. It generates a build-only copy of the core in the sibling
directory `<build-path>-core`, adds the instrumentation and records the source
and overlay hashes in the build manifest. The installed Arduino15 core stays
intact. A different core version or mismatched source hash fails the build.
Use `--no-buffer-diagnostics` to compile with the stock core and disable
`BUF` telemetry. The diagnostic reporter requires the strong UART snapshot symbol
from the overlay. The [project IDE board](../Nano.Every/Nano_Every_Setup.md#build-in-arduino-ide-with-the-receiver-menu) includes the same checked overlay.

The default `production` profile includes stack watermark and buffer reporting
every 10 seconds, five-second latency summaries and LT records for every
retained optical or PPS capture event.
The wrapper records `--gnss-target` in the build manifest. Each GNSS target
uses the same RMC recovery and UTC association policy. PPS only validates the
physical input without a receiver driver or UTC labels. The provisional
40–850 ms RMC-start window comes from the 38400-baud Adafruit bench. Measure
other receiver setups and use `--pps-utc-window-ms MIN MAX` to set the
validated window. Specialized builds can disable stack watermark reporting
with `--no-stack-canary`.
For a capture baseline without latency diagnostics:

```sh
python3 tools/build_nano.py --profile capture-only --build-path build/capture-only
```

`ENABLE_TCB_LATENCY_DIAG` and `ENABLE_TCB_LATENCY_TRACE_ALL` both default to `1`
in source and in the wrapper's `production` and `latency-trace` profiles.
`--profile spike-only` sets them to `1` and `0` for all three channels, with LT
emitted at or above the threshold and LTS retained. `capture-only` sets both to
`0` and omits LT and LTS.

`production` and `latency-trace` enable the optional GSA and GSV receiver
reports. `capture-only` and `spike-only` default to RMC-only NMEA. Use
`--gps-diags` or `--no-gps-diags` to override the profile without changing
its latency instrumentation. GNSS receivers always send RMC at 1 Hz.

See the [diagnostic inventory](Config_Defines_Guide.md#diagnostic-inventory-by-build-profile)
and the [retired selector list](Config_Defines_Guide.md#retired-selectors) for
custom builds. CI compiles every GNSS target in production and the alternate Adafruit profiles. Host checks exercise
both runtime timebases and the individually selected forensic paths. Measure
flash and static SRAM for the exact custom options before bench use.

For retained forensic tools, start from `capture-only` and enable one family
at a time: restart breadcrumbs, clock diagnostics (with optional EXTCLK handoff),
or periodic serial diagnostics. The 9 December 2026 working-tree fit checks
passed for each family individually. Enabling all three together used 50,491
flash bytes against the 49,152-byte limit and is not a supported configuration.
These custom builds still need board load and stack-margin checks.

At boot and on `emit startup`, every profile emits a compact `build_id` record
with source revision, dirty status, the stable feature mask, and additive
`pps_utc`/`stack_canary` capability fields, the compiled `gnss_target`, and the
configured `gnss_diag` setting. `emit meta` retains its
existing CFG/SCH-only scope. Direct custom Arduino CLI/IDE builds must inject
`GIT_SHA` and `BUILD_DIRTY` themselves or the record explicitly reports unknown
identity. Use the wrapper for the normal build path; it does not automatically
stamp an independently built binary.

Both C and C++ builds use `-mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once` to
recover flash headroom and bound large caller stack frames. Preserve
these options in both properties when adding overrides. Compiler outlining can
change call timing; rerun the linked capture checker below after toolchain or
flag changes, and retain physical capture/load acceptance as a separate check.

Core installation needs network access; compiling with an installed core is a
separate action from uploading. No serial port or board is needed to compile.
Record the flash/SRAM report and selected compiler version, especially after
changing diagnostic build flags. Historical memory figures apply to their
named snapshots, not every subsequent build.

The default firmware requires an external clock on D2/PA0 at the build's
`F_CPU` before boot. The default board configuration used here is 16 MHz.
For a custom internal-clock Arduino CLI build, append `-DUSE_EXTCLK_MAIN=0` to the C++ extra-flags
value shown below. For the deprecated Uno UART connection, append
`-DENABLE_GNSS_CONTROL=0 -DDATA_SERIAL=Serial1 -DCMD_SERIAL=Serial1`; USB
`Serial` is the current default. GNSS control otherwise reserves `Serial1` for
the receiver.
For a custom direct compile with the stock core, retain these base properties
and inject the two identity definitions from your Git checkout. The wrapper
manifest shows the correct literal C-string quoting.

```sh
arduino-cli compile --fqbn arduino:megaavr:nona4809:mode=off \
  --build-property build.f_cpu=16000000L \
  --build-property compiler.cpp.extra_flags="-Os -ffunction-sections -fdata-sections -flto -mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once -DENABLE_BUFFER_DIAGNOSTICS=0" \
  --build-property compiler.c.extra_flags="-Os -ffunction-sections -fdata-sections -flto -mcall-prologues -fno-inline-small-functions -fno-inline-functions-called-once -DENABLE_BUFFER_DIAGNOSTICS=0" \
  --build-property compiler.c.elf.extra_flags="-Wl,--gc-sections -Wl,--relax -flto" \
  --build-path build/custom-nano Nano.Every
```

The example intentionally has no invented revision stamp; used literally, its
identity is `unknown`. Prefer a wrapper profile unless custom hardware settings
require a separately recorded command.

These are build selections, not runtime commands. Preserve the other flags
when overriding the property. See [configuration](Config_Defines_Guide.md) and
[wiring](../Nano.Every/Wiring.md) before running a binary.

For capture projection changes, the existing reconstruction checker exercises
production arithmetic and verifies read-pair instructions in a linked build:

```sh
python tools/capture_reconstruction/check_reconstruction.py --build-dir build/nano-every/production
```

It locates `avr-objdump` through the build's compilation database. It is a host
model and linked-instruction check, not a peripheral simulator. Historical
investigations retain their original counts and sizes; this check's current
output describes the code actually built.

## Deployment and hardware checks

The Pi installer offers a read-only prerequisites check:

```sh
bash Raspberry.Pi/deploy/install.sh --check
```

Use [Pi installation](../Raspberry.Pi/INSTALL.md) for deployment, service
configuration and updates, and [hardware acceptance](../Raspberry.Pi/HARDWARE_TESTS.md)
for power, input levels, shared I²C, GPS/chrony, sustained acquisition, storage
pressure and reboot testing. Demo/replay, host tests and board compilation do
not prove those results. Do not mark unchecked physical acceptance items done
because a software regression passed.

## Documentation verification

Run both documentation audits through the shared runner:

```sh
python scripts/validation.py --full --only docs
```

The audit checks tracked and non-ignored untracked documentation links, selected
stale paths, duplicate content and generated artifacts in that file inventory.
Ignored recordings, environments and OS files do not make a clean source audit
fail. Known deployment paths in inline code are excluded from missing-file
checks; actual Markdown links to those paths are still checked. It does not
compare prose with code or validate section anchors or image links.

Check raw Markdown table alignment separately, or apply the mechanical fix:

```sh
python scripts/markdown_tables.py --write
```

The checker preserves cell contents and alignment colons, aligns the column
separators, and skips fenced code examples. Both documentation commands run in CI.
Use the [documentation review checklist](Documentation_Guide.md#documentation-governance)
to check ownership, current behaviour, examples, history and formatting.
