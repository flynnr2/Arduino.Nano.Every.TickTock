# Operations

> Deprecated Uno R4 reference. New receiver development targets
> [Raspberry.Pi](../../Raspberry.Pi/README.md).

## Wi-Fi lifecycle

- First boot without credentials: AP mode starts for provisioning (`/wifi`).
- With stored credentials: STA connect is attempted first.
- Failed STA connect: a quiet hold followed by a bounded number of STA retries. Exhausting retries disables Wi-Fi work while measurement logging continues. An explicit reconnect can restart attempts.
- Startup uses the same staged connection path as recovery. HTTP waits for a stable usable STA or AP interface; repeated observations of one network generation do not restart that wait.

## Logging lifecycle

- SD must be FAT32 and writable.
- UNO opens the four-file capture set after validated CFG and both SCH declarations, then writes capture CSV headers.
- Optional daily rollover and startup file policy are controlled via logging tunables.
- Startup defaults to overwrite of the selected base or date set. At cold
  startup, `Append` and `Archive and start fresh` select a new shared suffix
  when the target exists. Existing sets are preserved in place. Remount may
  resume an intact selected set after checking size and the final rows.
- PCPS, PCSW, UNO and STS rotate together. The size limits are 256 MiB for each
  measurement file and 8 MiB combined for UNO and STS. The triggering record
  starts the next numbered set. Completed sets are preserved.
- Continuous base names are `PCPS.CSV`, `PCSW.CSV`, `UNO.CSV`, `STS.CSV`.
  Daily sets use `PYYMMDD.CSV`, `SYYMMDD.CSV`, `UYYMMDD.CSV`, `TYYMMDD.CSV`,
  with fallback dates before time sync. Rotation uses a shared numeric suffix,
  for example `PCPS0001.CSV`. A collision with any current or legacy member
  reserves that suffix for the whole set. Selection tests eight candidates per
  attempt and continues later if needed.
- UNO and STS diagnostics each have a 64-record burst allowance replenished at one record per second. Suppressed events are counted. Fault counters remain in RAM even when diagnostic files are unavailable; the current firmware does not register `/json`.
- A capture-set member that fails to open is retried within the same set while healthy members continue. A short write in any canonical member closes the entire set, preserving its partial tail; a paced retry starts a fresh four-file set. Records arriving during that pause cannot be stored. Card remount resumes the selected set unless a partial tail or size limit requires a fresh set. Partially written rows are never blindly retried; offline analysis must flag partial final rows.
- Genuine card outages cannot be buffered indefinitely. Loss counters describe records not stored while recording is requested; available healthy streams continue where possible. Card recovery must preserve existing files.
- Arduino SD 1.3.0 does not report flush success through `File::flush()`. A successful write is not a guarantee against power-loss or media-level corruption.

## Independent startup and sensor health

- The Nano may start before or after the UNO. The UNO joins complete serial records and requests `emit startup` asynchronously until configuration and schemas arrive. Requests slow to five-second intervals after the initial negotiation window. Metadata replay does not replay measurement history.
- Initial sequence numbers establish a join point, not a count of missing pre-start records. Later forward gaps are counted. Backward sequence changes are reported as restart/reordering and trigger a metadata refresh; sequence wrap is handled separately.
- The LED orientation test runs one frame per service deadline, without delaying ingestion.
- BMP280 and SHT4x initialize and recover independently. Polling performs at most one sensor operation per pass when ingestion has headroom. Failed initialization backs off from one to thirty seconds; three consecutive failed reads schedule reinitialization.
- Cached values expire after three sensor polling periods without a successful read. CSV environmental columns contain `nan` when unavailable. The retained JSON helper uses `null`, but has no registered endpoint. A ten-minute pressure plateau is marked suspect separately from read failure and remains numerically available.
- Wi-Fi modem commands, sensor library operations, and SD calls can still block internally. Their real worst-case latency requires hardware validation; staged scheduling does not provide preemption.

## Reset behavior

- `/reset` rewrites EEPROM-backed UNO settings and Wi-Fi credentials from compiled defaults.
- On boot, older valid UNO EEPROM settings are decoded, sanitized, and rewritten in the current EEPROM format while preserving stored values and using defaults for newly added fields.

## Capture timing

Raw PCSW and PCPS timestamps are on the same free-running counter. The Nano has already applied capture projection and input-filter-delay compensation. The Uno's OLED estimator derives swing durations with unsigned wrap-safe subtraction, qualifies adjacent PPS captures, and uses a causal calibrated frequency while it is fresh. It falls back to `nhz` otherwise. The logger retains raw values for offline analysis.
