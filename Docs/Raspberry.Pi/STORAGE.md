# Recording storage, archives and downloads

The [three recorders](SERVICES.md#process-map) have separate storage paths.

- **Nano** — `pendulum-raw` commits receipts to `nano-inbox.sqlite3`.
  `pendulum-acquire` writes and rotates measurements, diagnostics, raw evidence
  and summaries together. Storage compresses and archives closed segments,
  then expires eligible local copies. The web service exports selected segments.
- **Environment** — `sensor-history.sqlite3` retains up to two days within
  64 MiB. Enrichment joins readings to Nano receipts by boot and receipt time.
- **Case motion** — [continuous files](MOTION_LOGGER.md#continuous-recordings)
  stay outside the Nano archive and routine backup.

Derived [display history](DATA_FORMAT.md#observatory-display-history) has its
own budget and counts toward local usage. The optional [full backup](BACKUP.md)
includes the history database.

## Defaults

The [configuration reference](CONFIGURATION.md) owns all setting types, ranges,
validation and live/restart behaviour. The table below summarises storage policy
defaults. API request and download contracts are in [HTTP_API.md](HTTP_API.md).

| Setting                      | Default | Meaning                                       |
| ---------------------------- | ------- | --------------------------------------------- |
| `file_bytes`                 | 128 MiB | Rotate the set when any file reaches this     |
| `segment_bytes`              | 256 MiB | Rotate when combined recording bytes reach it |
| `segment_seconds`            | 604800  | Rotate after seven monotonic days             |
| `storage_budget_mb`          | 8192    | Local data budget, in MiB                     |
| `min_free_mb`                | 1024    | Filesystem free-space reserve, in MiB         |
| `measurement_retention_days` | 90      | Target local retention after segment closure  |
| `diagnostic_retention_days`  | 14      | Target for raw, status and Pi diagnostics     |
| `summary_retention_days`     | 1825    | Target for minute summaries                   |
| `replay_retention_days`      | 7       | Minimum age for replay archive expiry         |
| `replay_expiry_enabled`      | false   | Enable after live and restore verification    |
| `storage_interval_seconds`   | 60      | Maintenance interval                          |
| `compression_enabled`        | true    | Compress completed recording files            |
| `archive_dir`                | null    | Existing destination folder; setup required   |
| `export_max_mb`              | 256     | Maximum estimated export size, in MiB         |

Existing configurations retain explicit values, including an older 64 MiB
`segment_bytes` or 256 MiB free-space reserve. Missing settings receive defaults.
Adjust existing installations through the dashboard or configuration file.

Any rotation trigger advances the **entire set**, including `SUMMARY.CSV`.
Checks happen between received events so raw evidence and its parsed capture
stay together. Rotation can wait up to two seconds of serial receipt time for
pending PPS UTC labels. This delay and closing metadata or summary rows can
slightly exceed the rotation thresholds. A rotation does not restart the receiver
session or reset its monotonic origin. A wall-clock correction does not itself
trigger rotation.

## Background maintenance and failure policy

The enrichment worker checks free space and data-directory usage in a
background thread every five seconds, with at most one scan running. It charges
new writes against the last estimate while a scan is in progress. Recording
pauses if the estimate reaches either configured limit or is a minute old. It
resumes in a fresh segment once a recent scan shows enough headroom. Status
reports the scan age, pending state, and last scan error.

The separate `pendulum-storage` process handles successfully closed segments.
Segments with an unconsumed analysis journal are protected until the durable
SQLite cursor acknowledges the committed frontier.
Compression uses a temporary file, verifies decompressed content against the
original hash, and publishes the gzip file before deleting the original.
Metadata retains session identity, original file sizes/counts and checksums.
When compression scratch space is unavailable, complete originals can be
archived without compression so verified retention can still recover space.
Retrying maintenance does not duplicate successful transfers.

Between full checks, the worker polls the active manifest, recent acquisition
space measurements, available disk space and archive identity. A single
rotation in the same session can be processed directly once analysis catches
up. Startup, uncertain or stale observations, missed transitions, a backlog,
pressure or a changed policy, archive or backup receipt trigger reconciliation.
Normal polling reconciles at the first pass after 30 minutes. The configured
interval is the sleep after a pass finishes.

In `storage.json`, `updated_utc` records the latest check and `reconciled_utc`
identifies the last full pass. Check errors and blocked state separately.
The catalogue timestamp changes when its contents change. An idle poll
neither republishes the catalogue nor holds the exclusive export lock.

With replay expiry enabled, an intact staged batch can wait for its own
verified full-backup receipt without repeatedly reading and decompressing
the same files. A matching receipt triggers full verification before deletion.
An audit is due after six hours, measured from `replay_audit_epoch` (Unix
seconds). Changed cursor evidence and invalid audit times also require a new
check. Interrupted approved cleanup can resume independently. An installer
backup waiver never authorises replay deletion.

The local `catalogue.json` lists completed sets and file availability.
[Metadata formats](DATA_FORMAT.md#manifest-and-catalogue-metadata) define its
relationship to the immutable closed manifest and mutable lifecycle state. Expired
files remain represented in metadata, so a retained measurement set cannot
silently appear to have its original diagnostics. Long-term minute summaries
retain the original segment identity even after measurements expire. After the
summary horizon and expiry of every local file, verified archive copies retain
the identity and the empty local set can be removed from the catalogue.

Local expiry requires verified archive packages. If no archive is configured, a
destination is unavailable or verification fails, unarchived source files are
preserved. Under storage pressure, eligible archived diagnostics are removed
first, then measurements. Summaries expire only at their own age limit. Retention periods are targets, not
guarantees during pressure. Cleanup aims to reduce budget usage from the 90%
high-water mark to the 80% low-water mark while restoring the free-space reserve.
If nothing can expire, segment writing stops at the application limit and
reports a fault. Concurrent writes, temporary files and closing metadata can
briefly exceed the budget. Leave free space for maintenance and plan archive
capacity separately.

While logging is enabled, raw capture can continue until the inbox reaches
128 MiB (plus SQLite sidecars) or the free-space reserve intervenes. If a
write fails, the raw worker retries the batch in memory. Its finite queue
can overflow. After recovery, enrichment retries committed receipts from the
last saved position. Dropped input cannot be reconstructed. With logging
disabled, new observations are live only.

Storage health is published separately from capture health. Check both. A
running acquisition process is not proof that maintenance or offload succeeded.
Downloads hold a shared storage lock while streaming. Reconciliation and
rotation processing use the exclusive lock. New catalogue/export requests
receive a retryable busy response while it is held. Acquisition and causal
analysis do not wait for this lock. Maintenance preserves replay inputs until
analysis has committed its cursor; analysis closes each input before committing.
This lets live results advance while older recordings are archived or expired.
Active individual-file
downloads still represent a fixed prefix and are not atomic multi-file exports.

## Configure an archive

Use a pre-existing folder on a separately provisioned disk or mounted NAS.
`archive_dir` must not overlap the recording or runtime directory. The worker
does not mount a NAS, establish SSH credentials, or create a missing destination
root. A folder on the same SD card is not an off-device backup and will not free
filesystem space overall. Only configure a destination with suitable capacity.

For example, after mounting the archive filesystem, create a writable folder
`/mnt/pendulum-archive/recordings`, then set this in the Pi configuration:

```json
"archive_dir": "/mnt/pendulum-archive/recordings"
```

The supplied service is filesystem-restricted. Add a systemd override with
`sudo systemctl edit pendulum-storage`:

```ini
[Unit]
RequiresMountsFor=/mnt/pendulum-archive

[Service]
ReadWritePaths=/mnt/pendulum-archive/recordings
```

Arrange ownership so the `pendulum` service account can write there. Ensure the
recordings folder exists **only on the mounted filesystem**, so a missing mount
cannot redirect archive writes onto the SD card. Restart `pendulum-storage`
after configuring the destination and inspect archive status in the dashboard.
The destination keeps the Nano streams, diagnostics, summaries and original
segment manifest under `<session>/<segment>/`. New replay journals have their
own archive under `.replay/<session>/<segment>/`. The two packages use the same
segment identity and separate verified inventories. The live archive uses v2
packages. Convert restored combined archives [offline](BACKUP.md#convert-a-combined-archive-offline)
before placing them in a live archive.

### Replay archive retention

Keep `replay_expiry_enabled` false while verifying live catch-up and a full backup
restore with both archive packages. After verification, set it to true. Set
`replay_retention_days` to a higher value to keep exact replay inputs longer.
Seven days is measured from segment closure. The storage worker waits beyond
that age if the analysis checkpoint or the required backup proof is unavailable.

The storage worker submits a batch only after checking the split archives and
the durable analysis cursor. A verified full backup must restore that batch,
its analysis offsets, and its archived replay payloads before its receipt can
approve expiry. Then storage records retirement durably and removes the replay
payload. The Nano data, saved analysis state, and evidence of replay expiry
remain available. Expiry applies to replay packages inside the live archive.
Rollback originals belong in their separate migration work directories.

For local development, run maintenance alongside demo/acquisition and web:

```sh
Raspberry.Pi/.venv/bin/pendulum-pi storage --config .cache/pi-demo/config.json
```

## Summaries and analysis

The [complete summary format](DATA_FORMAT.md#minute-summary-csv) specifies all
41 columns, eligibility, missing values and fragment semantics. `SUMMARY.CSV`
stores session-relative one-minute bins of recorded measurements,
environmental statistics and quality counters. A segment boundary can split a
minute into partial rows. Summaries are derived, with nominal-counter timing
explicitly distinguished from calibrated offline analysis. They cannot replace
original captures for PPS calibration, noise analysis or later reprocessing.
Host receipt timestamps are not verified Nano event UTC.

The web export selector chooses measurements, summaries, or a full diagnostic
package by host-recorded UTC range. It includes whole overlapping **completed**
segments; records outside the requested range can therefore be present. Active
segments are available through individual-file downloads. Estimates and the
export ceiling prevent unexpectedly large packages; select a narrower range or
summaries when a request exceeds the limit. A single oversized set needs
individual-file downloads or compression; narrowing dates cannot shrink a set. Extract downloaded packages before
running analysis; preserve their session/segment directories and manifests.

```sh
pendulum-analyze /path/to/extracted-recordings --out /path/to/analysis
```

The analysis accepts an entire collection, a session directory, `catalogue.json`,
or a single segment with plain/gzip CSVs. Contiguous retained segments with the
same session and contract are analysed together. Missing segments, changed
contracts and session restarts produce separate reports linked from an index.
Logging pauses and storage-limit stops also split reports.
Source-file hashes and assembled row mappings are retained. Temporary joined
inputs require space on the **analysis host**; source recordings are unchanged.

## Hardware acceptance

Before unattended use, exercise capture plus compression/offload/downloads on
the Pi. Verify no receive-queue loss under load, remove the archive mount, fill
the test data budget, interrupt compression/transfer, reboot during recording,
and confirm safe retries and visible gaps. Power-loss durability and NAS mount
behaviour cannot be established by the host unit tests alone. Bound OS journal
usage through the Pi's journald configuration as well; the data budget covers
the recording directory, not unrelated system files.
