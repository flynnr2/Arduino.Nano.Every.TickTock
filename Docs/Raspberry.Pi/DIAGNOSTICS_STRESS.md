# Bounded overnight capture experiment

`Raspberry.Pi/deploy/diagnostics_stress.py` is an optional, finite native-Pi
experiment. It monitors acquisition directly and introduces short, identified
apt/cache/CPU bursts. It does not install packages, change capture settings, control acquisition,
change timers/sysctls, evict caches, reset hardware or reboot. Application source
must reach the Pi through a committed, merged Git revision, then be installed;
a pulled checkout alone does not prove the installed revision.

The default experiment has a 60-second healthy baseline and six hours of
monitoring. Each sixth is a phase: quiet control; apt check; apt plus cache read;
apt plus one CPU worker; apt plus cache read and 32 MiB memory/CPU worker; combined
load followed by a half-phase quiet settling period. Active phases use one
25-second burst followed by 275 seconds of cooldown. Apt runs at most once per
burst; its process normally finishes earlier. The parent fixes one absolute
monotonic end time for every worker in a burst, clipped to the phase/load cutoff.
Interpreter startup and apt guard checks consume that wall-clock burst budget; a
late worker cannot extend load into a later phase. A worker starting after its
cutoff skips load explicitly. Normal phase changes allow up to five seconds for
results to flush and processes to exit after work has ended; this grace does not
lengthen the load budget. Cache reads cover only existing
`/var/cache/apt/pkgcache.bin` and `srcpkgcache.bin`, at most 96 MiB total per burst,
with buffers at most 1 MiB and rate at most 8 MiB/s. Memory/CPU load uses one worker
and at most 32 MiB of touched data. The job needs its own service memory/CPU limits
as an additional host reserve.

`--load-until` accepts a timezone-qualified ISO timestamp. The six phases are
compressed into the interval before this cutoff, including the baseline; once the
cutoff is reached, the remaining experiment monitors quietly. No further apt,
cache or CPU/memory load starts. For example, stop added load at 02:45 UTC before
a 03:00 normal backup, then retain quiet monitoring through the requested end.
Natural apt timers and backups remain independent and must be correlated from
host telemetry. `--duration-seconds` measures time after baseline and may be
shortened for smoke checks; baseline may be shortened explicitly. Total baseline
plus duration must not exceed nine hours. Bursts cannot exceed 30 seconds, and
cooldown cannot be less than 180 seconds.

## Apt modes and attribution

The default command is:

```text
apt-get --simulate -o Debug::NoLocking=1 -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= -qq check
```

This is a simulated dependency check with package-cache writes disabled. It has
different I/O from the installed apt daily path and cannot establish what an
actual cache rebuild would do.

`--actual-daily --actual-daily-sha256 HASH` enables the reviewed installed script
body `/usr/lib/apt/apt.systemd.daily update` in the harness's own process group.
The currently recognized script SHA-256 is
`4949c220a844071ee4709115aadfc00684578d5c7dda9c1b5a5c65a75de9d50f`.
Before every burst, the harness checks that exact script hash and parses effective
settings with `apt-config shell`, without evaluating shell output. The reviewed
script's unset interval/age/size settings default to zero. Nonzero work settings,
unknown periodic/archive settings, active or unrecognized apt hooks, malformed configuration or changed script
bytes cause a logged skip. Only the recognized zero-interval path is allowed:
extended_states backup if changed, unconditional `apt-get -qq check`, then the
zero-interval exit. The three byte-reviewed inactive `DPkg::Pre-Install-Pkgs`
configuration lines (empty parent, apt-listchanges and dpkg-preconfigure) are
recognized; this path does not invoke dpkg installation hooks. Other hook scopes
or changed hook values are refused. Effective `APT::Archives` age/size fallback
settings are checked too, and must remain zero/unset. This can modify metadata and caches; the whole experiment is
not read-only.

This mode replays the installed daily script body, not `apt-daily.service`
activation. The service's `apt-helper wait-online` pre-step is omitted. The
script's own lock prevents concurrent script bodies. No natural apt unit is
started, stopped or claimed as owned. A lock wait can consume the bounded burst;
a deadline/skip/error is reported as incomplete test coverage. The harness never
runs `apt-daily-upgrade`, package install/update/upgrade commands, cache cleanup,
or an unrecognized alternate apt script.

Each apt outcome records before/after size and modification time of the two
fixed cache files, child CPU time, page faults, peak RSS in native getrusage units
(KiB on Linux), and block I/O operation counters. These help distinguish warm
cache reads from actual rewrites; unchanged metadata alone is not proof of zero
I/O.

## Guard and evidence

A controller samples at one-second intervals with at most one outstanding direct
capture-file worker and one independent resource worker. A slow resource read
cannot hold up capture checks. It reads at most 256 KiB each from `/run/pendulum/status.json`
and `receiver.json`, retaining selected identity, counters and queue pressure.
It aborts on:

- status or receiver age at least five seconds, invalid/future timestamps or boot
  mismatch; effective capture age at least five seconds even if a frozen status
  still says `capture_stale=false`;
- a committed capture frontier at least five seconds old, unavailable durable
  frontier, disconnected/unready/stopped capture or inactive/error recording;
- changed boot, source, recording session, decreasing accepted counters or
  publisher timestamps, any increase/reset in loss counters (missing period/PPS,
  receiver queue drops, storage loss, unrecorded rows);
- missing/malformed/unreadable guard data, or no healthy completed read for three
  seconds, including a blocked resource read;
- available memory below 96 MiB, CPU temperature at least 70 C, evidence-filesystem
  available space below 1 GiB, stop-file presence or TERM/INT/HUP.

The first unhealthy sample ends added load. All harness workload process groups
receive TERM and then KILL after three seconds on an abort or user stop. A worker
that misses its own cutoff also receives TERM after the five-second result grace,
then KILL three seconds later. Ordinary phase changes do not terminate workers
that are finishing their result files. Descendant cleanup is attempted
even if their group leader has exited. Kernel-uninterruptible tasks cannot be
made killable by this program; pending cleanup is recorded. It never reads
process arguments, environment variables, credentials or raw memory.

Use a fresh, private `--output` directory. `events.jsonl` is capped at 32 MiB; a
full log aborts load rather than rotating away initial evidence. One bounded
background writer handles event files and journal output; a full queue, writer
error or three seconds without pending-write progress aborts load. The guard
does not wait for this writer. `summary.json`
is replaced atomically at start and end. Events carry UTC, monotonic time, boot
and run identity; guard events include source/session and accepted/durable
frontiers. Start/phase/workload/abort/end events also go to the journal through
stdout; per-second guard records stay in the evidence file. Worker result files
are consumed into the event stream, then removed. The installed `reboot_health.snapshot()` module is preloaded once in a background
worker at startup. On a hard guard fault, one snapshot starts asynchronously
before added-load teardown, while the controller immediately stops its workloads
without waiting for the snapshot. Fault, actual snapshot start and finish
monotonic times are recorded. Collection has a four-second fault-time budget;
read failures and timeouts are explicit. A failed/pending preload uses the old
bounded cold-process fallback after cleanup. A started warm snapshot never
launches a duplicate cold worker, even if it fails or hangs. This records the
state near the fault without weakening the five-second guard.

`test_abort` and final `summary.json` preserve the same `fault_evidence`: the
exact latest completed resource/capture results, their controller observation
times and ages, and whether each probe returned on the fault poll. A resource
fault between capture polls therefore retains its triggering temperature while
the previous capture result is explicitly identified as older evidence.
`sample_available` describes a successful read, not healthy or current capture;
missing results have null observation/age, and read errors remain explicit.
Observation age starts when the controller receives the result; it is not the
physical measurement time. Original publisher timestamps and capture ages are
preserved without relabeling an older capture as sampled at fault time. Resource
limits are recorded in run configuration and fault evidence: temperature aborts
at or above 70 C, memory below 96 MiB, and free space below 1 GiB.

Exit zero means the capture guard passed and all attempted loads had complete
coverage. Exit one means aborted, including skipped/failed/deadline apt loads.
The summary separately reports `guard_result`, `workload_validation` and outcome
counts. A pass covers only the loads and duration actually logged; it does not
prove general immunity or apt causality. Compare quiet/control/stress/settling
windows and independent capture records before attributing a stall. Preserve Pi
files and an off-device export under the investigation's `workbench/` directory.

## Native one-shot launch

Review/install the merged diagnostics revision before launch. The following is a
shape for an explicitly authorized root launch, using a new output directory and
reviewed run-specific dates/duration. Select dates and duration to finish before
the service's hard maximum; nine hours includes baseline and cleanup.

```sh
sudo systemd-run --unit=pendulum-diagnostics-stress --collect \
  --property=RuntimeMaxSec=9h --property=TimeoutStopSec=15s \
  --property=KillMode=control-group --property=MemoryMax=192M \
  --property=CPUQuota=100% --property=Nice=10 --property=UMask=0077 \
  /usr/bin/python3 /usr/local/lib/pendulum-diagnostics/diagnostics_stress.py \
  --duration-seconds 28800 --baseline-seconds 60 \
  --load-until 2026-11-16T02:45:00Z \
  --actual-daily \
  --actual-daily-sha256 4949c220a844071ee4709115aadfc00684578d5c7dda9c1b5a5c65a75de9d50f \
  --output /var/log/pendulum-health/stress-20261115-overnight
```

This is one native service, not a recurring scheduler. It continues if SSH, the
Mac or the app closes. Inspect `summary.json` and its journal after completion;
`--collect` may unload the transient unit, while its evidence and journal remain.
Stop with `sudo systemctl stop pendulum-diagnostics-stress.service` or create
`/run/pendulum-diagnostics-stress.stop`. Remove a previous stop-file deliberately
before a later authorized run. The singleton lock rejects a second harness.
Do not erase or reuse an existing output directory.

Synthetic verification:

```sh
python -m pytest -q tests/raspberry_pi/test_diagnostics_stress.py
```

## Opt-in broader profile

`--profile broad` retains the same capture guard, resource limits, absolute work
cutoffs, result grace and evidence handling. Its nine active-time phases are:
quiet control, guarded apt, one/two/four CPU hash threads, adaptive memory
pressure, own-file SD write/fsync/read, synthetic private-LAN transfer, then
combined load followed by a half-phase quiet settling period. The standard
profile remains the default. Broad bursts cannot exceed 25 seconds and
allow an explicit cooldown as short as 15 seconds; `25/15` gives a 62.5%
added-load duty cycle within active phases. Standard retains its 180-second
minimum. Broad starts with less than 15 seconds left before a phase/quiet cutoff
are recorded as planned bursts not started, rather than launching a near-zero
load and claiming coverage. The short broader smoke check can use 180 seconds of
cooldown to ensure one useful burst per phase.

CPU phases use one process with at most four hash threads and shared 64 KiB
input. Hashing releases Python's GIL. Outcomes record iterations per thread,
process user/system CPU seconds, elapsed time and average CPU cores consumed;
Linux also supplies individual thread CPU seconds. Thread count alone is not
proof of multiple-core utilization. In combined mode, process CPU measurements
include its memory/I/O/network threads, so they describe the whole worker.

Memory pressure targets at most 64 MiB, adapting down to leave 112 MiB of the
observed host available memory before allocation. If less than 8 MiB can be
allocated within that reserve it skips explicitly, making coverage incomplete.
The independent guard still aborts below 96 MiB; the extra allocation margin
allows for the worker's buffers and concurrent apt activity. This is a finite
load experiment, not exhaustive RAM qualification.

SD load exclusively creates one random `.stress-scratch-*` inode inside the new
evidence directory, using `O_EXCL` and `O_NOFOLLOW` plus a directory handle. It
writes at most 32 MiB and reads it back, with at most 64 MiB combined I/O at at
most 4 MiB/s and buffers no larger than 256 KiB. It fsyncs each 4 MiB and records
actual read/write byte counts, sync count and sync time. It unlinks only its own
inode in cleanup. Acquisition files and source directories are never read or
written by this workload. Reads may hit the page cache; caches are not evicted.
A forcibly killed or kernel-blocked worker can leave its bounded scratch file in
the evidence directory. Preserve it with incident evidence until cleanup is
safe.

Network load explicitly imports the sibling `diagnostics_network.py`, including
when Python runs in isolated mode. `--network-endpoint http://PRIVATE_IPV4:PORT`
selects the separately authorized synthetic fixture server; an optional
`/fixture` suffix is also accepted. No endpoint value is
written to harness evidence. The fixture uses a fixed 16 MiB download and 16 MiB
upload, no credentials, no redirects and no Internet target. Its absolute
cutoff and bounded socket timeouts remain independent of CPU/I/O load. Missing
or failed fixture coverage makes the experiment incomplete. The observer
endpoint is a traffic fixture, not an explanation for pre-existing Pi reboots.

Combined load places CPU, adaptive memory, SD and network work inside one Python
process, plus the separate guarded apt replay. This avoids the interpreter RSS
cost of starting a process for every dimension. Each phase event records planned
workload dimensions and every result records the amounts actually achieved.
Use native service limits appropriate to the broader run, for example
`CPUQuota=400%`, `MemoryMax=256M`, `MemorySwapMax=0`, and `Nice=10`; capture keeps
its normal priority. The host memory/temperature/storage guard remains active.

An optional single `--quiet-window START/END` uses timezone-qualified ISO values,
for example `2026-11-16T02:45Z/2026-11-16T05:30Z`. Added load pauses throughout
that interval and any preceding burst is clipped at its start. The active phase
clock pauses too, then resumes afterward. `--load-until 2026-11-16T06:45Z`
remains a hard final added-load cutoff, allowing quiet monitoring to a 07:00
experiment end. This fixed pause does not inspect or control backup jobs.
For a short broader smoke check, 360 seconds after a ten-second baseline gives
40-second phases; a 20-second burst fits its final combined half-phase.

## Unprivileged fallback

When a new root installation or root launch is unavailable, an explicitly
selected merged Git checkout can run this diagnostics harness as the normal
user. This does not update the globally installed recorder or application;
report the installed revision and installation/privilege blocker separately.
Use `--status-url http://127.0.0.1:8080/api/status`, a user-writable `--lock-path`
and `--stop-file`, and a fresh private user-owned output directory. The URL must
match that exact loopback endpoint: proxies and redirects are disabled, HTTP
has a one-second socket timeout, and the response is capped at 256 KiB. The same
capture guard validates the original application and nested receiver boot IDs,
update timestamps, counters and durable capture frontier. A freshly received
HTTP reply never makes frozen application timestamps fresh; unavailable, slow,
malformed or incomplete replies fail closed.

The unprivileged route uses simulated apt checks, not root daily-script replay,
and cannot reproduce its metadata/cache-write path. CPU, adaptive memory,
owned SD scratch and private network loads need no new privileges. Warm
snapshots may contain explicit permission errors for restricted process details;
the existing independent root recorder retains its installed privileges and
continues separately. No permission bypass or privileged backup command is
part of this route. Use a finite native user service with the same resource and
runtime bounds when its service manager supports them.


## Controlled storage profile

Use `--profile storage` for a finite comparison of private scratch I/O, small
durable metadata replacements, and both together. Each worker writes only inside
the new experiment directory. Scratch I/O retains its 4 MiB/s limit and 64 MiB
combined read/write cap. Metadata models an application publishing a small
manifest with file and directory fsync, at most four 4 KiB replacements per
second. Allow at least 15 seconds of worker budget within each active phase.
Baseline and cooldown intervals provide quiet comparison periods.

Only this profile treats a committed-capture age of five seconds as a warning
and starts an asynchronous diagnostic snapshot. Its default absolute durable-age
stop remains eight seconds. An explicitly selected `--durable-stop-seconds 25`
allows observation closer to the acquisition service's 30-second watchdog;
finite values from 8 through 25 seconds are accepted only with `--profile storage`.
The selected stop is recorded in the experiment summary and checked continuously
between probe results. Recovery observed below the selected ceiling can continue
the experiment; reaching the ceiling stops added load immediately.

For longer selections, additional snapshots start at durable ages 8, 15 and 20
seconds when below the selected stop. Each milestone gets at most one snapshot
for the entire finite run, including repeated excursions, so repeated warnings
do not create worker churn. Completed snapshots are queued to evidence without
waiting in the controller; each has a four-second observation deadline. The hard
abort snapshot is independent of all warning snapshots. Summary fields retain
warning sample/episode counts and milestone snapshot outcomes.

These limits measure **the age of the latest committed capture**, not an
individual fsync duration or the time since the systemd watchdog heartbeat.
Selecting 25 seconds does not change the watchdog or postpone other guard trips.
Accepted-capture freshness, status and receiver ages still stop at five seconds;
loss/identity continuity, resource limits, three-second probe/evidence deadlines,
heat/workload/runtime bounds and external stop remain active. No rearm follows a
stop. Individual file-operation timings and stacks answer a different question.


## Isolated acquisition watchdog trials

The separate `Raspberry.Pi/deploy/acquisition_shadow_test.py` runs the normal
acquisition consumer with a paced synthetic serial reader. Its two transient user services
have a real 30-second systemd watchdog. They deliberately pause the synthetic
consumer in its sync path for 25 and 28 seconds. Each case has its own runtime,
recording directory and bounded tmpfs allocation. Only the consumer can send
watchdog notifications. The production serial device stays with its owner.
The controller observes production capture health and resources throughout.

Run the controller from a clean, merged checkout as the ordinary Pi account.
Use an installed Python environment with the acquisition dependencies. Give the
run a new private evidence directory under
`workbench/investigations/pi-controls-20261116/` in that checkout. The report compares
the watchdog notification timestamp, incoming bytes, queue occupancy, Python stack
and committed capture sequence before, during and after the wait. A synthetic
catch-up result does not establish that a real SD or kernel stall will resolve.
