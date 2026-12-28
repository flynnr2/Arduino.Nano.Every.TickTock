# Pi deployment reference

Use the [update checklist](INSTALL.md) for commands and the
[service map](SERVICES.md#which-changes-require-a-full-release) to see which
recorders a change can interrupt.

## Release preparation

Each prepared release has its own environment under
`/opt/pendulum/releases/RELEASE_ID/`. Preparation builds `pendulum-pi[hardware]`
and `pendulum-runtime-support` from the reviewed Git checkout. The latter
supplies the same `air_density` and `operator_context` modules used offline.
Their live APIs use the standard library. Scientific analysis runs on the
workstation.

- **First installation** resolves compatible [dependencies](../../Raspberry.Pi/pyproject.toml).
  `sudo bash Raspberry.Pi/deploy/install.sh --install-prerequisites` installs
  `python3-venv`, `python3-dev`, `build-essential`, `i2c-tools`, `libjpeg-dev`
  and `zlib1g-dev`. Allow space for the environment,
  retained wheels and a temporary build directory.
- **Ordinary update** pins installed runtime versions. The installer can
  [reuse verified third-party wheels](../../Raspberry.Pi/deploy/prepare_wheels.py)
  when Python, platform, package definitions and the dependency inventory match.
  It rebuilds both project packages in a disposable environment. Matching pip
  and setuptools versions can still require network access. Unsupported reuse
  falls back to a conventional build. Integrity failures stop preparation.
- **Rebuild** with `--prepare-only --rebuild-dependencies` to bypass reuse
  while keeping runtime pins. **Upgrade** with `--prepare-only --upgrade-dependencies`
  to resolve new compatible versions. Choose one option. Review the candidate’s
  `requirements-installed.txt` and `manifest.json` before activation.

Preparation checks imports, runs `pip check` and validates the configuration.
The deployment directory records the original pins in `baseline-constraints.txt`
and the upgrade decision in `dependency-policy.json`. The manifest covers
source, units, installed files, retained wheels, Python, platform and package
versions. Generated Python bytecode is excluded.

The installer copies existing station settings. To change the derived history
budget during preparation, add `--history-max-mb 2048` (8–4096 MiB). Prepare
again if the live configuration changes before activation.

## Selective updates

The [planner](../../Raspberry.Pi/deploy/deploy-components.py) compares the
candidate with each service’s installed release. It checks source and runtime
inventories, service commands and managed overrides. Missing or inconsistent
provenance can block planning. Incompatible changes can require a full release.

The following limits apply in addition to the [route table](SERVICES.md#changes-that-can-use-a-smaller-release).

- **Acquisition** accepts checked GPS diagnostics and environment calculations.
  The independent raw recorder keeps writing while enrichment closes its
  segment and catches up. Activation checks closure and journal progress.
  Acknowledgements, formats, GPS transport and clock discipline require a full
  review. This route cannot replace either I²C recorder in the same operation.
- **Analysis** allows compatible discovery hints, reconciliation every 60–300
  seconds, an idle wait of 0.25–2 seconds and the supported logbook observer.
  The transaction loop, replay position and published data must stay compatible.
- **Storage** allows compatible live-input detection and reconciliation every
  60–1,800 seconds. Activation drains the worker, preserves archive permissions
  and checks fresh status. Retention, deletion, archive verification and format
  changes require a full release.
- **ThingSpeak** allows precision changes to existing fields and additional
  eligibility checks. Activation waits for an active upload to finish and
  checks the timer state and schedule. The next run uses the new release.
- **Shared peripheral code** gets a function-level comparison on the Pi.
  This can isolate OLED changes from sensor sampling.

A selective check and activation each repeat the plan under the installation
lock. A changed route or mismatched `--expect-plan` stops the operation.
For a full release the dispatcher hands over to the installer, which takes
the lock and verifies its inputs again. The installer’s `--check` validates
local inputs only.

For dashboard and analysis changes, confirm that the live plan shows
`capture_mode: preserve`. The raw recorder can stay pinned to its installed
release even when the plan uses the full installer to update other services.
Optical calibration uses a separate analysis-side database. The raw service
continues writing receipts while enrichment switches releases and catches up.

## Backup rules

The [component registry](../../scripts/components.py) combines requirements
from changed source owners. A worker can require a full snapshot even when
only that worker restarts. Read `backup_status.next_step` in the live plan.

- **None** for compatible static assets, logbook UI, read-only runtime context,
  GPS reporting, enrichment, OLED or ThingSpeak payload changes.
- **Component** for logbook writes (`logbook`) and web backend changes
  (`configuration` and `logbook`). Use the [specified scopes](BACKUP.md#capture-the-required-component-scopes).
- **Full** for history, analysis scheduling, storage, sensor or motion recorder
  changes and full releases. The [full installer](INSTALL.md) accepts a one-time
  `--skip-recovery-backup` waiver. Selective updates enforce the plan’s rule.
  Recorder interruptions require separate authorisation.

Use `backup_status.next_step.action` to decide what to do.

- `no_backup_required` or `reuse_verified_receipts` means no new backup is needed.
- For `capture_backup`, use the command arguments in `next_step.argv` on the
  **backup computer**. Substitute the SSH account and host, destination and
  password file. Keep the listed scopes and `--publish-receipt`. Run the live
  plan again on the Pi and check for `ready`.

Both the snapshot boundary and verification must be within the past hour.
A [full receipt](BACKUP.md#capture-and-verify-a-full-backup) covers component
scopes only with verified `component_coverage`. Scoped receipts cannot satisfy
a full requirement. Refreshing a receipt alone preserves the plan ID.

A selective analysis update requiring full or logbook evidence also keeps
a local SQLite checkpoint of the logbook or confirms its absence. This aids
rollback. The off-device evidence requirement still applies.

### Without a backup station

A selective route that requires a receipt must wait or be replaced by a
separately reviewed [full activation](INSTALL.md#activate-the-full-application).
The selective plan omits `recorder_modes`. Review the [full release impact](SERVICES.md#which-changes-require-a-full-release)
and schedule the extra service restarts before switching routes.

Use the full installer’s one-time waiver without any gap flags unless you
have explicitly approved an interruption. If a running recorder needs
replacement, the installer stops before cutover and identifies the required
flag. Review that interruption before retrying. The installer records the
waiver in its rollback directory. It leaves backup receipts unchanged and
cannot authorise [replay expiry](STORAGE.md#replay-archive-retention).

## Offline plans and command aliases

Compare saved manifests on the workstation. Supply the active overrides for
the services being compared.

```sh
python3 Raspberry.Pi/deploy/deploy-components.py \
  --baseline-manifest PRODUCER_MANIFEST --candidate-manifest CANDIDATE_MANIFEST \
  --service-manifest web=WEB_MANIFEST --service-manifest analyze=ANALYSIS_MANIFEST
```

Offline plans compare inventories only. Use the live Pi for source compatibility,
service identity, readiness checks and activation.

The older `activate-web.py` and `activate-logbook.py` commands under
`Raspberry.Pi/deploy` dispatch to `web` and `analysis-web` respectively.
Both take `--revision COMMIT --activate RELEASE_ID` with optional `--check`
and enforce the same recovery rules as the planner.

## Recorder checks

The [continuity checks](SERVICES.md#how-to-check-a-proposed-release) compare
preserved process identities and measurement progress through activation and
rollback. Allow the motion minute covering the change to close.

A full update checks recovery before changing peripheral services and after
starting the helper. On a receiver with all peripheral services disabled,
activation leaves the helper disabled. The preflight still checks for
unfinished driver restoration. Selective updates check the buses used by
active targets. I²C-1 recovery requires a healthy worker, current watchdog
heartbeat and idle status for that invocation. For I²C-0 motion, an existing
recovery report must be idle and clear of errors, attempts or pending restores.
A [dedicated reservation](I2C_RECOVERY.md#dedicated-motion-recovery) requires
that report. Resolve any incident before retrying.

## Release provenance and rollback

Under `/opt/pendulum`, `venv`, `source-revision.txt`, `installed-manifest.json`
and `requirements-installed.txt` describe the shared baseline. Raw capture
uses `raw-venv`. Managed systemd overrides select individual releases, with
matching receipts and manifest pointers such as `web-activation.json` and
`web-installed-manifest.json`. Keep every referenced release. A full update
can preserve earlier raw, environmental and motion releases.

To investigate a revision mismatch, use the `release` and `revision` values
from the [update checklist](INSTALL.md). Verify the candidate, check the
shared environment, then compare the raw release and web command.

```sh
sudo python3 Raspberry.Pi/deploy/release_manifest.py verify "/opt/pendulum/releases/$release" --revision "$revision"
sudo /opt/pendulum/venv/bin/python -m pip check
readlink -f /opt/pendulum/raw-venv
cat /opt/pendulum/raw-venv/../source-revision.txt
systemctl show pendulum-web.service --property=ExecStart,DropInPaths
```

Full activation waits up to 15 minutes for storage to drain and checks its
exit before stopping the affected workers. A failed switch restores the prior
environment, units, configuration and release records. Selective rollback
restores the targeted commands and receipts. If restoration fails, inspect the
reported rollback directory and service state before retrying.

Application rollback cannot undo database migrations or replace missed samples.
Keep the optical calibration database with station backups. An older enrichment
release that reads calibration only from raw receipt settings cannot apply
revisions from this database to new receipts. Enriched records already carry
their geometry. Use a compatible analysis checkpoint when rolling back to a
release that predates configurable optical motion estimates.
Use [backup recovery](BACKUP.md) for saved state. Check each service’s installed
revision and fresh evidence after either outcome. Deployment history records
the attempted revision even when rollback succeeded.
