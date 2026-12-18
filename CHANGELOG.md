# Changelog

## Unreleased

### Nano production defaults and flash budget

- Enable PPS UTC association, 10-second stack watermark reports and latency
  summaries/spike traces in the default build, retaining every receiver profile.
  The Adafruit 40–850 ms pairing window remains provisional pending independent
  absolute UTC validation.
- Emit 10-second `BUF` reports with per-boot UART receive errors and buffer
  high-water marks at the existing capacities. The build wrapper generates a
  verified Arduino megaAVR 1.8.8 core overlay. Use `--no-buffer-diagnostics`
  for stock-core builds.
- Reduce flash with immutable PMTK frames, compact tunable metadata,
  table-driven u-blox configuration, equivalent PPS bounds, seed and blend
  arithmetic, and linker relaxation. Preserve PPS precision and history
  depths, EEPROM layout, receiver command bytes and capture-ring capacities.
- Report UTC/canary capabilities in additive build-identity fields; keep existing
  feature-mask meanings stable and use the stamped wrapper for validation builds.
- Save 54 additional flash bytes with equivalent PPS and u-blox index wrapping
  and Adafruit RMC calendar conversion. The measured production build uses
  48,966 bytes of flash with 186 bytes free, and 3,225 bytes of static SRAM.
  Command help and buffer capacities are preserved.

### Pendulum period, swing and beat units

- Count both beats in each period. The Pi reports `beats_per_minute` as 120
  divided by the period in seconds. A 2 s pendulum makes 60 beats/min. The
  earlier `bpm` value counted 30 complete oscillations/min at this period.
- Use period and swing units throughout the active firmware, receiver and
  analysis documentation. The 300-period mean spans 600 swings, and each
  15-period Synchronome impulse cycle spans 30 swings.

### Documentation

- Group guides under Nano Every, Raspberry Pi, Analysis and Development. Move
  the A.9 quick start beside the board files and place archive directories last
  in the documentation index.
- Run the offline prepared response renderer at `tools/render_prepared_response.py`.
- Move the Raspberry Pi guides to `Docs/Raspberry.Pi/` and keep the receiver
  quick start alongside its source.
- Add Nano Every quick-start and full setup guides covering clone, dependencies,
  IDE/CLI builds, profiles, flashing, receiver settings and the A.11 assembly
  handoff; correct outdated IDE/GNSS instructions in the A.9 guide.
- Explicitly disable ATMEGA328 register emulation and select 16 MHz in the Nano
  build wrapper, matching IDE **None (ATMEGA4809)**. The bare core FQBN defaults
  to emulation enabled. Set the frequency through `build.f_cpu`; stock megaAVR
  1.8.8 has no `clock` menu option.
- Add an A.9 PCB quick-start guide covering the revised power inputs, GNSS supply
  selection, jumper settings, sensor wiring and first laptop recording.
- Clarify the backup progress-file location and include the synthetic operator
  context example in public snapshots so its documentation link resolves.
- Document the optional IDE 16/20 MHz Clock menu through a local board override,
  retaining 16 MHz as the supported instrument configuration.

### Public snapshot boundary

- Include the frozen Reviewed A.11 hardware selection and matching assembly
  guidance alongside the earlier A.9 reference, with public carrier checksums.
- Select maintained helpers automatically from `scripts/`; collect tests on the
  isolated export and refuse validation-created files or changed exported bytes.
- Make public installation and rollback instructions independent of private
  remotes and tags; preserve operator observations in the private workbench.
- Distinguish breadboard wiring from the A.9 carrier, repair forecast navigation,
  and publish the sensor mount's cited mechanical inputs and manufacturer link.

- Keep exploratory analysis, recorded excerpts, reports, notes and plans in the
  private workbench; preserve frozen hardware releases and production paths.
- Use synthetic legacy-layout recording fixtures in the maintained Pi tests.
- Prepare committed public copies with explicit hardware selection, checked
  source types, secret/archive/PDF scans and exported-checkout validation.
  Preserve destination Git metadata and refuse local files that would be lost.

### Combined system repository

- Import the former Display repository's Uno firmware as `Uno.R4.Deprecated/`,
  with its host regressions under `tests/uno_r4/` and historical documentation
  under `Docs/Uno.R4.Deprecated/`. Preserve source commit provenance.
- Establish `Raspberry.Pi/` as the new receiver's home with a shared I²C bus,
  logging/web and explicit reboot gaps. Document the selected Nano USB / GPS
  UART wiring. Nano data and commands default to USB `Serial`; Pi acquisition
  still needs its serial device configured for the observed Nano USB path.
- Keep Nano capture firmware, receiver implementations and offline analysis
  together in one repository.

### Raspberry Pi receiver

- Read the optional clean-period declaration from station configuration instead
  of imposing one instrument's date and operator note on every installation.
  Prepared results retain their own declaration; existing results remain readable.
  Diagnostics receiver commands now require an explicit SSH target.
- Publish tick/tock mean optical velocity (mm/s) in ThingSpeak field 6 and
  estimated semi-amplitude (degrees) in field 7, using the saved 300-period
  motion means at upload time. Omit unavailable or provisional motion fields
  independently of the existing clock and environmental fields.
- Add separate tick/tock optical passage speeds and estimated angular
  semi-amplitudes, 300-period mean time-series charts, and a median 30-position swing
  Synchronome cycle view with an explicitly provisional impulse candidate.
  Preserve existing history and analysis checkpoints through additive upgrades.
- Report when a selected chart range predates retained history. Add an explicit
  installer history-budget override so a larger disk cache can retain a full
  seven-day view without increasing the browser point limit.

- Base OLED period/PPS feed warnings on acquisition's accepted receipt timestamps,
  preventing false stale banners between saved-analysis updates while preserving
  three-second feed-stoppage warnings and separate period freshness.

- Separate durable capture, causal analysis and cached dashboard views. Replay
  committed inputs with atomic model/history/cursor saves; report analysis lag
  separately from received and durable captures. Preserve timestamped sensor
  evidence for backlog joins. Website, OLED and ThingSpeak share saved results.
  Protect unconsumed journals from archival and keep existing history intact.

- Replace pendulum short/long/blended EWMAs with one 600-second arithmetic mean
  shared by OLED, dashboard, beam diagnostics and ThingSpeak. Calibrate each
  observation using the unchanged PPS dual EWMA; preserve legacy history without
  relabelling its values as the new mean.
- Add configurable causal individual-period forecasts, frozen next-sequence
  predictions, observed errors and recent RMSE against a mean-only baseline.
  Include production-model replay and implementation/configuration provenance.


- Add a 600-second mean of period tick counts calibrated by a 600-sample
  mean of qualified one-second PPS intervals beside the live EWMA estimates and
  on the pendulum time-series chart. Earlier raw-period median history is not
  shown as this new series.
- Add coordinated, bounded nine-clock I²C recovery for the Zero 2 W's bus 1,
  with a persistent two-attempt fault budget, driver restoration and status.
- Restore the Uno OLED information layout and refresh cadence, send only
  changed page spans, and document a fixed shared 400 kHz bus with 100 kHz
  fallback instead of per-device speed changes.

- Default the OLED and environmental sensors to shared hardware I²C bus 1;
  allow shared bus settings and update wiring, setup and migration instructions.
  Independent workers protect serial capture, but a stuck bus can affect all
  three peripherals.

- Earlier dashboards displayed oscillations/min under the label BPM, counting
  each tick/tock pair once. See the corrected beat units above.
- Add short/long averages for all four beam intervals, signed open/block and
  half-cycle differences, and normalised timing-balance diagnostics for sensor
  centring. Preserve capture records and flag stale or learning estimates.
- Add coordinated size/age rotation, capture-quality minute summaries and
  repeated-diagnostic suppression for long-running recordings.
- Add an independent storage worker with verified gzip compression, complete-set
  offload to a configured archive folder, tiered local retention and storage
  pressure protection. Preserve unarchived data when a limit stops recording.
- Add catalogue browsing, bounded date-range downloads and archive/storage
  health to the dashboard. Automatically analyse contiguous recording segments
  with gzip support while keeping pauses, missing segments and sessions separate.
- Implement a Python Pi Zero 2 W receiver with separate acquisition, web,
  environmental-sensor, OLED and storage processes; retain Nano hardware
  capture and receive its records through configurable serial (selected wiring: USB).
- Validate protocol/schema metadata, request replay on joining/recovery, preserve
  raw bytes, count capture/queue/storage loss, and acknowledge reboot gaps without
  resetting the Nano or fabricating measurements.
- Preserve archived PCSW/PCPS CSV headers with environmental columns; leave
  unavailable legacy period diagnostics empty. Add Nano STS, Pi PI diagnostics,
  per-segment manifests and raw JSONL evidence.
- Add a local-network dashboard, live receiver settings, bounded log downloads
  during recording and acknowledged Nano commands without automatic mutation retry.
- Add independent BMP280/SHT4x recovery, shared sensor/OLED I²C bus 1, and
  period/BPM/block-difference and PPS estimates adapted from the Uno reference.
- Add replay/demo modes, automated compatibility/failure/serial/web tests,
  repeatable Pi installation and automatic service startup. Physical hardware
  acceptance and sustained-operation testing remain outstanding.
- Document mixed 5 V/3.3 V rails from device specifications and correct the
  confirmed photogate to OPB912W55Z, including its TTL-output interface.
- Add an OS Lite configuration checklist covering Wi-Fi, SSH, device enablement,
  power saving and edge-timestamp limitations, plus Git deployment over SSH.
- Implement read-only background chrony and gpsd diagnostics, with independent
  freshness and failure reporting in the dashboard and Pi health records. Document
  GPS/PPS timekeeping with network NTP fallback; OS provisioning, hardware
  acceptance and precise Nano event-to-UTC mapping remain separate work.
- Expose `repair eeprom` in the restricted Pi Nano command interface. Successful
  firmware mutation acknowledgements follow verified EEPROM persistence; the Pi
  matches the acknowledgement without an independent EEPROM readback and never
  automatically retries an uncertain mutation.
- Reconcile documentation with the current implementation and add maintained
  configuration, HTTP, observatory and development/validation references.

### PPS metrology and firmware diagnostics

- Align raw PCPS/PCSW through shared TCB0 ranges instead of parser epoch IDs;
  reject ambiguous wrap/reset matches and keep PPS gaps separate from resets.
- Use a common centred quadratic PPS phase fit (61-second configurable window)
  for offline calibrated periods; retain nominal raw durations and gap masks.
- Retain fractional fast/slow firmware frequency state so small oscillator
  errors accumulate. Add separately tested host replay of actual discipliner calls.
- Make acquisition exclusively captured CSW/CPS boundaries; calculate duration
  and clock calibration on the host. Protocol v3 advertises CSW v2 (nine fields)
  and CPS v1. Firmware period rows contain only sequence and capture timestamps.
- Emit complete CFG metadata, including PPS schema and firmware identity.
- Embed figures in HTML reports and restore PPS summary sections in the suite.

### Current analysis command

- Preserve an exploratory Synchronome optical sensor-offset model, reproducible
  numerical checks and compact results for 45 usable recording populations.
  Document the 5 October 20:50 adjustment, later evening change and 6 October
  reboot comparison, with optical calibration limits and unchanged raw captures.

`pendulum-analyze` now runs the clock and pendulum suite, with PCPS required and
PCSW optional. Its output defaults to `RUN/analysis_suite/report.html`; see
[Clock and pendulum analysis](Docs/Analysis/Clock_Swing_Analysis.md) for current options and
outputs. The artifact-registry entry below records an earlier implementation
stage and is not the current command contract. Its retained regression harness
is `python -m pendulum_analysis.historical_cli`; `--flat-output-aliases` is no
longer accepted by either entry point.

### Historical artifact registry and hierarchical analysis output

The following records an earlier implementation stage. It is retained as change
history; the current command and output contract is linked above. Statements
about defaults and compatibility aliases below apply only to that earlier stage.

Changed files:

- `pendulum_analysis/artifacts.py`
- `pendulum_analysis/cli.py`
- `pendulum_analysis/canonical_v2.py`
- `pendulum_analysis/plots.py`
- `tests/test_analysis.py`
- `README.md`
- `CHANGELOG.md`

New directory layout:

- `report/canonical_report.md`
- `report/manifest.json`
- `pcps/{plots,csv,summary}/`
- `pcsw/{plots,csv,summary}/`
- `combined/{plots,csv,summary}/`
- `metadata/config.json`
- `metadata/provenance.json`
- `metadata/hashes.json`

Registry API:

- Added `ArtifactRegistry` with `register_plot`, `register_csv`, `register_summary`, `register_report`, and `register_metadata`.
- Registry owns slug sanitization, namespace/type validation, directory creation, relative paths, namespace-local numbering, and duplicate registration checks.
- Plot IDs use `PCPS-01`, `PCSW-01`, and `COMB-01` style IDs. Non-plot IDs include the artifact type, for example `PCSW-CSV-01` and `META-META-01`.

Manifest format:

- `report/manifest.json` uses schema `pendulum_analysis.artifacts.v1`.
- Each artifact entry contains `id`, `namespace`, `artifact_type`, `slug`, `title`, `section`, `relative_path`, `source_files`, `analysis_name`, `created_at`, and optional `description` / `caption`.

Report-reference changes:

- `report/canonical_report.md` references figures by stable ID in prose, for example `Figure PCSW-01`.
- Markdown image links now point to registered relative paths such as `../pcsw/plots/01_full_cycle_timing_overview.png`.
- The generated report no longer relies on stale flat plot filenames.

Backward compatibility:

- The default output is the new hierarchy.
- Passing `--flat-output-aliases` writes root-level compatibility copies using the previous flat filenames.
