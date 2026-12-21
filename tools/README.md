# Nano serial capture

`nano_capture.py` records the Nano Every serial stream for later analysis. It
needs Python 3.9 or later and `pyserial`; the analysis package is not required
for capture. The current firmware uses USB `Serial` at **115200 baud** for data
and commands. Connect the Nano using a USB data cable and close any other serial
monitor using the same port. The Nano still needs its configured clock and
capture inputs; see [wiring](../Docs/Nano.Every/Wiring.md).

## Quick start

From the repository root, create a virtual environment for the recorder.

```sh
python3 -m venv build/capture-venv
```

Activate it with `source build/capture-venv/bin/activate` on macOS/Linux or
`.\build\capture-venv\Scripts\Activate.ps1` in Windows PowerShell. Install
`pyserial` and record into a fresh directory under the Git-ignored `workbench/`.

```bash
python -m pip install pyserial
python tools/nano_capture.py --out workbench/recordings/my-first-recording
```

On Windows use `python` in place of `python3` to create the environment. The tool
uses USB port metadata to select a single confidently identified Nano Every. If
there are zero or multiple matches, it lists the ports and exits. Select one
with `--port`.

```bash
python tools/nano_capture.py --list-ports
python tools/nano_capture.py --port /dev/cu.usbmodem1234 --out workbench/recordings/my-first-recording
```

Examples for other hosts (replace the port with the one listed on your machine):

```bash
# Linux
python tools/nano_capture.py --port /dev/ttyACM0 --out workbench/recordings/my-first-recording
# Windows
python tools/nano_capture.py --port COM5 --out workbench/recordings/my-first-recording
```

Stop with **Ctrl+C**. The tool reports its selected port, metadata readiness and
final capture/error counts. A serial disconnection ends the run; start another
recording after reconnecting.

## Options

| Option         | Behavior                                                                                               |
| -------------- | ------------------------------------------------------------------------------------------------------ |
| `--out DIR`    | Required for capture. Create DIR if needed and write the fixed output filenames below.                 |
| `--port PORT`  | Use this port instead of automatic Nano Every detection.                                               |
| `--list-ports` | List available serial ports and descriptions, then exit; no output directory is needed.                |
| `--baud N`     | Serial baud rate; default `115200`. Must match the firmware.                                           |
| `--passive`    | Send no commands. Wait indefinitely for valid metadata from the Nano before accepting structured data. |
| `--help`       | Show command-line help.                                                                                |

By default, capture sends `emit meta` after opening the port, retries at about
3 and 6 seconds if needed, and exits with an error if metadata is not ready
within 10 seconds. This command requests configuration and schema declarations;
data already streams continuously. It does not restart acquisition or change
firmware settings. Use `--passive` for a strictly listening connection. In that
mode metadata must arrive from firmware startup or a replay requested elsewhere.

## USB opens and processor resets

The reader requests DTR and RTS off before opening the port. This avoids an
unnecessary application-requested assertion, but an operating system or USB
driver can assert the lines during the open. `--passive` suppresses commands;
it does not guarantee a reset-free connection.

On the tested Nano Every and Mac, fresh opens with PySerial and Arduino's
serial-monitor backend both caused an UPDI reset. DTR/RTS off and clearing
`HUPCL` did not prevent it. The packaged Arduino megaAVR 1.8.8 MuxTO bridge
also requests a processor reset when it accepts serial configuration or a DTR
assertion; this is separate from the 1200-baud upload sequence. See the
[bridge source](https://github.com/arduino/ArduinoCore-megaavr/blob/1.8.8/firmwares/MuxTO/MuxTO.ino#L148-L159)
and [PySerial's open caveat](https://pyserial.readthedocs.io/en/latest/pyserial_api.html#serial.Serial.open).

For uninterrupted acquisition, keep one process and one serial handle open.
Reconnect displays or start another logical recording through that existing
reader without reopening or reconfiguring the hardware port. The library's
`Capture` and `run_capture` accept an existing serial object for this purpose;
closing a `Capture` closes its output files, not that serial object. A bench
comparison confirmed advancing uptime and consecutive PPS sequence numbers
across two sessions on one handle. A fresh open after the handle is closed can
reset again. The standalone CLI owns its port for its entire run, so stopping
and restarting it creates a fresh hardware connection. A reset-free fresh open
on this Mac has not been established; the IDE's apparent behavior should not
be relied on as a guarantee.

## Output files

The requested directory receives these seven files:

| File            | Contents                                                                                                                    |
| --------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `PCSW.CSV`      | One period per row: host receipt coordinates, five optical edges, sequence and drop counters, and environment (13 columns). |
| `PCPS.CSV`      | One PPS capture per row with host receipt coordinates, environment and optional UTC labels (15 columns).                    |
| `STS.CSV`       | `line_number,status_code,family,payload,raw` for status records.                                                            |
| `CFG.CSV`       | `line_number,key,value` for valid configuration metadata.                                                                   |
| `HDR.CSV`       | `line_number,tag,schema_id,fields,raw` for valid schema declarations.                                                       |
| `manifest.json` | Measurement schema, recording session, nominal tick rate and observed timing metadata.                                      |
| `wire_raw.log`  | Every byte received from the serial port, including malformed input and line endings.                                       |

The raw log is written before parsing. It has no added timestamps or markers.
The measurement CSVs use the **same column names and order as the Pi**:

```csv
receipt_utc,receipt_mono_ms,seq,edge0_tick,edge1_tick,edge2_tick,edge3_tick,edge4_tick,drop_ir,drop_swing,temperature_C,humidity_pct,pressure_hPa
```

```csv
receipt_utc,receipt_mono_ms,seq,edge_tick,pps_state_before,holdover_age_ms,cap16,latency16,now32,drop_pps,temperature_C,humidity_pct,pressure_hPa,pps_utc,pps_utc_source
```

The host stamps a line when its final serial chunk arrives. Lines completed
in the same read may have the same receipt timestamps. Counter values are
preserved and remain the timebase for measurement. The laptop leaves the
environmental fields blank because it has no attached environmental readings.
For compact `canonical_pps_v2` records the same PCPS header is used, with
`cap16`, `latency16` and `now32` blank.
A GNSS build using its managed receiver can send a PPS UTC label after the
capture record. The laptop retains the status line and joins it by sequence and capture
tick while the PCPS row is pending. Both UTC cells remain blank when the label
is unavailable at timeout or recording end. See the [CSV examples](../examples/README.md#compare-current-capture-csvs)
for differences by build profile and active reference.

Experimental firmware can emit a later `PPS_UTC_EST` status for an earlier
capture. To view these estimates alongside the original capture receipt and
measurement fields, run against a finished recording or a frozen copy.

```sh
python3 tools/derive_pps_utc.py /path/to/recording --out /path/to/PCPS.derived.csv
```

The command reads the bench wire log or Pi segment raw log and fills empty UTC
cells in a new CSV when sequence and capture tick identify one earlier capture.
`pps_utc_source=pps_count` identifies an estimate. Existing labels and recording
files are preserved. Strict UTC calibration and audit calculations exclude
count-based estimates.

Check resets and sequence gaps before combining recordings. For meanings of
the receipt coordinates and measurement fields, see the
[Pi recording format](../Docs/Raspberry.Pi/DATA_FORMAT.md#measurement-csvs),
the
[wire contract](../Docs/Development/Protocol_Wire_Contract.md) for field definitions and
[period and swing analysis](../Docs/Analysis/Clock_Swing_Analysis.md) for interpretation.

Capture refuses to start if **any** of those target files already exists. Other
files in the directory are allowed. Choose another directory or remove earlier
outputs yourself. There is no append mode, automatic session naming, rotation,
retention policy or reconnect loop. Files are flushed after each received chunk
and closed on shutdown; arrange sufficient disk space and any backups you need.

## Validation and recovery

Structured `CSW` and `CPS` rows are written only after a supported `CFG` and
both complete `SCH` declarations have arrived. Earlier data remains in the raw
log and is counted as skipped; it is not backfilled into the CSV files. Partial
serial reads are buffered until a complete line arrives.

Malformed rows, unknown tags and invalid integer values are counted and retained
in the raw log, then skipped in structured output. Empty lines are ignored;
whitespace-only lines are malformed. Valid data received before readiness is
counted separately from malformed data. A trailing incomplete line at shutdown
remains in the raw log and counts as malformed.

A malformed contract record clears both configuration and schema readiness
until valid metadata is restored. A line longer than 4096 bytes also clears
readiness and is retained only in the raw log. After readiness is lost, active
capture starts another metadata request/retry cycle with the same 10-second
deadline; passive capture continues waiting. Identical metadata replays are
accepted. An unsupported contract or change to the protocol, capture schemas,
nominal frequency or firmware identity stops the recording with an error;
start a new recording after resolving the cause. Extra configuration keys are
preserved as metadata and may change. See the
[host parser state machine](../Docs/Development/Host_Parser_State_Machine.md).

A reset with identical metadata is not an automatic file boundary: the original
counters remain in the same files. Check sequence gaps, resets and Nano drop
counters alongside the reported parse-error counts when assessing a recording.

## Analysis and tests

`PCPS.CSV` and `PCSW.CSV` are discovered directly by the analysis suite. Install
its separate dependencies and run it from the repository root:

```bash
python3 -m pip install -e .
python3 -m pendulum_analysis.suite ./my-recording
```

The suite defaults to a **16 MHz** nominal timer frequency; it does not read
`nhz` automatically from `CFG.CSV`. If your firmware declares another frequency,
pass the matching value explicitly, for example `--nominal-hz 8000000` for an
8 MHz build. Keep `CFG.CSV` and `HDR.CSV` with the recording as its capture
contract evidence.

No environmental measurements are supplied by this tool. For sensors, OLED,
web access and managed continuous recording, use the
[Raspberry Pi receiver](../Raspberry.Pi/README.md).

The former serial reference logger and Nano ingest example have been replaced
by this single capture command. Strict protocol checks live in the regression
tests, including comparison with actual firmware serialization. Fixtures are in
`tests/fixtures/nano_capture/`. Use the `capture` component group in the
[development and validation guide](../Docs/Development/Development_and_Validation.md#existing-test-entry-points)
for the wire checks and their metrology/Pi consumers.

## Replay the live period mean and forecast

`swing_forecast_replay.py` uses the same Pi `DisplayEstimator` and optional
`PeriodForecaster` as the live analysis service. Its baseline is the equal-weight
mean of the latest 300 complete periods. Recent RMSE uses the latest 300 scored periods. It has no serial I/O and needs only the
Python standard library. Its default cycle length is 0 (forecast disabled);
1 predicts the next period from the mean alone, and 2–120 learns an optional
repeating shape. A 15-period setting is useful for the evaluated Synchronome;
the model assumes neither that mechanism nor a two-second period.

```bash
python3 tools/swing_forecast_replay.py /path/to/segment/RAW.jsonl \
  --cycle-length 15 --output /path/to/new-result.json \
  --scores-csv /path/to/new-scores.csv
```

RAW is consumed in its recorded receipt order, including receipt timing for
staleness checks. A rotated segment without CFG needs an explicit
`--nominal-hz` fallback. Each replay starts fresh learning; it does not recover
prior segment state or acquisition connection/metadata-readiness transitions.
Fragments are counted and skipped; malformed records stop replay. Replay uses
one caller-specified configuration; it does not apply live configuration changes
recorded in `PI.CSV`. Evaluate a fixed-configuration interval rather than claiming
exact session reproduction after such changes.

For older recordings with only separate capture CSV files, explicitly select
hardware-event-order reconstruction and the declared timer frequency:

```bash
python3 tools/swing_forecast_replay.py Data/20260928_multiday_0 \
  --reconstruct --nominal-hz 16000000 --cycle-length 15 \
  --output /path/to/new-result.json
```

This merges PPS edges and completed period records in their shared timer domain. It
cannot establish original UART delivery order, batching or staleness. The first
stream edges must be less than half a uint32 wrap apart, and adjacent stream
gaps must be shorter than half a wrap. Sequence restarts are rejected; a whole
timer wrap during silence cannot be resolved from the separate files.

Results record ordering assumptions, source and implementation hashes, model
identity and configuration, full-record and post-learning prediction RMSE,
the same mean-only baseline error, and the final live-model snapshot. Optional
scores retain each prediction's origin and target sequence. The current target
is scored against its frozen earlier prediction before learning from that
observation. Error RMSE is a descriptive score, not a confidence interval.
Existing output files are never overwritten, and source captures are unchanged.
