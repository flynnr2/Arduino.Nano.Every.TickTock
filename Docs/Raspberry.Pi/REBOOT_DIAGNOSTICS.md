# Reboot diagnostics on the Pi Zero 2 W

The independent host recorder collects evidence of acquisition stalls,
watchdog failures and service-control stalls. It uses the OS Python standard
library and runs separately from the recorder, Nano serial port and watchdog.

## Update an existing diagnostics installation

Commit and merge the changes, then pull the selected revision on the Pi.
The default command only plans. Review the changed files, proposed restart,
timer state and component revisions before using the returned plan ID.

```sh
git pull --ff-only
bash Raspberry.Pi/deploy/install-diagnostics.sh --check
sudo bash Raspberry.Pi/deploy/install-diagnostics.sh --revision MERGED_COMMIT --plan
sudo bash Raspberry.Pi/deploy/install-diagnostics.sh --revision MERGED_COMMIT --activate --expect-plan PLAN_ID
```

The installer checks the clean checkout, eight installed files, systemd
definitions and the root-owned receipt at
`/var/lib/pendulum-diagnostics/installed.json`. It rechecks the plan under
the application install lock. Investigate unexpected files or local changes
before proceeding. A no-op preserves the existing receipt and all services.

- Only changes to the active host recorder or its unit restart
  `pendulum-health`. A fresh heartbeat must follow. An inactive recorder
  stays inactive.
- Clock changes take effect on a scheduled run. The installer never starts
  clock-save or restarts or enables its timer during a routine update.
  Changed unit files require systemd verification and a daemon reload.
- Stress and network tools update for future use without running a test.
- The installer verifies [recorder continuity](SERVICES.md) before writing
  per-component revisions. A failed update restores the prior files and
  receipt, rechecks the affected units and verifies recording again.
  A power cut mid-update can leave drift requiring manual review.

## Set up the host separately

First installation, journald settings, boot configuration and changes to unit
dependencies or privileges need separate review. Only after reviewing these
host changes, run the following on the Pi Zero 2 W.

```sh
sudo bash Raspberry.Pi/deploy/install-diagnostics.sh --revision MERGED_COMMIT --setup-host
```

This saves existing files under `/var/lib/pendulum-diagnostics/rollback`,
configures persistent logging and crash capture, restarts journald and host
diagnostics, and enables the clock-save schedule. It checks the acquisition
identity and preserved recorders. It never requests a reboot. A new ramoops
overlay takes effect on a later planned boot. Conflicting settings are rejected.

## Evidence retained on the Pi

- The persistent journal uses a 256 MiB disk budget, 8 MiB files, a 256 MiB free
  space reserve and five-second synchronization. Age deletion is disabled:
  an initially incorrect clock must not make recent evidence appear expired.
- `/var/log/pendulum-health/health.jsonl` and 31 rotated backups occupy about
  128 MiB maximum. Actual coverage depends on message volume, not a promised
  number of days. Every ten seconds the recorder persists boot identity, UTC,
  monotonic uptime, memory/swap counters, PID 1 state and context switches.
  Unsupported pressure counters and denied reads are reported explicitly.
- Service checks run every ten seconds in a separate bounded worker; dashboard,
  temperature, disk space and firmware throttle checks run once a minute in
  another. Durations, timeouts and partial output are retained. Each probe has
  at most one outstanding worker; a stuck probe cannot spawn an accumulating
  series of replacements or prevent basic heartbeats.
- A separate `condition_probe` runs once a minute with at most one outstanding
  worker, a four-second reporting deadline and a shared three-second firmware
  command budget. Each of its nine fixed `vcgencmd` queries gets at most 0.3 seconds
  of that budget. Exhausted budgets, missing paths, malformed values, failed
  commands and partial output remain explicit; they do not trigger incidents or
  recovery actions. Existing `optional_probe` fields remain available. A stuck
  condition worker cannot hold up ten-second heartbeats or acquisition checks.
- A third independent worker reads `/run/pendulum/status.json` and `receiver.json`
  directly every ten seconds, without HTTP, D-Bus or application imports. Reads
  are limited to 256 KiB per file; only selected scalar health fields are retained.
  Both files must belong to this boot and have finite, nonnegative, nonfuture
  monotonic timestamps. Missing, malformed, oversized or invalid files are reported
  as unavailable health, never as a healthy capture. A timestamp age of ten seconds
  triggers a warning. Capture age also includes time since the status was written:
  a frozen file with `capture_stale=false` cannot keep claiming a fresh capture.
  The first observations get up to 30 seconds of startup grace; the first healthy
  observation ends this grace immediately. A blocked diagnostic worker reports its
  three-second deadline immediately, including during startup. Custom installations
  can select the runtime location with `--runtime-directory`.
- A failed service query, direct acquisition-health warning, acquisition failure
  result (including `watchdog`), acquisition not running, nonzero main exit status,
  or a change in its restart count starts an incident. A successful service query
  can therefore expose a watchdog failure or a restart that finished between polls.
  The first restart count is a baseline; older restarts alone do not start an
  incident. Normal completion of other services, such as storage's oneshot, does
  not trigger an acquisition warning.
- Snapshots run at approximately 0, 10, 25 and 40 seconds after incident detection.
  They first identify acquisition through the latest service MainPID (checking its
  current cgroup membership) and the direct systemd cgroup process list. Up to four
  acquisition processes and sixteen threads in total are sampled, whether running,
  sleeping or blocked. They retain state, kernel stack, syscall, wait channel,
  scheduling and I/O counters, plus PID/invocation hints and explicit read errors
  and truncation markers. PID 1 and its threads, selected messaging/logging
  processes, blocked tasks and CPU/storage/memory counters follow. The emergency
  path uses direct `/proc` and cgroup reads rather than systemctl, D-Bus or
  journalctl. Each snapshot is limited to 128 KiB; generic details are discarded
  before acquisition details when necessary.
- Incident causes recover independently: a minute of healthy service queries cannot
  clear an ongoing direct acquisition warning. Each cause needs its own healthy
  observations spanning a minute before it clears; the incident closes only when
  all causes have cleared. A new independent cause after the initial snapshot burst
  gets one additional snapshot per source per episode (at most six snapshot attempts).
  Repeated warnings do not rearm the burst. Snapshot records preserve the causes
  present when their worker started; late results keep their original incident
  identity even after recovery. Eight incident directories are retained, up to
  1 MiB each. The byte cap may prevent later events entering an incident directory;
  the rotating health stream still receives those events.
- A separate low-priority kernel reader keeps four 4 MiB `kernel.jsonl` files.
  It batches writes, records ring overruns and flags truncated messages.
- At startup a bounded background archive saves preceding health records, the
  previous final marker, and available pstore crash/console files. Eight boot
  directories are retained. Bundle names use a persistent sequence and boot ID,
  so retention does not depend on UTC. The core recorder starts before archiving.
- `last-state.json` preserves the most recent heartbeat or lifecycle marker;
  probe events do not overwrite it. Graceful shutdown intent is only recorded
  when the service manager actually reports `stopping`.

Raw selected journal and kernel messages are private diagnostic evidence and may
contain host/device identifiers or application text. The process sampler omits
arguments, environments and user-space memory. Files stay root/adm-readable on
the Pi and private to the receiving user off-device. Do not publish recordings or
incident bundles as fixtures; public test fixtures must be synthetic.

Local disk writes and even kernel reads can still block in a sufficiently severe
fault. Neither successful fsync nor the absence of a shutdown marker identifies
power loss as the cause. This is why off-device evidence is also useful.

## Self-condition measurements

The minute-scale condition record includes kernel and firmware temperatures in
degrees Celsius, firmware internal voltages in volts, firmware ARM/core/eMMC
clocks in hertz, and CPUFreq frequency attributes converted from kHz to hertz.
The firmware `core` voltage means the VC4 core domain. SDRAM `c`, `i` and `p` mean
SDRAM core, I/O and PHY. These are firmware-reported internal rails, without an
independent calibration or incoming 5 V measurement. The Zero 2 W cannot report
its input 5 V through these queries. Its absent low-voltage detector is recorded
explicitly: decoded current and since-boot undervoltage states are `null`, even
when `get_throttled` returns zero. Other documented throttle bits are decoded
into current and since-boot flags; the raw bitmask and any unknown bits remain.
See the [Raspberry Pi firmware command documentation](https://www.raspberrypi.com/documentation/computers/os.html#vcgencmd).

CPUFreq's `scaling_cur_freq` may reflect the last requested state rather than a
physical clock measurement; the separate firmware ARM clock report is retained.
The firmware eMMC controller clock is not the SD-card bus clock or throughput.
These are sequential point samples, not an atomic snapshot or a transient power
recorder. Each record brackets collection with monotonic start/completion times
and elapsed time; delayed completion beyond four seconds is marked explicitly.
Individual firmware command timings remain available. Interpret delayed results
at their collection times, rather than the time the result was appended.

Additional fields retain aggregate `/proc/stat` CPU accounting in `USER_HZ` ticks
with the host's ticks-per-second value, `mmcblk0` block counters, fixed `wlan0`
byte/error/drop counters and selected numeric wireless statistics. Block sectors
always mean 512 bytes; block timing fields use milliseconds and `in_flight` is
a gauge. Eleven-, fifteen- and seventeen-field block layouts are accepted,
including optional discard and flush counters. CPU iowait is CPU accounting,
not device latency, and may decrease; guest time is already included in user/nice.
Most remaining CPU/block/network counters are cumulative, but may reset on device
or interface reinitialization as well as reboot. Compare deltas only across a
continuous counter epoch. Wireless radio values retain driver-dependent units;
the `-256` noise sentinel is explicitly invalid, not a noise measurement in dBm.
No SSID, MAC/IP address, hardware serial number or other interface's data is read
into this record. See the kernel [CPU accounting](https://docs.kernel.org/filesystems/proc.html#miscellaneous-kernel-statistics-in-proc-stat)
and [block statistics](https://docs.kernel.org/block/stat.html) documentation.

A fully populated synthetic healthy `condition_probe` record is approximately
4.2 kB serialized, adding about 5.8 MiB per day at one record per minute to the
local stream. Actual values, errors and the off-device envelope change that size.
This consumes the existing 128 MiB stream budgets rather than increasing them;
retention still depends on the total volume of all diagnostics.

## Preserve a recent startup date

`pendulum-clock-save.timer` runs 90 seconds after boot and every 15 minutes.
Its helper accepts only a fresh external chrony reference, Normal leap status,
finite plausible timing values and a correction below one second. It advances
`/var/lib/systemd/timesync/clock` only forwards, preserving its inode/ownership.
PID 1 already uses this marker as its early-boot clock floor. The helper does
not set or step the running clock and does not enable timesyncd alongside chrony.

```sh
sudo python3 -I /usr/local/lib/pendulum-diagnostics/diagnostics_clock.py --check
systemctl list-timers pendulum-clock-save.timer
stat /var/lib/systemd/timesync/clock
```

Verify the restored startup date at the next planned boot. Saving a marker now
is not proof that a future boot has used it.

## Acquisition stall evidence

`pendulum-acquire` reports its main loop, segment writer and inbox reader.
Its stack samples cover enrichment. The USB reader runs in `pendulum-raw`.
For serial stalls, also check `/run/pendulum/nano-receiver.json` for the
last committed receipt, transport drops and journal errors.

The enrichment process keeps up to three bounded Python stack samples
in RAM and records function names, files and line numbers. A five-second operation
qualifies for a stall sample. Every ten seconds `pendulum-health` also
checks acquisition process CPU, scheduling and I/O counters and available stage
evidence. Borrowed PIDs and stale acquisition documents are checked against
process and boot identity. A Python-wide freeze can prevent the application from
publishing a new stack. Kernel snapshots and the external receiver provide separate
observations.

The producer sends each record to two independently bounded writer queues.
One writes to the normal durable files. The other writes to
`/run/pendulum-health-live`, where each health/kernel file retains up to three
1 MiB rotations beside the current file. The SSH exporter follows the RAM files
while a separate worker catches up on disk. Each heartbeat reports both queues'
in-flight time, depth, lost records and errors. RAM contents can disappear on
restart, and a storage stall during recorder startup can still delay initialization.

## Environmental sensor stall evidence

The host recorder checks the sensor worker's `sensors.json` timestamp every five
seconds. If an invocation has been running for at least ten seconds and its
timestamp is missing, invalid or ten seconds old, the recorder takes up to two
`sensor_stall_snapshot` samples before or during systemd's watchdog handling.
It identifies the process in the sensor service's cgroup and checks its start
time again after sampling. A fresh timestamp rearms the check. The optional
sensor service can be inactive without generating snapshots.

The samples record the task state, kernel stack, syscall, wait channel and
relevant I²C, SQLite and snapshot-file descriptors. They go to the existing
RAM and disk health streams and the off-device receiver. A kernel may leave the
stack empty or deny a read. Use the syscall and its file descriptor alongside
the wait channel when that happens. On the Pi, inspect the latest samples with
`sudo tail -n 1000 /var/log/pendulum-health/health.jsonl | grep sensor_stall_snapshot`.

The watchdog can restart the worker after an uninterruptible kernel wait ends.
Until then, keep the independent recorders running. If the evidence identifies
I²C, use the [bus recovery and hardware checks](I2C_RECOVERY.md). If the evidence
identifies a storage wait, compare card and filesystem errors, write completion
and other recorders' commit progress at the same monotonic time. If a process
is still blocked and its stack is empty, a privileged operator can request
[the kernel's SysRq `w` diagnostic](https://docs.kernel.org/admin-guide/sysrq.html)
to log all blocked tasks. A persistent stall that prevents recording can
require a planned reboot.

## Off-device receiver

Use an always-on Mac or Linux computer with the existing SSH key access. A Mac
laptop collects only while awake; it cannot establish continuity during sleep.
The receiver uses one read-only SSH stream to the installed helper. It preserves
source boot/monotonic identity plus the receiving host's timestamps, reconnects
with bounded backoff, and records disconnects. The stream combines saved health,
incident and kernel records, selected system/application journal messages and an
independent SSH heartbeat. An exited journal follower ends the stream explicitly
so the receiver reconnects rather than silently losing that source.

All kernel journal messages and the flight recorder's own service messages are
also exported as independent journal sources. This preserves Wi-Fi/MMC errors
even if the separate `/dev/kmsg` reader exits, and exposes that reader's fatal
errors off-device. Kernel messages can appear in both the kernel and journal
streams with different identities; do not count those copies as separate faults.
The unfiltered kernel capture includes `brcmfmac`, `mmc1` controller errors,
`sdhost` interrupt timeouts and blocked-task traces, including continuation lines.
A kernel error alone does not trigger process snapshots; the existing independent
service/acquisition warnings trigger those. Complete freezes, power loss, queue
overflow, ring overruns and retention expiry can still lose evidence. An active
service alone does not prove its kernel reader is alive.

The selected journal also follows `pendulum-diagnostics-stress.service` for
bounded native diagnostic test phase/start/stop/summary messages. This intentional
oneshot is not treated as an acquisition health source. These timings and all
incident records remain private evidence. Restart or reconnect an existing stream
after installing an updated helper so its journal filter uses the new revision.

Run directly, with a private directory outside the source checkout:

```sh
python3 Raspberry.Pi/deploy/diagnostics_receiver.py --host receiver.example \
  --output-dir /ABSOLUTE/PRIVATE/diagnostics
```

Or prepare a user service on the receiving computer (preparation does not load
or start it):

```sh
python3 Raspberry.Pi/deploy/install-diagnostics-receiver.py --host receiver.example \
  --output-dir /ABSOLUTE/PRIVATE/diagnostics
```

Replace `receiver.example` with your receiver's SSH host or alias. For a
dedicated receiver key and verified host-key file, pass
`--host observer@receiver.example --ssh-config /ABSOLUTE/PRIVATE/receiver_ssh_config`
to either command. The configuration can select its own `IdentityFile`,
`UserKnownHostsFile`, `IdentitiesOnly yes` and `StrictHostKeyChecking yes`.
The receiver uses `/usr/bin/ssh -F` with that file and leaves existing SSH
configuration files unchanged. The supplied file must be absolute, readable,
owned by the receiving user or root, and neither a symbolic link nor writable
by other users. Its contents are not copied into diagnostic evidence.

The installer prints the explicit launchd or systemd-user activation command.
On Linux an unattended user service additionally needs an existing persistent
user session or separately configured lingering. The service records failures
inside its bounded spool rather than an unbounded scheduler stderr log.

Defaults are 4 MiB files, a 128 MiB aggregate evidence budget, at most 128 stream
files and 32 boot/incident bundles. Count and byte limits apply regardless of
clock changes. Replay IDs are checkpointed after at most 64 updates or one
second, and on disconnect/shutdown. A crash may replay up to 64 already durable
records. Reconnection has a finite backfill window: a long outage or source
retention expiry can cause an unrecoverable gap. Each disk and RAM file stream
has an independent checkpoint identifying the inode, record offset and record
digest. On reconnect the helper checks this identity and follows retained rotations.
With a forced SSH command the installed stream helper extracts only the checkpoint
from the exact receiver invocation in `SSH_ORIGINAL_COMMAND`. It never executes
that text or changes the key's permissions. An expired checkpoint produces a `replay_gap` event and replay from the oldest
available file. Initial enrollment tails up to 100 records per current file.
The journal resumes at its checkpoint and checks the cursor of the first entry.
RAM and disk copies share the same record ID, so delivery on either path can
advance its checkpoint after the receiver has saved that identity. A network disconnect is not proof of
a host reboot; compare boot IDs and both clocks.

## Verify without interrupting capture

```sh
systemctl status pendulum-health pendulum-clock-save.timer --no-pager
sudo cat /var/lib/pendulum-diagnostics/installed.json
sudo tail -n 3 /var/log/pendulum-health/health.jsonl
journalctl --list-boots
systemd-analyze cat-config systemd/journald.conf
sudo ls -lah /sys/fs/pstore /var/lib/systemd/pstore
```

Check that heartbeats continue, optional probes return, the clock marker advances,
and the remote spool gains records with matching boot IDs. Synthetic tests cover
frozen acquisition timestamps, stale capture extrapolation, watchdog results and
between-poll restarts, source-specific recovery, acquisition thread snapshots,
hung probes, byte/count limits, privacy, incident cadence/recovery, rotated files,
partial lines, reconnect deduplication and invalid/unsynchronized clock sources.
Condition tests also cover shared firmware deadlines, malformed output and units,
missing kernel paths, block layouts and uninterrupted heartbeat/acquisition cadence
while a condition worker remains blocked.
Do not freeze PID 1, trigger a panic or reset the measurement system as a test.

## Limits and physical follow-up

The existing ramoops overlay reserves 128 KiB: 64 KiB for console messages and
two 32 KiB crash records. It is active only after a boot with the overlay. Verify
kernel registration and the pstore archiver separately from demonstrating that
RAM survives a particular reset. Empty archives do not rule out a crash. See the
[Linux ramoops documentation](https://docs.kernel.org/admin-guide/ramoops.html).

The BCM2835 watchdog driver does not expose a pretimeout facility, so simply
setting a systemd pretimeout cannot provide a pre-reset dump. The software
incident triggers capture earlier acquisition-health and control-path warnings.
Keep the existing recovery watchdog enabled.

The Zero range has no low-voltage detector. A zero `get_throttled` result does not
exclude a supply failure. Definitive power evidence requires independently
powered monitoring of the voltage at the Pi, with transient capture and timestamps
that survive loss of Pi power. A slow USB voltage display or a monitor powered
only by the same failing rail is insufficient. Physical installation and a
controlled spare-system test remain separate work; no wiring or hardware
acceptance is implied by a software installation. See the
[Raspberry Pi power documentation](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#power-supply-warnings).
