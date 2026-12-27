# Update or manage the Pi receiver

**Installing for the first time?** Use the [first recording checklist](SETUP_CHECKLIST.md).
It covers USB, optional GPS timekeeping and starting without a backup station.

For an installed receiver, choose one task.

- [Update an installed receiver](#get-committed-source-through-git) · review the plan to see which services restart
- [Select a component deployment](#select-a-component-deployment) · update compatible services independently
- [Change the Nano port or other settings](#check-and-adjust-configuration)
- [Check service health](#check-service-health) · [Access the dashboard](#administrator-token-and-network-access)

## Get committed source through Git

- [ ] On the Pi, open the production checkout. Check that you are on `main`
      and have no local changes. Substitute your checkout directory if needed.

```sh
cd "$HOME/Arduino.Nano.Every.TickTock"
git status --short --branch
```

- [ ] Pull the merged changes. Confirm the displayed commit is the revision
      you intend to install. Keep this terminal open for the following steps.

```sh
git pull --ff-only
git log -1 --oneline
revision=$(git rev-parse HEAD)
```

## Prepare without interrupting capture

- [ ] Check the installer inputs. A Pi needs Raspberry Pi OS Lite with systemd,
      Git, Bash, Python 3.11 or newer and `sudo`. When needed, install the OS
      build and hardware prerequisites separately using
      `sudo bash Raspberry.Pi/deploy/install.sh --install-prerequisites`.

```sh
bash Raspberry.Pi/deploy/install.sh --check
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" --prepare-only
```

- [ ] Copy the ID from **Prepared release** into the command below.

```sh
release=RELEASE_ID
```

- [ ] If the live configuration changes, prepare again and use the new ID.
      On an installed receiver, review the [component plan](#select-a-component-deployment)
      before choosing an activation command.

<details>
<summary>Dependency versions, release files and history budget</summary>

Preparation normally needs internet access and space for a separate release.
The OS prerequisite command installs `python3-venv`, `python3-dev`,
`build-essential`, `i2c-tools`, `libjpeg-dev` and `zlib1g-dev`. The
[Pi package](../../Raspberry.Pi/pyproject.toml) lists the Python dependencies.

Preparation builds `/opt/pendulum/releases/RELEASE_ID/venv` from a private source
copy and retains the resolved wheel files. It installs the Pi package with
hardware dependencies and `pendulum-runtime-support`, a tiny namespace distribution
containing byte-identical shared `pendulum_analysis.air_density` and
`pendulum_analysis.operator_context` modules. Their live APIs use only the standard
library; the density module retains its unused offline array adapter. The full
scientific analysis package and ObsPy are absent. `pip check` must pass. Existing
installations constrain runtime dependency resolution to their installed versions,
including hardware drivers and frameworks. Application/build-tool packages are
excluded; unrelated scientific constraints do not cause those packages to install.
The validated, sorted constraints are retained and hashed with the release. An
incompatible dependency requirement fails preparation before capture is stopped.
New installations without an existing environment resolve dependencies normally.

On a versioned station, ordinary `--prepare-only` runs can reuse the shared
installation's verified third-party wheels. Python, platform, both package
definitions and the installed dependency inventory must match. The installer
copies the wheels into a new release, builds both application packages from the
reviewed Git staging tree in one disposable build environment, and installs
into a fresh virtual environment. It keeps the producer's pip and setuptools
versions for this build. Those two tools may still require network access.
The application and driver installation uses the local wheel directory with
frozen runtime constraints. Import checks, `pip check`, configuration validation
and manifest verification still run. Preparation never switches service paths.

A new installation, unsupported toolchain, changed package definitions or
different platform uses the conventional build. A failed inventory check or
a build error stops preparation. Investigate any integrity failure before
retrying. To compare with a fresh wheel build while retaining the installed
runtime constraints, use the following command.

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" --prepare-only --rebuild-dependencies
```

This option cannot be combined with activation or a dependency upgrade.

To deliberately refresh Python dependencies within the committed project ranges,
prepare a separate candidate with the explicit opt-in:

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" --prepare-only --upgrade-dependencies
```

This resolves compatible versions in a new environment and retains the selected
wheels. It reads the active environment to preserve `baseline-constraints.txt`
but does not apply those pins to the resolver. The hashed deployment inventory
also retains `dependency-policy.json`, recording the opt-in, compatibility source
and preserved baseline hash. The active environment is never edited. Review the
candidate's `requirements-installed.txt` and `manifest.json`, then activate that
prepared release separately using the usual fresh recovery-backup gate.
`--upgrade-dependencies` requires `--prepare-only`; it cannot be combined with
`--activate`, `--install-prerequisites` or `--check`. It does not update OS packages
or the system Python. Omitting the option keeps the frozen dependency behavior.

Each release records source file hashes, installed file hashes, deployment-unit
hashes, wheel hashes, Python/platform information and dependency versions and
requirements in `manifest.json`. File verification excludes generated Python
bytecode. Retained wheels reproduce the resolved Python application dependencies
on the same compatible platform; OS packages and the system Python must still be
managed separately. A first installation may resolve newer allowed versions;
updates retain the existing runtime dependency baseline unless the preparation-only
upgrade option is explicitly selected. Frozen builds fail if application
requirements are incompatible with the preserved baseline.

Configuration is read and validated before cutover. Existing bytes remain intact
unless an explicit budget change is requested. To select a larger derived-history
budget during preparation, add `--history-max-mb 2048` (valid range 8–4096 MiB).
A configuration change after preparation requires preparing a new release.

</details>

## Select a component deployment

Run the live plan on the Pi after [preparing the release](#prepare-without-interrupting-capture).

```sh
sudo python3 Raspberry.Pi/deploy/deploy-components.py --release "$release" --revision "$revision" --plan
```

- [ ] Review `route`, the planned service restarts, recorder modes and
      `backup_status.next_step`. For `none`, stop here. For `full`, follow
      [full activation](#activate-the-full-application) and its recorder gap rules.
- [ ] For a selective route, check that `backup_status` is `ready`. If it says
      `capture_backup`, run the supplied command on the backup computer and
      rerun the plan. If the required backup is unavailable, a full activation
      has a separate operator waiver and may interrupt recording.
- [ ] Copy the exact `route` and `plan_id` from the reviewed plan. Run the
      check first. When it succeeds, activate the same plan.

```sh
route=ROUTE
plan=PLAN_ID
sudo python3 Raspberry.Pi/deploy/deploy-components.py --release "$release" --revision "$revision" \
  --route "$route" --expect-plan "$plan" --check
sudo python3 Raspberry.Pi/deploy/deploy-components.py --release "$release" --revision "$revision" \
  --route "$route" --expect-plan "$plan" --activate
```

- [ ] [Verify the targeted services](#verify-what-is-installed) and check that
      recording continues.

Use the [service and release impact index](SERVICES.md#which-changes-require-a-full-release)
to check which changes can interrupt Nano, environmental or motion recording.
The [component deployment entry point](../../Raspberry.Pi/deploy/deploy-components.py)
uses the same [ownership registry](../../scripts/components.py) as local
validation and CI. Validation dependencies and runtime impact are separate.

The default action is planning. It reads verified producer and per-service
manifests and the supported service override receipts. It compares candidate
source and installed runtime inventories against each service's actual release,
including services already advanced beyond the producer baseline. A Git checkout
revision alone cannot establish what is running. Planning creates no lock file,
checkpoint, database, installation or service change.

The output distinguishes affected services from actual restart scope, includes
per-service revisions and reasons for full fallback, identifies a possible
capture interruption, and reports component-derived `backup_requirements` plus
`backup_status` (`ready` or `required`). Readiness checks inspect receipts and
source identities without capturing data or stopping acquisition. The live plan's
`backup_status.next_step` gives the recovery action for that plan.

- `no_backup_required` means the planned changes need no recovery backup.
- `reuse_verified_receipts` means the current receipts satisfy the plan. Proceed
  while they remain fresh.
- `capture_backup` includes an `argv` template to run from the backup computer's
  checkout. Replace the SSH host, destination and password-file placeholders
  with the values for your existing encrypted backup. For a component backup,
  the arguments include the exact `--scopes` from the plan. For a full backup,
  the arguments omit `--scopes`. Rerun the live plan after the backup publishes
  its receipt and confirm `backup_status` is `ready`.

Receipt status is excluded from the plan fingerprint, so obtaining valid new
evidence does not invalidate an otherwise unchanged reviewed plan. A
source-compatible plan still requires live preflight and is not evidence of
physical acceptance.

| Changed source or deployment condition                      | Backup rule | Required recovery evidence                            |
| ----------------------------------------------------------- | ----------- | ----------------------------------------------------- |
| Compatible static assets or logbook UI                      | `none`      | No fresh backup or local checkpoint                   |
| Logbook backend writer                                      | `component` | Fresh off-device `logbook` scope                      |
| `web.py` or `service_health.py`                             | `component` | Fresh off-device `configuration` and `logbook` scopes |
| Compatible GPS reporting, enrichment or ThingSpeak payload  | `none`      | No fresh backup or local checkpoint                   |
| Compatible storage or analysis discovery/scheduling changes | `full`      | Fresh full recovery snapshot and verification         |
| Read-only runtime context                                   | `none`      | No fresh backup or local checkpoint                   |
| `history.py`, full route, unknown or escalated changes      | `full`      | Fresh full recovery snapshot and verification         |

Combine requirements across all changed source owners. Validation dependencies
do not expand recovery scope. Both component and full evidence must have snapshot
and verification times within the last hour; repeating verification cannot refresh
an older snapshot boundary. The backup rule is independent of the restart route.
See [backup capture and verification](BACKUP.md#capture-the-required-component-scopes)
for the fixed scopes and off-device client command.

Compatible web reader and static changes can use the web route, including after a supported
analysis/web release: the updater verifies the protected analysis receipt,
loaded command and process identity, compares against the active web release,
and restarts only web. Logbook backend/context changes may use the established
analysis/web contract. Analysis changes for the logbook must match the reviewed additive
observer contract. Discovery and scheduling changes use the separate checks below.

The `analyze` route can update a compatible observer without restarting the
dashboard. The `oled` route covers display code and fonts. For shared peripheral
code the live planner compares verified source to separate display functions
from sensor sampling. The offline planner cannot inspect function bodies.
Unknown shared changes require a full release.

Compatible changes to sensor sampling and motion recording can use `sensors`,
`motion`, or a combined route such as `web-sensors-motion`. Use the exact route
from the plan. These workers use the full recovery backup policy. Check their
installed releases in `/opt/pendulum/sensors-activation.json` and
`/opt/pendulum/motion-activation.json` when overrides are active. Selective
activation checks for fresh, committed PPS and swing sequences and stable loss
counters across the switch. The worker rolls back if verification fails.

The live plan reports `capture_mode`. With `preserve`, even a full update leaves
`pendulum-raw` attached to the Nano. The enrichment worker catches up from disk.
For `handover` or `restart`, schedule a recording gap and explicitly add
`--allow-capture-gap` to the full activation command. The installer checks
the raw runtime again under its installation lock.

A full live plan also reports `recorder_modes` for `sensors` and `motion`.
An unchanged running recorder stays on its verified release through activation
and rollback. Its service override and receipt identify that release even after
the shared environment moves. Keep every referenced release on disk. Check
**Health → Pi services** for each installed revision, uptime, automatic restarts,
most recent successful operation and any processing backlog.

When the plan says `restart`, schedule an interruption for that recorder and
add `--allow-sensors-gap` or `--allow-motion-gap` to the full activation
command. These options are independent of `--allow-capture-gap`. A selective
route explicitly names the workers it will replace. Review those interruptions
before authorising the route. The backup policy still applies.

### Selective publisher, storage, analysis and acquisition changes

Read `target_services` and `actions` in the live plan. For example, a compatible
publisher and storage change can produce `storage-thingspeak`. The plan marks
storage for `drain_restart` and the publisher for `next_scheduled_run`. All
three recorder actions should be `preserve`.

- **ThingSpeak** permits numeric precision changes in existing published fields
  and additional checks that skip ineligible uploads. The updater waits for an
  active invocation to finish, verifies the installed units and loads the new
  command for the next scheduled run. Timer state, schedule and enablement are
  checked across the switch. Transport, destinations, credentials, unit or timer
  changes require coordinated review.
- **Storage** permits compatible live-input detection and reconciliation
  intervals from 60 to 1,800 seconds. It drains the current maintenance pass,
  retains archive-directory permissions and checks the replacement worker's
  status. Retention, deletion, archive verification and durable formats stay
  on the full route.
- **Analysis** permits compatible discovery hints, a reconciliation interval
  from 60 to 300 seconds and an idle wait from 0.25 to 2 seconds. Its transaction
  loop, replay position, published data and catch-up behavior must remain
  compatible. Check the processing frontier advances after restart.
- **Acquisition** permits changes inside the checked GPS diagnostic calculations
  in `gps_health.py` and environmental enrichment calculations in `service.py`.
  The `restart_and_verify_journal` action uses the existing `acquire` service
  with an independent raw recorder.
  Pending receipts accumulate in the durable inbox while enrichment closes
  its segment and restarts. Activation checks graceful closure and replay
  progress. Receipt acknowledgements, output formats, GPS transport and clock
  discipline fall outside this contract. An acquisition cutover cannot also
  replace the environmental or motion recorder.

The live planner examines verified source and installed bytes. For a combined
route, use its exact spelling from `route`, for example `acquire-analyze` for
compatible enrichment and analysis changes. Dependencies, service units, shared
runtime and unclassified packaged changes can require the full installer.
Inconsistent installed provenance can block planning altogether.

Activation requires a matching `--route`. If compatibility checks widen the
requirement, the dispatcher prints the new plan and refuses activation.
`--expect-plan` binds the command to the reviewed inventories. The dispatcher
rechecks the plan under the same lock as the existing activators.

For the full route, `--activate --route full` hands over to the existing installer
and its recovery gate. `--check` reports that full installer activation is
required; it never misrepresents `install.sh --check`, which checks local inputs,
as a full activation preflight. Full activation releases the dispatcher's lock
before the installer acquires the same lock and re-verifies its inputs.

Inventory-only plans can also be generated off-device from recorded manifests:

```sh
python3 Raspberry.Pi/deploy/deploy-components.py --baseline-manifest PRODUCER_MANIFEST --candidate-manifest CANDIDATE_MANIFEST --service-manifest web=WEB_MANIFEST --service-manifest analyze=ANALYSIS_MANIFEST
```

Offline plans do not certify live file hashes, service provenance, compatibility
contracts or readiness, and cannot be used with `--check` or `--activate`.
Existing direct web/logbook activation commands remain supported as aliases through
the component dispatcher, with the same backup enforcement. Selected preflight
and the final cutover recheck recovery requirements; service activation receipts
retain the evidence used. A component receipt never satisfies the full recovery
gate. A fresh full receipt satisfies a component rule only when its explicit,
verified `component_coverage` includes the required sources; a legacy full receipt
without coverage is insufficient. All application source still follows commit,
merge and Git pull on the Pi before a later deployment. Helper installation is a
separate step: inspect its installed revision as described in [BACKUP.md](BACKUP.md).
No read-only plan or recovery check captures data, schedules jobs or installs helpers.

<a id="verify-recovery-then-activate-the-full-application"></a>

## Activate the full application

Capture and verify a [full off-device backup](BACKUP.md) before activation. The
installer checks the root-owned receipt at `/var/lib/pendulum/backup-status.json`.
Its snapshot boundary and verification must both be within the last hour and
belong to this host. Refresh the active recording tail before cutover. The
receipt certifies only the selected snapshot boundary.

Check the live plan’s `capture_mode` and `recorder_modes` first. Schedule any
required interruption and add the corresponding flags to the activation command.

- For raw `handover` or `restart`, add `--allow-capture-gap`. A `preserve`
  plan leaves the raw recorder attached to the Nano while enrichment restarts.
- For a planned sensor or motion `restart`, add `--allow-sensors-gap` or
  `--allow-motion-gap`, respectively. Running compatible recorders stay on
  their verified releases.

Use the prepared release ID and selected revision.

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" --activate "$release"
```

An operator may explicitly waive the fresh recovery backup for a full activation
by adding `--skip-recovery-backup` to the `--activate` command. This skips only
the backup gate; release hashes, dependencies, configuration checks and rollback
remain enforced. The installer preserves existing backup receipts and records
the waiver in the rollback directory. The flag is never inferred or remembered
for later activations and is rejected for preparation or check-only commands.

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" --activate "$release" --skip-recovery-backup
```

Wait for **Installed release**, then [verify the installed revision](#verify-what-is-installed).

<details>
<summary>Activation and rollback</summary>

Activation rechecks file hashes, dependency consistency, the recovery receipt
(unless explicitly waived) and configuration before stopping services. It waits
up to 15 minutes for the storage worker to finish its pass, then uses systemd
to verify that the worker exited cleanly. If either check fails, activation
ends before stopping recording and restores the old storage service if needed.

After that check, activation switches the stable `/opt/pendulum/venv` symlink to
the prepared environment, installs the matching units and starts the station
services including the I²C recovery helper.
[Continuous motion logging](MOTION_LOGGER.md) starts by default when enabled.
The retired
`pendulum-views` unit is stopped and disabled. No dependency build or historical
replay runs inside the recording gap. Optional ThingSpeak resumes only when it
was enabled and its existing key receipt remains valid. No reboot is required.

The original real `/opt/pendulum/venv`, if present, is moved intact into the
protected rollback directory. On activation failure the installer restores the
old environment pointer, installed revision records, configuration and units,
then restarts the affected units that were previously active. If restoration fails it
stops managed services and prints the recovery path explicitly. This protects
application installation; it cannot reverse database migrations performed by a
new worker after startup. Keep the verified recovery snapshot for state recovery.

The dashboard-only in-place updater is retired. Every update uses a fresh,
verified release; a narrowly scoped web activation is available below.

</details>

## Update web readers without interrupting capture

For compatible changes confined to `Raspberry.Pi/pendulum_pi/web.py` and
`Raspberry.Pi/pendulum_pi/static/`, prepare a fresh release using the procedure
above, after committing, merging and pulling the reviewed Git revision on the Pi.
Inspect the
component plan and obtain any required scoped recovery evidence first. Changes
to `history.py` require a full recovery backup because its replay state depends
on preserved causal journals; a compatible update can still restart only web
(or analysis/web for a mixed change). When the reviewed plan selects web, run:

```sh
sudo python3 Raspberry.Pi/deploy/activate-web.py --revision REVIEWED_COMMIT --activate RELEASE_ID --check
sudo python3 Raspberry.Pi/deploy/activate-web.py --revision REVIEWED_COMMIT --activate RELEASE_ID
```

The preflight verifies both immutable releases, the permitted web/static source
changes and their component-derived backup requirements. It rejects changes to packaged producer/shared source,
installed non-web runtime bytes, dependencies, Python, configuration or deployment
inputs. An unmanaged service override or configuration change since preparation
also blocks activation. The check command changes no services or application
files. Preparation may build files under `/opt/pendulum/releases`; neither step
rebuilds or replays recording data.

Activation atomically installs one managed `ExecStart` drop-in, pointing the web
service directly at the candidate release's interpreter with isolated imports.
It restarts only `pendulum-web.service`. The shared `/opt/pendulum/venv` path and
its original release remain unchanged, including the environment used by future
lazy imports in running recorder processes. Producer service process identities,
configuration bytes and release hashes are checked before and after activation.
The web command is restored on an activation failure; producer services are never
stopped or restarted by this command. Verify advancing capture counters and the
affected HTTP/history requests separately after activation.

Web provenance is recorded separately in `/opt/pendulum/web-activation.json` and
`/opt/pendulum/web-installed-manifest.json`; the receipt identifies both the web
revision and its producer baseline. The global `source-revision.txt`,
`installed-manifest.json`, `requirements-installed.txt` and `venv` continue to
describe the producer baseline. They must not be reported as the revision of
every service while a web override is active. Inspect the actual web command and
its separate receipt:

```sh
systemctl show pendulum-web.service --property=ExecStart,DropInPaths
cat /opt/pendulum/web-activation.json
readlink -f /opt/pendulum/web-installed-manifest.json
```

A later successful full activation removes the web override and selects the full
installation revision for web. Preserved recorders can retain earlier revisions.
Its rollback restores the previous override and records if full activation fails.

## Update logbook web and analysis without interrupting capture

For the additive operator logbook, prepare a fresh release from committed, merged
and pulled Git source as above, then use the targeted activator:

```sh
sudo python3 Raspberry.Pi/deploy/activate-logbook.py --revision REVIEWED_COMMIT --activate RELEASE_ID --check
sudo python3 Raspberry.Pi/deploy/activate-logbook.py --revision REVIEWED_COMMIT --activate RELEASE_ID
```

This path permits the reviewed logbook module, its bounded observer addition in
analysis, and the web readers/assets. It verifies the prepared and baseline file
inventories, interpreter, dependencies, unchanged configuration and known units.
Other producer changes are rejected. The existing web-only activator remains
strict and is not a substitute for this analysis update.

The dispatcher derives the recovery rule from the actual changed source owners.
A logbook writer change requires fresh off-device `logbook` evidence; a change to
`web.py` requires `configuration` and `logbook`. Compatible UI or read-only context
changes require no fresh receipt. The plan reports the exact requirement before
activation, and preflight and cutover enforce it. Receipt verification does not
establish schema compatibility or physical restore readiness.

When the `logbook` component scope is required, or an analysis/web activation
requires a full recovery backup, activation additionally retains a private SQLite
online checkpoint of an existing logbook, or records and rechecks its absence.
This local rollback aid does not replace the off-device scoped backup. A `none`
rule takes no checkpoint and requires no legacy full receipt. These paths do not
migrate or restore recording databases. Full activation retains the one-hour
full recovery gate; scoped evidence cannot pass that gate.

Only `pendulum-analyze.service` and `pendulum-web.service` change commands and
restart. Each command points directly to the candidate's immutable interpreter
with isolated imports. The shared `/opt/pendulum/venv`, configuration, recording
service, environmental sensors, OLED, storage and I²C recovery are preserved.
Process identities and capture progress are checked across cutover. A failure
restores both prior commands and provenance, restarting only those two services;
any required logbook checkpoint is retained for deliberate state recovery.

Web provenance uses the existing `web-activation.json` and
`web-installed-manifest.json`; analysis uses `analysis-activation.json` and
`analysis-installed-manifest.json`, all under `/opt/pendulum`. The global source
revision continues to describe the unchanged producer baseline. Inspect actual
commands and both receipts:

```sh
systemctl show pendulum-web.service pendulum-analyze.service --property=ExecStart,DropInPaths
cat /opt/pendulum/web-activation.json /opt/pendulum/analysis-activation.json
readlink -f /opt/pendulum/web-installed-manifest.json /opt/pendulum/analysis-installed-manifest.json
```

A later full activation removes both managed overrides and reunifies the web
and analysis revisions. Its rollback restores both previous overrides and their provenance.
Separately verify advancing capture counters, fresh analysis and environment,
logbook API availability and unchanged acquisition process identity. An analysis
restart may briefly make its derived readings stale; it does not stop recording.

## Verify what is installed

For a full activation, compare the checkout and installed revisions. The
shared environment path should end in `$release/venv`. An independently
preserved raw recorder can report an earlier revision.

```sh
git rev-parse HEAD
cat /opt/pendulum/source-revision.txt
readlink -f /opt/pendulum/venv
sudo /opt/pendulum/venv/bin/python -m pip check
sudo python3 Raspberry.Pi/deploy/release_manifest.py verify "/opt/pendulum/releases/$release" --revision "$revision"
readlink -f /opt/pendulum/raw-venv
cat /opt/pendulum/raw-venv/../source-revision.txt
systemctl is-active pendulum-raw pendulum-acquire pendulum-analyze \
  pendulum-web pendulum-storage pendulum-i2c-recovery
```

Check that every listed service reports `active`. Also check
`pendulum-sensors`, `pendulum-oled` and `pendulum-motion` when their
corresponding settings are enabled. Use the
[recording checklist](SETUP_CHECKLIST.md#5-check-the-recording) to check
the dashboard and recorded files.

`/opt/pendulum/installed-manifest.json` identifies the producer baseline source,
files and dependencies; `/opt/pendulum/requirements-installed.txt` lists their
versions. For selective updates, read **Health → Pi services** or request the
[service inventory](HTTP_API.md#service-inventory). Compare each targeted
worker's installed revision with the reviewed commit. A scheduled ThingSpeak
job can be idle with the new revision already selected. Compare the three
recorder process identities before and after a continuity-preserving release:

```sh
systemctl show pendulum-raw pendulum-sensors pendulum-motion \
  -p Id -p MainPID -p InvocationID -p ActiveEnterTimestampMonotonic
```

Confirm advancing PPS and swing sequences and stable loss counters, fresh
sensor samples, and a new committed motion minute. After an acquisition
restart, confirm the durable inbox is being acknowledged and the backlog
returns to its usual range. Look at Recent deployments for the outcome of the
attempt and the affected service rows for their current revisions.
Retain the results with the acceptance record. For a full release, also verify
the local HTTP response, OLED health, GPS and chrony, and document any
authorized recording gap. If sudo is blocked, report that the
source pull or prepared release has not changed the installed application.

The `pendulum` account belongs to `dialout` and `i2c`. Configuration remains at
`/var/lib/pendulum/config.json`; recordings remain under the configured data path
(normally `/var/lib/pendulum/data`). Runtime state under `/run/pendulum` and
`/run/pendulum-i2c` is created through tmpfiles and cleared at reboot. The initial
web binding is `0.0.0.0:8080`; keep it on a trusted network.

For an individual service restart, for example:

```sh
sudo systemctl restart pendulum-web
sudo journalctl -u pendulum-web -n 50 --no-pager
```

Restarting `pendulum-acquire` pauses enrichment while `pendulum-raw` continues
recording. Restarting the raw service or rebooting can create a capture gap.
To stop recording before removing power:

```sh
sudo systemctl stop pendulum-raw pendulum-acquire
sudo poweroff
```

Wait for shutdown before disconnecting power.

## Check and adjust configuration

The Pi configuration starts with `serial_port` set to `/dev/serial0`, which the
[wiring guide](WIRING.md) reserves for GNSS timekeeping. Connect the Nano over
USB and identify its device with `ls -l /dev/serial/by-id/`. In the configuration
edit below, set `serial_port` to the Nano’s observed path and `baudrate` to
`115200`. Use the [USB device checks](HARDWARE_TESTS.md#2-os-and-peripheral-discovery)
if the device does not appear. Restart `pendulum-raw` after validation.

Use the [timekeeping guide](TIMEKEEPING.md) to configure gpsd for the receiver's
UART baud. The fresh-host helper defaults to 9600. For Nano-owned Adafruit
profile 5, use `--gps-baud 38400`.

The OLED and both environmental sensors now default to **I²C bus 1**. Existing
configuration files are preserved by the installer: set both `sensor_bus` and
`oled_bus` to `1` in `/var/lib/pendulum/config.json` when adopting the shared
wiring. With power off, move OLED Data/SDA from GPIO23 (pin 16) to GPIO2
(pin 3), and OLED Clk/SCL from GPIO24 (pin 18) to GPIO3 (pin 5), alongside
the sensors. Remove the old OLED `dtoverlay=i2c-gpio,bus=3,...` line from
`/boot/firmware/config.txt`; retain `dtparam=i2c_arm=on`. Boot and follow the
[peripheral discovery checks](HARDWARE_TESTS.md#2-os-and-peripheral-discovery).
For configuration-only changes, restart `pendulum-sensors` and `pendulum-oled`.
Explicit bus settings remain supported for installations retaining older wiring.

Set `dtparam=i2c_arm_baudrate=400000` once in the boot configuration and reboot
to use fixed 400 kHz for all three peripherals. Use `100000` for the entire bus
if physical testing shows errors; software never switches per-device speeds.

The installer also installs and starts `pendulum-i2c-recovery.service`. This
small root helper exclusively handles bus-1 recovery on the Zero 2 W; sensor
and OLED workers still run as `pendulum`. It requires the packaged Linux
`gpiod` dependency and `/dev/gpiomem`, and coordinates through a root-owned
`/run/pendulum-i2c` directory. Stop both peripheral workers before manually
installing/enabling it; the installer handles this during upgrades. Kernel
sensor/display overlays and other bus users must be absent. Review
[recovery operation and commissioning](I2C_RECOVERY.md). Unsupported hardware
reports recovery unavailable and retains ordinary driver retries.

Read the configuration without printing its token:

```sh
sudo -u pendulum /opt/pendulum/venv/bin/python -m pendulum_pi check-config \
  --config /var/lib/pendulum/config.json
```

Edit it locally on the Pi:

```sh
sudoedit /var/lib/pendulum/config.json
sudo -u pendulum /opt/pendulum/venv/bin/python -m pendulum_pi check-config \
  --config /var/lib/pendulum/config.json
```

Keep `data_dir` under `/var/lib/pendulum` and `runtime_dir` at `/run/pendulum` with the provided service units. Moving either outside those paths requires updating the units’ `ReadWritePaths` and arranging ownership first.

The dashboard can change the settings marked **Live** in the
[configuration reference](CONFIGURATION.md). For other settings, restart the
affected services. For example, restart `pendulum-raw` after changing the
Nano USB device or `pendulum-web` after changing the listener. Coordinate all
workers when moving shared paths and record any acquisition gap.

The web endpoints and their permissions are in the [HTTP reference](HTTP_API.md).

## Optional ThingSpeak diary

Follow [THINGSPEAK.md](THINGSPEAK.md) when ready to provision the channel and
write key. The separate commissioning command verifies the key with one
status-only write before enabling the hourly timer. Missing credentials or an
unverified/replaced key keep the publisher out of service. Normal installation
and updates never perform a validation write.

An update restores a previously enabled timer only when the current
configuration and key pass the local readiness check.

## Archive setup

Configure `archive_dir` and the storage service filesystem permissions using
[STORAGE.md](STORAGE.md#configure-an-archive). No destination is guessed during
installation. Compression and catalogue generation work without a destination,
but automatic deletion of sole unarchived copies remains disabled.

## GPS and chrony timekeeping

Follow [TIMEKEEPING.md](TIMEKEEPING.md) for the selected GPS/PPS primary source,
network NTP fallback, commissioning checks and current implementation limits.
The [boot configuration](WIRING.md#raspberry-pi-os-configuration) adds PPS on
GPIO17 (physical pin 11), alongside the GPS UART and shared I²C bus.

The application installer installs **neither gpsd nor chrony** and configures
neither service. Repeatable OS provisioning is a separate explicit phase: run
`python3 Raspberry.Pi/deploy/provision-timekeeping.py --check` from the Git
checkout for a read-only preflight, including during recording. Follow
[TIMEKEEPING.md](TIMEKEEPING.md#fresh-host-os-commissioning) for prerequisite
packages, the operator-measured NMEA offset and the guarded fresh-host apply
command. Never apply it to the recording Pi. gpsd and chrony are independent
OS services, not additional Python workers. Keep acquisition independent of GPS lock: a missing UTC source
must not prevent recording Nano counters. Only one service should discipline
the Pi clock; chrony replaces any other active time synchronisation daemon.

## Administrator token and network access

Monitoring, downloads and logbook entries are available to anyone who can reach
the server. Configuration changes and Nano control require an administrator
token. To read it in your SSH terminal:

```sh
sudo python3 -c 'import json; print(json.load(open("/var/lib/pendulum/config.json"))["api_token"])'
```

Paste it into the dashboard’s administrator field. The page keeps it in memory.
Set `api_token` to an empty string to disable administrative changes. Permitted
Nano parameter reads and same-origin logbook entries remain available.

HTTP does not encrypt the token or recordings. Use the server on a trusted local network; do not expose port 8080 directly to the public internet. For encrypted access through SSH, set `web_host` to `127.0.0.1`, restart `pendulum-web`, and run this on your Mac:

```sh
ssh -N -L 8080:127.0.0.1:8080 USER@pendulum.local
```

Keep that terminal open and browse to `http://127.0.0.1:8080/`. An authenticated HTTPS reverse proxy is another deployment option, but is not installed here.

## Check service health

```sh
systemctl status pendulum-raw pendulum-acquire pendulum-analyze pendulum-sensors \
  pendulum-motion pendulum-oled pendulum-web pendulum-storage pendulum-i2c-recovery --no-pager
journalctl -u pendulum-raw -u pendulum-acquire -u pendulum-analyze -u pendulum-sensors \
  -u pendulum-motion -u pendulum-oled -u pendulum-web -u pendulum-storage \
  -u pendulum-i2c-recovery -n 100 --no-pager
```

Use `sudo` for the journal if your SSH account cannot read it. Follow acquisition messages while connecting hardware:

```sh
sudo journalctl -u pendulum-raw -u pendulum-acquire -f
```

A running process does not prove valid capture. In the dashboard, check source **serial**, fresh capture, validated metadata, active recording, sensor/OLED health and advancing counters. Demo and replay are explicitly labelled and do not validate physical hardware.

Acquisition, sensors, OLED and I²C recovery have 30-second process watchdogs.
Analysis has 60 seconds. The managed units restart after failure with a
three-second delay.
[systemd service reference](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)

The web server limits concurrent downloads, streaming a fixed snapshot of complete lines so acquisition can keep writing. Storage maintenance expires only verified archived recordings according to the configured retention and budget. Unarchived recordings are preserved; if no eligible files can be removed, recording stops at the limit. See [archive setup and storage policy](STORAGE.md).
