# Design principles for the Pendulum Pi

The Pi Zero 2 W is a scientific instrument that must run unattended. Its first
job is to preserve the evidence needed to study the clock. Leave enough CPU,
memory and storage capacity for recording to continue during a busy minute,
a failed upload or a software update.

Use these principles when designing and reviewing changes. The
[service map and release index](../Raspberry.Pi/SERVICES.md) describes what
runs today. The [capture architecture](Raspberry_Pi_Architecture.md) explains
the mechanisms behind it. Use the measured baseline below to compare changes
and the investigation thresholds to decide when to look more closely.

## Protect the evidence

1. **Put measurement integrity first.** Capture and preserve original
   measurements before enrichment, analysis, presentation and distribution,
   in that order. Under pressure, defer optional work first. A slow browser
   or network request must never hold up the serial reader.

2. **Isolate the three recorders.** Give Nano serial capture, environmental
   sampling and case motion separate ownership, recovery and release decisions.
   Keep their dependencies small. Account for shared resources such as the
   I²C bus, SD card and power supply. Process isolation cannot prevent a
   physical fault from affecting multiple streams.

3. **Degrade visibly.** Continue collecting unaffected evidence when a sensor,
   time reference or consumer fails. Mark unavailable, stale or uncertain
   values explicitly. Preserve gaps and loss counters. Never invent a sample
   to fill a gap or present a cached result as current.

4. **Preserve scientific provenance.** Make it possible to trace a result to
   its original records, firmware and software revisions, effective settings,
   calibration and time-reference quality. Record relevant restarts, gaps and
   deployments with timestamps. Keep original recordings, station settings
   and private operational evidence outside the public repository.

## Choose boundaries deliberately

5. **Separate responsibilities in code.** A module owns a coherent task.
   A process provides isolation. A release selects compatible code to deploy.
   These boundaries can differ. Forecasting, environmental analysis and
   optical motion calculations can share one analysis process while remaining
   independently testable modules.

6. **Justify each additional process.** Prefer an existing worker for related
   work and a timer for occasional work. A permanent service needs an
   operational reason such as exclusive hardware ownership, a privilege
   boundary, independent recovery or a demonstrated scheduling conflict.
   Weigh that benefit against steady memory, wakeups, IPC, upgrades and failure
   modes. Keep the current process count where practical.

7. **Calculate once and share results.** Give each live calculation one
   authoritative implementation. The dashboard, OLED, history and publisher
   should reuse saved results. Opening another browser tab should add little
   work. Run expensive retrospective analysis on the workstation.

8. **Keep interfaces small and explicit.** Reuse atomic JSON snapshots for
   current status, bounded SQLite journals for durable queues, segmented
   files for recordings, indexed storage for history and systemd for lifecycle
   management. Document the owner, format, units, freshness, compatibility
   and failure behaviour of each interface. Introduce new infrastructure only
   when a measured need justifies its cost.

## Keep the Pi responsive

9. **Budget for the smallest supported Pi.** Prefer incremental processing,
   event-driven work where practical and bounded background batches. Give
   recording priority over analysis, downloads, backups and release preparation.
   Check both total CPU and the busiest core. A saturated single worker can
   miss deadlines while the other cores are idle.

10. **Bound growth and define overload behaviour.** Set limits for queues,
    caches, queries, concurrent downloads, temporary files, logs, retries and
    recovery attempts. Explain what happens at each limit. Warn before an
    inbox or disk reserve is exhausted. Never silently discard unprocessed
    evidence to make space.

11. **Minimise I/O and hardware activity.** Avoid rewriting unchanged state,
    polling faster than measurements arrive and repeatedly scanning recording
    history. Use RAM for disposable status. Batch durable writes only within
    the agreed recovery boundary. Check that maintenance and backup activity
    leave capacity for new evidence.

12. **Keep monitoring cheap.** Reuse worker counters and existing diagnostics.
    Cache expensive checks, run them on demand or at a low rate, and limit
    their concurrency. The operator should be able to see recording progress,
    losses, freshness, backlogs, resource pressure and recent changes even if
    one probe fails.

## Change and recover safely

13. **Deploy by actual impact.** Compare the candidate with each installed
    release. Identify affected services, expected restarts, recorder gaps,
    recovery evidence and rollback options before activation. Keep unchanged
    recorders running through upgrade and rollback. Require explicit approval
    for intended interruptions. Stop if the impact cannot be established.
    Verify the installed revision and advancing evidence afterwards.

14. **Design for bounded recovery.** Specify what survives a crash, power
    loss, prolonged backlog, missing dependency or failed upgrade. Commit
    outputs before acknowledging input. Resume from a durable position without
    duplicate records or replaying hardware commands. Test recovery using
    synthetic inputs and check the resulting evidence as well as process state.

15. **Measure before adding complexity.** Describe the observed problem or
    credible failure, compare the simplest alternatives and define success.
    Measure the change under comparable conditions. Retain a reliable existing
    design when the likely benefit does not justify extra load or risk.

16. **Keep routine work independent of archive size.** As recordings
    accumulate, the cost of handling the next measurement should stay roughly
    constant. Follow new data and outstanding work incrementally. Give
    historical reconciliation, integrity checks and recovery explicit triggers,
    resource limits and time to yield to recording. Recheck the evidence
    before deleting data. Test with both small and large synthetic archives
    and compare steady operation separately from catch-up and maintenance.

17. **Make deployment boundaries follow operational responsibility.**
    Deploy a component independently when its interfaces, persistent state
    and recovery requirements permit it. Change the smallest safe set of
    components, restart only the processes that need it and require recovery
    evidence proportionate to the change. Reuse the common planner, activation,
    verification and rollback mechanisms. Keep ongoing resource costs minimal.

## Reference baseline

Use the **27 December 2026 post-cleanup measurement** as the baseline for
normal recording on the Pi Zero 2 W. It replaces the pre-cleanup reference.
Sample every ten seconds for five minutes (31 observations, 30 intervals).
Use the same CPU and memory definitions below. Compare changes against this
reference even when both measurements are within the investigation thresholds.

| Signal                    | Five-minute baseline |
| ------------------------- | -------------------- |
| Average total CPU         | 14.59%               |
| Average storage CPU       | 0.01%                |
| Average analysis CPU      | 3.81%                |
| Minimum available memory  | 199.0 MiB            |
| Detected recording losses | 0 across all streams |

Storage performed routine checks only. Measure startup and archive
reconciliation separately. The wider two-hour sample included release work
and averaged 19.2% total CPU with a minimum of 151.4 MiB available. Use it
as context for mixed workloads. The baseline was measured before activating
the updated motion client and reflashing the Nano.

## Investigation thresholds

Use the resource thresholds to decide what to investigate. Crossing one does
not automatically block a release or justify more optimisation. Some workloads
may reasonably exceed a threshold. Record the duration, frequency, cause if
known and impact on recording, latency and recovery. Accept a measured
trade-off when further savings would cost more in complexity, risk or lost
functionality than they would return. Revisit that decision if conditions
change. Always report actual loss, overruns and restarts separately. A resource
trade-off never authorises an interruption to recording.

| Signal                                       | When to investigate                                         |
| -------------------------------------------- | ----------------------------------------------------------- |
| Average total CPU                            | Above 25% of total CPU capacity                             |
| Average storage CPU                          | Above 3% of total CPU capacity                              |
| Average analysis CPU                         | Above 7% of total CPU capacity                              |
| Minimum available memory                     | Below 125 MiB                                               |
| Recording losses                             | Any missing samples or overruns in any of the three streams |
| Sustained CPU                                | Five-minute average above 50% of total CPU capacity         |
| Swap and thermal pressure                    | Sustained swap traffic or any thermal throttling            |
| Deployments                                  | Any unrelated recorder restart                              |
| Queues, caches, retries and operational logs | Missing or ineffective size, time or attempt limits         |

Use aggregate CPU time across all logical cores on a 0–100% scale. Report
I/O wait separately. Record the sampling interval, mean, peak interval and
highest five-minute mean for sustained CPU when coverage allows. Use Linux
`MemAvailable` and changes in swap-in and swap-out counters. Occupied swap alone
does not establish ongoing pressure.

## How to evaluate a change

- Establish a quiet reference with normal recording and scheduled jobs running.
  Record UTC bounds, hardware, installed service revisions, uptime, workload
  and coverage. Keep station-specific reports private.
- Compare CPU, available memory, swap activity, storage writes and latency,
  temperature, throttling and per-service cost. Check capture sequences, sample
  intervals, motion overruns, backlog growth and recovery. Flag unavailable
  measurements explicitly.
- Evaluate representative dashboard, export, maintenance and recovery workloads
  separately from the quiet reference. Use synthetic recordings for disruptive
  tests. A short quiet sample cannot establish long-term or peak performance.
- For review, explain which measurements could be lost, why the proposed
  boundary is needed, how the Pi behaves at its limits and how to verify or
  reverse the change. Scale the evidence to the risk of the change.
