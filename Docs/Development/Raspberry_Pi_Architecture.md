# Capture and saved-result architecture

Acquisition records captures. A separate causal analysis worker follows
the durable journal and publishes one result for the dashboard, OLED and
ThingSpeak.

```mermaid
flowchart LR
    Nano --> Raw[Independent serial recorder]
    Raw --> Inbox[(Durable Nano inbox)]
    Inbox --> Capture[Protocol validation and enrichment]
    Sensors[Timestamped sensor history] --> Capture
    Capture --> Journal[Durable capture files and analysis journal]
    Journal --> Analysis[Independent causal analysis]
    Analysis --> SQLite[Saved state, cursor and sampled history]
    SQLite --> Consumers[Website, OLED and ThingSpeak]
    Journal --> Backup[Verified off-device evidence copy]
    Backup --> Offline[Workstation historical analysis]
    Offline --> Prepared[Validated prepared response artifact]
    Prepared --> Viewer[Standalone offline HTML viewer]
```

## Services and responsibilities

The station runs dedicated services alongside the bounded I²C recovery helper. The
retrospective saved-view worker is retired; historical computations are offline.

- `pendulum-raw` owns the serial port, timestamps incoming lines and fragments,
  and commits their bytes to `nano-inbox.sqlite3` in bounded batches. It opens
  the port exclusively and accepts generation-bound command requests over a
  local socket. The raw process runs from its own pinned release.
- `pendulum-acquire` reads committed receipts in order, validates metadata,
  handles command acknowledgements, joins sensor history and writes the
  coordinated recording. A small independent
  heartbeat reports receive activity and queue occupancy while recording waits
  for disk. Disk synchronization and free-space accounting durations are exposed.
- `pendulum-sensors` records timestamped sensor snapshots in
  `sensor-history.sqlite3` and publishes current sensor health. As-of joins use
  the most recent snapshot preceding a capture receipt, within the same Pi boot.
  The journal retains up to two days, bounded by 64 MiB; pressure can shorten
  that horizon. Joined readings are retained in capture and analysis records.
  The worker prunes at most 2,048 expired snapshots per tick. At startup
  and after bus recovery, it discards the first BMP280 conversion and waits
  at least 100 ms before publishing a fresh pressure reading.
- `pendulum-motion` records SEN0405 case motion independently of Nano receipt
  and environmental sampling. The motion and sensor services can each stay on
  their own verified release during a full application update. Only a change
  affecting a recorder requires replacing it. The installer excludes preserved
  services from both the activation and rollback lifecycle commands.
- `pendulum-analyze` follows `ANALYSIS.jsonl` in recording order. It owns the PPS
  clock, 300-period mean, causal forecast and history. Results, complete model
  state and replay offsets are saved in one SQLite transaction per batch.
  The worker polls open and unconsumed journals. It removes a closed journal
  from routine polling only after the committed cursor reaches the end.
  Startup, a changed recording marker or session, recovery after an error
  and a five-minute interval trigger ordered discovery. A hint can trigger a
  scan but only a manifest can establish the committed byte count. An
  unreadable manifest for a known pending input stops advancement. Unrelated
  unreadable legacy metadata is counted in `health.unreadable_manifests`.
  Discovery retains only the metadata needed for ordering and replay. The
  worker serializes one rollback snapshot just before the first change to
  a batch and decodes it only on failure. Idle polls need no model copy.
- `pendulum-web` reads saved results and bounded history queries. Its six tabs
  are Overview, History, Cycle shape, Configuration, Data & storage and Health.
  Cycle shape uses the live median optical-motion profile already present in
  normal status updates, without separate queries or retrospective fitting.
  Detailed response preparation and viewing stay offline; `/api/response` is
  absent and returns 404. Existing restricted configuration/command interfaces
  remain available, and downloads remain bounded.
  The Health tab reads a separate cached service inventory. One unprivileged
  background probe covers station workers, timed jobs, gpsd and chrony.
- `pendulum-oled` reads the same saved measurements and current health.
- `pendulum-storage` compresses, archives and retires completed segments only
  after analysis has acknowledged their committed journal frontier.
- `pendulum-i2c-recovery` is a separate privileged helper for bounded sensor/OLED
  bus recovery; it does not own scientific analysis or serial capture.
- The optional `pendulum-thingspeak` timer reads the same saved result and
  uploads the latest eligible point approximately hourly. Failed network requests
  cannot block capture or analysis; the next timer invocation tries the latest
  eligible result. There is no upload backlog or immediate retry.

Analysis and web services have lower scheduling priority than capture. All services still share the Pi's CPU, memory and storage.

## Time, durability and recovery

The inbox uses SQLite WAL and FULL synchronization. A durable segment manifest
pairs the consumed inbox position with committed output lengths, metadata,
sequence counters, monotonic origin and pending PPS labels. Only then can the
serial owner reclaim those input rows. The dedicated `nano-session.json` pointer
keeps this manifest discoverable through rollback and retention. When restoring
an earlier database snapshot, the writer allocates new receipt IDs above the
last committed output position. On restart the worker resumes in a new
segment of the same recording session and replays any pending input. A changed
connection or boot starts a fresh continuity interval. Commands never replay.
The inbox has a 128 MiB database limit, plus SQLite sidecars. A prolonged
outage can exhaust that limit or the free-space reserve. Check
`/run/pendulum/nano-receiver.json` for journal errors, the latest committed
input ID and serial drops even when the enrichment service is stopped.

Each analysis input contains validated capture values, nominal counter frequency,
Pi monotonic/UTC receipt times, boot/session identity, environmental evidence,
loss counters and the measurement configuration effective at that processed
capture frontier. Raw bytes and existing canonical CSVs are also retained.

`committed_bytes` in the manifest advances only after coordinated files have
been synchronized and the manifest published durably. Analysis reads no bytes
beyond this frontier. A complete-looking unsynchronized line is not sufficient.
The default synchronization interval remains two seconds. Received and written
captures can therefore precede durable storage; a sudden power loss can lose
that unsynchronized tail.

The analysis worker normally collects work every second and catches up in
bounded batches of 128 inputs. The shorter polling interval leaves margin inside
the ten-second result freshness limit for recorder sync and storage-lock delays.
Model state, sampled history/minute summaries and replay offsets commit together
with SQLite FULL synchronization. A failed
batch rolls back and retries from its preceding model state. A worker restart
continues its exact saved PPS/mean/forecast state. A new capture session starts a
fresh clock and forecast; eligible recent mean checkpoints can provide the
existing provisional priming behaviour after a new acquisition session.

Replay evaluates freshness and forecasts at capture receipt time. A processing
pause therefore delays publication rather than introducing a stale observation
into otherwise continuous measurement history. Genuine capture loss, silence,
calibration changes and recording boundaries still affect validity. No gaps are
filled with invented measurements or interpolation.

Runtime JSON snapshots are published by atomic replacement. Readers sample the
freshness clock after reading independent snapshots or acquiring a diagnostic
cache lock; an explicit observation cutoff remains fixed. If capture rotates
between status and analysis reads, the combined reader retries capture once and
still masks measurements when their boot or recording session does not match.
The OLED also samples its rendering time after reading combined status.

Web workers share a file lock for settings updates and command queue bounds.
HTTP reads never queue historical response work. Serial readiness checks and
reconnects share a connection lock; commands retain the generation validated by
acquisition throughout queueing.

Capture health, the recorder's written/durable frontier and the analysis frontier
are separate. Status exposes received candidates, queue occupancy, written and
committed capture identities, result time and processing lag. A received candidate
has not yet passed protocol validation. Result timestamps remain Pi receipt time,
not exact Nano edge UTC. Offline retrospective phase analysis remains a separate
method from the causal estimator and identifies its durable capture frontier.

## Storage and compatibility

The history writer uses `observatory-history.sqlite3` schema 4 and can
upgrade versions 1–3 in place. `analysis_state` and `analysis_offsets` store
the recoverable model and consumer progress. Model state uses versioned JSON containers; incompatible
models fail explicitly rather than skipping records with a fresh estimator.

Historical plots continue to sample routine estimates every ten seconds, with
validity transitions retained. The forecast's recent 120-result buffer is also
checkpointed; it is not a complete historical forecast table. Existing history
and older recordings are not automatically recomputed. The new replay journal
is generated from installation onward and follows measurement retention, with
verified archival required before local expiry.

Live History ranges refresh only while both the History tab and browser page
are visible: every ten seconds below a day, thirty seconds for a day, and sixty
seconds for longer ranges. Fixed historical selections do not poll. Range changes
and zoom request data immediately; the previous plot is labelled while loading.
Small capture-health requests continue every second. Slow or unavailable causal
analysis leaves saved history readable. Pausing recording also pauses new saved
measurement results.

Long chart ranges use minute extrema, with separate indexed seeks for partial
edge minutes. Session labels use a covering time/session/source index rather
than loading every observation payload. The dashboard requests only its displayed
series, with a maximum of 1,200 chart observations per response. History uses the
compact `chart-v2` projection, with low-effort gzip for responses of at least
1 KiB when accepted by the browser. The read path groups numeric extrema in one
SQLite scan and extracts only chart values before decoding JSON in Python.
Optional display fields are explicitly nullable; missing historical learning
flags retain their learning defaults. Full provenance reads and stored capture
bytes are unchanged. Seven vertically stacked, synchronised charts
retain period or rate, tick/tock velocity, tick/tock semi-amplitude, temperature,
pressure, CIPM-2007 air density and humidity.

Historical response calibration, phase fitting, environmental regressions and
earthquake processing run on a computer using a verified complete evidence copy.
The enriched capture records, environmental associations, RAW receipts and frozen
scientific reference state remain authoritative; a date-range dashboard download
is not a complete backup. Offline preparation preserves input hashes, exact
period/session identity, reference lineage, gaps, validity and original extrema.
The bounded prepared artifact and its standalone HTML viewer stay on the
computer. The Pi has no prepared-response viewer or HTTP lookup route, and this
workflow requires no result transfer or import to it. Previously imported derived
artifacts remain preserved; they are not inputs to the live Cycle shape tab.
See [OFFLINE_RESPONSE.md](../Analysis/OFFLINE_RESPONSE.md).

The finite receive queue and shared SD card remain practical limits. Recording
errors, receiver overflow, analysis errors and storage pressure stay visible;
this architecture does not promise capture through arbitrary disk outages.

## Installation and local exercises

Establish a verified [off-device recovery backup](../Raspberry.Pi/BACKUP.md) before changing the
installed application. Source changes are committed and merged, then pulled through
Git on the Pi. The [clean installer](../Raspberry.Pi/INSTALL.md) builds a fresh versioned environment,
retains resolved wheels, records source/file/dependency inventories and validates
configuration before any service stop:

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision REVIEWED_COMMIT --prepare-only
```

On an existing station, review the component plan and its backup requirements.
Compatible sensor, motion, web and analysis updates restart only their targets.
A full activation also keeps the raw recorder running when its verified inputs
match. The initial handover and changes to the raw runtime require explicit
`--allow-capture-gap` authorization. The activation gate requires a fresh same-host verified receipt. Cutover swaps
the stable environment symlink, installs matching units and retains the old
environment, configuration and units for rollback. No dependency build or
historical replay runs inside the recording gap. Existing golden recordings and
enriched data formats are preserved. The live environment installs the identical
shared air-density and operator-context modules with stdlib-only live APIs rather
than the full scientific stack.

For local demo/replay, run `analyze` alongside acquisition and `web`, using the
same configuration. Run from the repository root with the Pi package installed;
the shared lightweight analysis module is then available from source. There is
no saved-view process to launch. Demo/replay results never prime the real serial
mean checkpoint and cannot be published to ThingSpeak.

```sh
Raspberry.Pi/.venv/bin/python -m pendulum_pi analyze --config .cache/pi-demo/config.json
```
