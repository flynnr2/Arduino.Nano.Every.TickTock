# Off-device recording backup

To deploy without a backup computer, the full installer accepts an explicit
backup waiver for one activation. See the
[first recording checklist](SETUP_CHECKLIST.md) or the
[full update instructions](INSTALL.md#activate-the-full-application).
Selective deployments enforce the [planned recovery rule](DEPLOYMENT.md#backup-rules)
and cannot use this waiver.

Make an encrypted off-device copy of recordings, archive data, station
configuration, installed software, boot files and diagnostics. The backup
takes consistent online copies of SQLite databases, including the logbook and
its audit trail. [Continuous motion files](MOTION_LOGGER.md#continuous-recordings)
under `/var/lib/pendulum-motion/continuous` need separate protection.
Keep both the restic repository and its key available for
recovery.

For deployment, the [component plan](INSTALL.md#select-a-component-deployment)
reports whether you need a full backup or specific scopes. Both the snapshot
boundary and verification must be within the last hour. Verify restorability
separately on spare hardware.

## Incremental gold recording backup

Use this backup for the original Nano measurements and source evidence. It
copies the sealed Nano packages containing `PCPS.CSV`, `PCSW.CSV`, `RAW.jsonl`,
`PI.CSV`, `STS.CSV`, summaries and original manifests. Replay journals and the
derived dashboard database belong to the separate full-recovery workflow.

Install the backup helpers from a merged Git revision as described below.
This is a helper installation and does not activate a station application
release. Initialize the archive inventory as the storage service account:

```sh
sudo -u pendulum /usr/local/sbin/pendulum-gold-backup --initialize
```

Initialization enumerates the existing version 2 Nano package acknowledgements.
It reads the package manifests and their recorded checksums without re-reading
the recording payloads. Run it while the archive is mounted. If storage is
publishing a package, initialization can be retried after that pass finishes. Legacy
combined archives can be converted in an isolated directory with the offline
converter below. Historic interrupted segments without sealed archives need a
separate recovery check against the original recordings or a full backup.

The SQLite inventory is stored as `.gold-inventory.sqlite3` in the archive root.
An entry survives local recording expiry. Newer storage releases add records
as they verify and publish packages. On older storage releases, the gold helper
finds new verified packages in the existing recording catalogue and reads only
their archive acknowledgements. That catalogue can omit locally retired
segments. After a coverage gap, an administrator can reconcile the complete
archive inventory from sealed package metadata:

```sh
sudo -u pendulum /usr/local/sbin/pendulum-gold-backup --reconcile
```

A regular backup reads the inventory and opens only the requested packages.
It also reads the current acquisition status and transfers the open segment's
committed gold-file prefixes when recording is active. Transfer holds no
storage or acquisition lock once the selected files are open.

On the backup computer choose an owner-controlled encrypted destination. The
manual client uses the existing restricted backup SSH alias and its configured
rate cap. Point the Pi's forced-key command at the dispatcher from the same
merged revision so the key can run the gold helper.

For an archive already restored and verified on the backup computer, seed the
encrypted destination locally before the first Wi-Fi run:

```sh
python3 -I Raspberry.Pi/deploy/gold_backup_client.py \
  --seed-archive /PRIVATE/VERIFIED_RESTORE/PATH_TO_ARCHIVE_ROOT \
  --destination /PRIVATE/ENCRYPTED_VOLUME/Pendulum
```

Seeded packages use the same identities and receipts as network transfers.
The regular backup fetches only the packages it still needs:

```sh
python3 Raspberry.Pi/deploy/backup_client.py --gold \
  --host YOUR_BACKUP_ALIAS \
  --destination /PRIVATE/ENCRYPTED_VOLUME/Pendulum
```

Each package is saved at
`gold-data/sealed/SESSION/SEGMENT/DIGEST/` with its original files and a local
`receipt.json`. Open prefixes are stored under `gold-data/active/`. The client
checks bytes and SHA-256 as files arrive, then publishes the package and receipt
together on that volume. On future runs it checks the receipt and file lengths
without re-reading previously saved recording payloads. An interrupted package
can be transferred again independently. These receipts establish gold backup
coverage on the destination. Full-recovery receipts still control deployment
gates and replay-retirement approval.

For a scheduled Mac backup use the encrypted-volume runner through the schedule
installer. Supply the existing image, mountpoint and Keychain service, then add
`--gold` and a separate launchd label. Use `--schedule weekly --weekday 1` for
Mondays or `--schedule monthly --day 1` for the first of the month. The gold job
stores files directly on the encrypted volume. It needs no Restic credentials.

Run frequency determines how much recent data a Pi storage failure can lose.
The inventory selects by package identity and digest, so an infrequent or
missed run still picks up older packages in the archive. Provision space for
the expected interval plus a missed run. Keep each required Nano package in
the archive until its off-device receipt exists. The storage worker may expire
local raw logs after verified archiving, so use the archive as the durable
source for monthly backups.

To test recovery, copy the recorded members of a sealed package to an isolated
directory and compare them with its receipt. Include at least one set of PPS
and swing files with its raw logs, original manifest and archive acknowledgement.
Keep the bench-generated `receipt.json` alongside the off-device inventory.
Verify the intended historic coverage before replacing an existing full backup
schedule.

## Install the Pi backup helper

After commit, merge and Git pull on the Pi, install the fixed backup commands:

```sh
bash Raspberry.Pi/deploy/install-backup.sh --check
sudo bash Raspberry.Pi/deploy/install-backup.sh --operator YOUR_SSH_ACCOUNT
```

The installer grants fixed root-owned, no-argument stream and receipt commands
for full and component backups. Component wrappers are
`pendulum-component-backup-stream` and `pendulum-component-backup-receipt`;
they accept bounded JSON on standard input and resolve registered scope names to
fixed paths. They grant no arbitrary source path or shell access. The installed
helper revision is separate from the checkout and application revisions: a Git
pull does not update helpers. After a later helper installation, inspect it with:

```sh
cat /usr/local/lib/pendulum-backup/source-revision.txt
```

## Full snapshot contents and boundary

Full and component snapshot helpers share one exclusive host lock from admission
through scratch cleanup. A second snapshot exits with status 75 before doing
snapshot work, even when the first SSH client has already disconnected. For a full
snapshot, the helper takes the shared application lock and then the shared storage
maintenance lock. Archive cleanup waits for the full copy.

Temporary SQLite copies use pinned read transactions, not raw live database/WAL
copies. Each source connection is opened and pinned under its file owner's
identity before the helper resumes privileged copying. This preserves application
ownership of WAL/SHM files that SQLite can create even for a read-only connection.
The full stream reads explicitly manifest-closed recording evidence from the
data and archive roots first. It hashes every selected source file; an exact
hash/length match with the backup computer's verified cache avoids sending that
file again. Only named evidence files and their frozen closed
manifests qualify; inactive file descriptors alone do not make an interrupted
recording immutable. Closed legacy manifests without file declarations also stay
entirely in the late pass. The shared lock prevents retention/compression changes, and
source identity, size, timestamps and ownership are checked before/during copying,
at the late boundary and after the late transfer. A changed early file aborts the
snapshot. Lifecycle, configuration, reference and other mutable JSON remain late.

After that bulk transfer, the helper pins/copies the live SQLite databases, freezes
current durable manifests and mutable JSON, and rescans every root. New segments
created during the bulk transfer are included once. Open recording files use the
selected manifest's committed byte boundaries; interrupted old recordings are
preserved in full. Process/file-descriptor checks retry selection across rotation.
Acquisition may append and rotate again during the late transfer without changing
these selected manifests, JSON bytes or journal prefixes.

`BACKUP-BASELINE.json` records the early immutable transfer times and byte/file
counts, the actual late-selection start as `snapshot_boundary_utc`, and the later
`recording_frontiers_selected_utc`. The recovery boundary conservatively precedes
all late SQLite pins and recording frontier selection. Earlier immutable evidence
already represents its contents at that boundary. This ordering does not alter
the one-hour snapshot/verification gate or renew previously captured live state.
The remaining live-state transfer, semantic verification and encrypted readback must still
finish within the gate. This is a rolling recovery snapshot, not an atomic image
of every OS file; physical spare-Pi validation remains separate.
The Pi snapshot runs at the lowest CPU priority with idle I/O scheduling so
recording and environmental sampling take precedence over bulk backup work.

## Capture and verify a full backup

On the backup computer install Python 3.11+ and restic. From the repository
root, run:

```sh
python3 Raspberry.Pi/deploy/backup_client.py \
  --host YOUR_SSH_ACCOUNT@YOUR_PI \
  --destination /PATH/TO/Backups/Pendulum0 \
  --password-file /PRIVATE/PATH/pendulum-backup.key \
  --publish-receipt
```

The client creates an owner-only random repository password if absent. Keep that
key securely: it is required to decrypt the repository. Temporary verification
copies contain credentials, so use an encrypted local volume with restricted
access. The encrypted restic repository deduplicates successive snapshots. No
forget/prune policy is enabled: no backup generation is deleted automatically.

### Reuse previously verified files

Full backups automatically keep a disposable, owner-only
`DESTINATION/closed-recording-cache` on the same encrypted volume as verification
work. Its index contains closed recording evidence and regular files from the
fixed `/opt/pendulum` application tree in a successfully verified snapshot. This
includes release code, virtual environments, rollback baselines and saved local
checkpoints. Before reuse, the client checks cached hashes and the Pi independently
hashes the actual selected source bytes. Changed or new files are transferred.
Application metadata and symlinks are selected afresh; a matching frozen JSON
payload may reuse its bytes while keeping the newly selected ownership and times.
Live data databases always use fresh pinned online copies. Active recordings,
configuration, other mutable state, interrupted segments and legacy segments
without declared file inventories remain in the ordinary snapshot path.

The full helper takes a shared lock on the existing, validated root-owned
`/opt/pendulum/install.lock` before taking the shared storage lock. Managed
installation and activation use that inode exclusively. Prepare a release before
starting its backup, then activate after verification; installation attempts while
a backup is protected cannot acquire the exclusive lock. The helper neither
creates the lock inode nor archives its transient contents. Regular application
files stay in the late snapshot phase, with source fingerprints checked during
copy or reuse and again before completion. Data/archive roots configured inside
the application tree remain outside application reuse.

The first run can seed a missing cache from `last-verification.json` and its
existing encrypted restic snapshot. It restores that snapshot locally, verifies
its complete contents and matches the manifest against the receipt before
caching any evidence. An existing recording-only cache is upgraded once from the
same verified full snapshot; older regular application entries do not require a
new archive format. The cache records its application-inventory capability only
after a verified index is written. If no usable seed exists, the run captures all
source bytes. This does not refresh the old receipt or its live-state boundary.

The wire format uses a version 2 manifest only when it omits matching recording
or application payloads, with explicit `BACKUP-REUSE.json` inventory. The client supplies those
bytes from its hash-checked cache, verifies the complete restored tree, and
repackages it as a complete version 1 archive before encrypted storage. Each
saved snapshot restores independently with the ordinary commands below; neither
the cache nor an older snapshot is required. The archived reuse inventory is an
audit record, not an external dependency. Cache objects can be hard-linked into
the isolated restore tree on the same encrypted filesystem. Neither semantic
verification nor packing writes or chmods these links; both still hash their
contents. Unsupported hard links fall back to a checked copy. The archive retains
the captured source metadata independently of the cache objects' private modes.

Missing or damaged cached objects are omitted from the request, so the Pi sends
their bytes normally. Invalid cache metadata or unavailable cache storage falls
back to a full transfer. Corruption discovered after omission aborts the run
without publishing a receipt. Use `--no-reuse` to force a full capture and rebuild
the cache. The cache can also be removed while no client is running; it contains
derived copies only. Cache refresh follows verified receipt publication and
cannot invalidate it. Refresh removes only unreferenced derived cache objects;
source evidence and encrypted backup generations are never pruned.

The fixed stream helper accepts optional bounded JSON on standard input, never
arbitrary file paths or command arguments. Only its own closed-evidence inventory
and fixed application-tree regular files can be omitted. Requests are limited to
16 MiB and 100,000 entries, with a bounded
transport deadline. Install the new helper through Git before using reuse; an old
helper can still send a complete archive and the new client accepts it. Old
clients continue to receive complete archives from the new helper.

### Verification and progress

The client extracts each capture once and verifies its file inventory, hashes,
SQLite integrity, journal replay boundaries and enriched CSV samples. It hashes
the captured stream during extraction. After restic stores it, the client streams
the authenticated decrypted archive back into SHA-256 and requires an exact
match. Reused captures are repacked with hashes checked while writing, preserving
source file and symlink ownership, permissions and timestamps. The exact archive
match ties the semantic checks to the recovered repository bytes, avoiding a
second plaintext archive, extraction and repeated database/journal checks.
Compressed replay journals are read once through EOF, checking the exact cursor
line ending during that same pass and retaining gzip trailer/CRC validation.

The `progress.json` file in the chosen backup destination shows the current
phase and status; per-run
`reports/*.events.jsonl` preserve phase transitions and updates every 15 seconds
during long phases. Capture and encrypted readback include byte counts and average
rates. Pi-side capture logs identify source reading, reuse, SQLite snapshotting
and late transfer, with periodic progress. Reports include client and Pi
`phase_seconds`, complete `archive_bytes`, separate closed-recording and
application reuse counts, total reuse, cache hard-link/copy counts and
`boundary_to_verified_seconds`. The compatible `transport_bytes` field and explicit
`transport_tar_bytes` count the decoded tar, not compressed SSH traffic.
`ssh_wire_received_bytes` and `ssh_wire_sent_bytes`, when OpenSSH supplies them,
count protocol traffic for the successful capture connection only; unsuccessful
attempts remain visible in the capture log and total elapsed time. Compression
requested and negotiated receive algorithms are reported separately. A failed
phase preserves the previous
verified receipt. A verified report does not imply that it is still within the
one-hour deployment gate; the deployment planner checks that separately. The
report's gate-readiness and margin fields are advisories computed from the exact
time interval; the original Pi snapshot and verification freshness checks remain
unchanged, with no waiver or timestamp renewal.

Reuse saves Pi-to-backup-computer transfer, while the Pi still reads and hashes
eligible source files. Materializing and repacking also take local I/O. Measure
complete runs and their time after the live-state boundary on the installed
hardware before relying on a particular speed improvement. Acquisition retains
priority throughout.

All capture and receipt SSH connections disable terminal allocation, forwarding
and connection multiplexing, use the existing host authentication policy, and send an SSH
keepalive every 15 seconds with at most three unanswered probes. A dead network
connection therefore fails instead of holding the backup lock indefinitely once
the Mac is awake and running. Connection setup has one attempt with a 10-second
timeout. The client makes at most three capture attempts. SSH transport failures
(status 255) wait two or four seconds before retrying. A Pi snapshot already in
progress (status 75) waits 30 or 60 seconds to allow the earlier helper to finish
cleanup. Each attempt uses a separate temporary file and discards failed partial
streams before retrying. Other helper failures, corrupt archives, and verification
failures are not retried.
The destination lock covers all attempts and verification, and a failed capture
does not replace or publish the previous verified receipt. Attempt diagnostics
are retained in `DESTINATION/reports/*.capture.log`.

Full captures request native SSH compression by default to reduce the remaining
SQLite, JSON and text transfer. The received archive is still the same ordinary
tar, and every source, restore and repository hash check remains required. Scoped
captures and receipt connections keep compression off. Use
`--no-ssh-compression` on the client or native encrypted-volume runner for a
controlled comparison or a CPU-limited link. Check the negotiated algorithm and
wire counts as well as elapsed time; a requested option alone does not prove
compression was enabled by the server. Backup connections carry only the fixed
trusted backup command, with no forwarded traffic or shared SSH session.

Only a completed semantic verification and exact encrypted readback allow the
root-owned receipt to be published for the dashboard and activation gate. This is
software recovery validation, not a spare-device boot or hardware acceptance test.
Representative causal replay and offline result comparisons are additional release
qualification checks, performed against isolated copies.
Retained historical cursors can refer to the older RAW journal format. Verification
uses that journal only when preserved manifests explicitly declare the old format;
it never substitutes RAW for a missing declared ANALYSIS journal. Receipts report
the verified historical RAW cursor count separately. No enrichment is reconstructed.

## Separate the backup SSH identity

Generate a dedicated SSH key on the backup computer; keep its private key there.
For unattended access, use a separate host alias and explicit identity rather
than an interactive agent's current keys. Keep existing monitoring identities
separate. On macOS, Keychain can unlock interactive management keys; the Pi
continues to use standard OpenSSH public-key authentication.

The optional Git-managed dispatcher `Raspberry.Pi/deploy/backup_ssh.py` permits
only the fixed full, component and gold backup commands. After pulling
the merged revision on the Pi, a dedicated key can use an `authorized_keys`
entry such as:

```text
restrict,command="/usr/bin/python3 -I /PATH/TO/CHECKOUT/Raspberry.Pi/deploy/backup_ssh.py" ssh-ed25519 PUBLIC_KEY_HERE backup-computer
```

It rejects shells, additional arguments, and command substitutions. The existing
root-owned helpers and their narrowly scoped sudo rules remain responsible for
snapshot and receipt handling. No capture service restart is needed to add this
SSH entry. Pin the Pi host key and test a rejected shell as well as successful
backup access before switching the schedule.

## Encrypt temporary copies on a Mac without FileVault

The restic repository is encrypted, but full verification also creates decrypted
temporary trees. An optional native macOS runner confines the repository,
credentials and all temporary copies to an encrypted APFS disk image. Create a
private encrypted sparsebundle and a dedicated mountpoint. Store its random
unlock password as a login-Keychain generic password, with the current account
name and a chosen service name; grant access only to the native `security` tool.
Do not place passwords in command arguments or logs. Keep an independently
recoverable copy of the image and repository secrets off that computer.

When preparing the macOS schedule, add the following to the normal installer
arguments (the password file must be inside the mount but outside destination):

```sh
--image /PRIVATE/BACKUPS/pendulum.sparsebundle \
--mountpoint /PRIVATE/MOUNTS/pendulum \
--keychain-service org.example.pendulum.backup \
--state-directory /PRIVATE/BACKUPS/pendulum-scheduler
```

The runner verifies encryption and exact image/mount identity, reads the unlock
secret from Keychain directly into `hdiutil` standard input, and mounts without
opening Finder. Mounts must enforce normal file ownership, and the volume is
excluded from Spotlight indexing. It detaches only a mount it created, including after failure.
The schedule holds idle sleep off for that run. Its logs and working directory
stay outside the mount so launchd can start while the image is unmounted.
A logged-in user with an accessible Keychain is required; this is not a boot
service. FileVault also requires a disk unlock after reboot. Keep the old backup
repository and schedule until the first replacement-host backup has been
restored from encrypted storage and verified; then disable the old schedule.

## Capture the required component scopes

Read the deployment plan's `backup_requirements` first. For a plan requiring both
registered scopes, run the same client on the backup computer:

```sh
python3 Raspberry.Pi/deploy/backup_client.py \
  --host YOUR_SSH_ACCOUNT@YOUR_PI \
  --destination /PATH/TO/Backups/Pendulum0 \
  --password-file /PRIVATE/PATH/pendulum-backup.key \
  --scopes logbook,configuration \
  --publish-receipt
```

Request the scopes named by the plan. Omitting `--scopes` retains the full backup
workflow and its recording/journal verification. Scoped capture uses an online
SQLite copy opened under the source owner's identity and a stable configuration
copy. It verifies exact artifact coverage, hashes, supported SQLite schema and
integrity, then stores the archive in restic and requires an exact authenticated
decrypted readback before publishing evidence. Databases with analysis replay cursors
require their journal dependencies and cannot use this limited SQLite scope. A
`history.py` change therefore requires a full backup while retaining a selective
web or analysis/web restart when the activation contract permits it.

A not-yet-created optional logbook is recorded explicitly as absent. Acceptance
rechecks that it remains absent; a first creation requires new evidence. A source
recorded as present must still exist. Missing required configuration, unsupported
database schemas, symbolic links and unexpected archive contents fail closed.

Root-owned scoped receipts live under
`/var/lib/pendulum/component-backup-status/<scope>.json`; they never replace
`backup-status.json` or satisfy the full recovery gate. A fresh full receipt can
satisfy component requirements only when it includes explicitly verified
`component_coverage` for the required sources. Older full receipts without that
coverage are insufficient for the component rule. Client reports keep
`last-component-<sorted-scopes>-verification.json` separate from the full
`last-verification.json`.

The deployment planner reports `backup_status` as `ready` or `required` without
capturing data. Obtaining a valid receipt does not change its reviewed plan ID.
Selected activation preflight and the final cutover both recheck the requirements.
Direct web/logbook activation commands use the same component dispatcher and gates.
When the required scope includes the logbook, or an analysis/web activation
requires a full recovery backup, activation also retains a local checkpoint as a
rollback aid; that same-card copy is separate from off-device recovery evidence. A `none` rule requires no backup receipt or checkpoint.
These checks do not start a backup job, automatically restore data or prune backups.

## Prepare a macOS backup schedule

Use the included user LaunchAgent installer for ongoing backups on the Mac.
It defaults to **daily at 10:00 local time**, with `RunAtLoad` false. Begin daily
because a full verified Pi snapshot can take a long time. The client lock prevents
overlapping backups; no scheduler can make a slow run finish within its interval.

Use a stable source checkout and absolute paths. For example, replace every
example path and SSH account before running:

```sh
/ABSOLUTE/PATH/python3 Raspberry.Pi/deploy/install-backup-schedule.py \
  --host YOUR_SSH_ACCOUNT@YOUR_PI \
  --destination /PATH/TO/Backups/Pendulum0 \
  --password-file /PRIVATE/PATH/pendulum-backup.key \
  --client /ABSOLUTE/CHECKOUT/Raspberry.Pi/deploy/backup_client.py \
  --python /ABSOLUTE/PATH/python3 \
  --restic /opt/homebrew/bin/restic \
  --dry-run
```

Python must be 3.11 or newer. Supply the restic path present on your Mac; Intel
Homebrew commonly uses `/usr/local/bin/restic`. The generated job gives launchd
an explicit absolute search path containing that executable's directory and the
system SSH/tools directories. Passwords remain in an owner-only file outside
both the checkout and backup destination; no credential contents enter the plist.
SSH authentication and the Pi's fixed helper authorization must already work
without interactive prompts.

Remove `--dry-run` to write the validated plist at
`~/Library/LaunchAgents/com.flynnr2.pendulum-backup.plist`, create the private
backup/log directories with mode `0700`, and create owner-only log files under
`DESTINATION/scheduler-logs`. Repeating the command replaces the same schedule;
it never loads a job or runs a backup. The installer checks the plist with
`plutil` and prints the exact explicit activation command. When ready, run:

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.flynnr2.pendulum-backup.plist
```

This loads the schedule for the logged-in user, without an immediate backup.
For a changed schedule that is already loaded, unload the old job before loading
the replacement:

```sh
launchctl bootout gui/$(id -u)/com.flynnr2.pendulum-backup
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.flynnr2.pendulum-backup.plist
```

The generated job publishes a receipt only after the client's complete restore
verification succeeds. Check the `last-verification.json` receipt in the backup destination and the private
logs to confirm successful backups; a loaded scheduler is not verification.
After measuring successful runtime, rerun the installer with `--schedule hourly`
to schedule at minute zero each hour, or add `--minute 15` for another minute.
For a different daily time use `--hour H --minute M`. Reload explicitly afterward.
To stop scheduling, use the `launchctl bootout` command above.

A scheduled run uses `caffeinate -i` for the duration of the backup client to
prevent idle system sleep during capture and verification. This does not wake
the Mac, prevent forced sleep or lid closure, or keep it running while powered
off. For a manual run, prefix the client command with `caffeinate -i` when the
backup computer is a Mac. A LaunchAgent runs while its user is logged in. A
loaded calendar job may run a missed event after wake;
multiple missed events coalesce. With `RunAtLoad` false, a fresh login does not
itself trigger a backup. A sleeping/unreachable Mac cannot meet a guaranteed
hourly objective; use an always-on NAS if that is required. Monitor the last
successful snapshot boundary. Failed runs preserve the last verified receipt.

To recover a particular snapshot without touching the live Pi:

```sh
restic --repo /PATH/TO/Backups/Pendulum0/repository \
  --password-file /PRIVATE/PATH/pendulum-backup.key snapshots
restic --repo /PATH/TO/Backups/Pendulum0/repository \
  --password-file /PRIVATE/PATH/pendulum-backup.key \
  dump SNAPSHOT_ID snapshot.tar > /NEW/ISOLATED/PATH/snapshot.tar
```

Restore into a new empty directory; never extract over the live recordings.
`BACKUP-MANIFEST.json` records every byte hash and original ownership/mode, and
`BACKUP-BASELINE.json` records the host, package inventory and recording boundaries.
Symlinks in the installation/OS snapshot belong to that Pi; do not execute the
restored environment on the backup computer. Data analysis uses an independent
computer environment and separate derived-output locations.

### Convert a combined archive offline

Extract an older snapshot into a private isolated directory. From a current
project checkout, run the converter with a new output directory.

```sh
PYTHONPATH=Raspberry.Pi python3 Raspberry.Pi/deploy/migrate-replay-archives.py \
  --restored-tree /NEW/ISOLATED/PATH/restored \
  --output-dir /NEW/ISOLATED/PATH/converted
```

The converter checks the restored inventory, copies the data into v2 Nano and
replay packages, and verifies the resulting backup tree. It records the original
backup manifest hash and converted segment inventories in
`BACKUP-REPLAY-CONVERSION.json`. Keep the original snapshot and extracted tree
as recovery evidence. A converted tree still carries the application version
captured in the old snapshot. Install a current split-archive release before
starting Pi services against the converted data.

For a standalone copy of a restored archive directory, pass `--archive-root`
in place of `--restored-tree`. This mode verifies the packages and preserves the
original segment manifests and member bytes.
