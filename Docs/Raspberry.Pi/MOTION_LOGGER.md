# SEN0405 motion logger trial

The optional logger samples the SEN0405 three-axis accelerometer alongside
normal clock capture. It uses the station's sensor bus (bus 1) and the
shared I²C recovery lock. The Synchronome installation was identified as an
LIS2DW12 on bus 1 at address `0x19`, with a `WHO_AM_I` value of `0x44`.
The logger verifies that identity before configuring the sensor. It defaults
to `0x19` and also accepts `--address 0x18` for the alternate address.

## Start a trial

On the Pi, run the command below using a deployed revision that includes
`record-motion`. Run as the `pendulum` service account so the logger can
access the sensor and the shared lock. The output path must be new, with an
existing parent, and outside the station's managed data, archive and runtime
directories. This example creates a private parent in `/var/tmp` and records
for two minutes.

```sh
trial_parent=$(sudo -u pendulum mktemp -d /var/tmp/pendulum-motion.XXXXXXXX)
sudo -u pendulum /opt/pendulum/venv/bin/pendulum-pi record-motion \
  --config /var/lib/pendulum/config.json \
  --output "$trial_parent/capture" \
  --duration-seconds 120
sudo -u pendulum cat "$trial_parent/capture/minute-summary.csv"
```

The default duration is 600 seconds, and the maximum is 86,400 seconds
(24 hours). Use Ctrl-C to stop early and flush the current minute and any
open event clip. For a first run, check that summaries appeared, that
`device_read_errors` and `device_fifo_overruns` stayed at zero, and that a
complete UTC minute contains roughly 6,000 samples. The first and last minutes
may be partial. Check the normal dashboard for fresh environmental readings
and continued clock capture. Keep the trial directory private and manage its
retention separately. The station archive and dashboard do not ingest it.

## Files and timing

The logger follows the Uno trial's 100 Hz, ±2 g, low-noise, high-performance
FIFO setup. Each axis is recorded as a signed 14-bit count at
0.244 mg per count. The directory contains these files.

- `raw-<session>-<minute_epoch>.csv.gz` contains one chunk per UTC minute.
  Columns are `host_epoch_ms`, `generation`, `sequence`, `elapsed_ms`,
  `x_counts`, `y_counts` and `z_counts`.
- `minute-summary.csv` contains `minute_epoch`, `samples`, `sequence_gaps`,
  `rms_x_mg`, `rms_y_mg`, `rms_z_mg`, `rms_vector_mg`,
  `peak_vector_mg`, `device_read_errors`, `device_fifo_overruns` and
  `clips_saved_total`. RMS and peak use the deviations from that minute's
  per-axis means. The last three columns are cumulative within the trial.
- `event-<session>-<generation>-<first_trigger_ms>.csv.gz` contains threshold
  clips in the same sample format. The default threshold is 150 mg of
  acceleration relative to a moving baseline. Override it with
  `--threshold-mg`. Clips retain up to ten seconds of context before the first
  trigger, close after ten quiet seconds or a 60-second trigger interval, and
  have a combined 32 MiB storage limit. Minute chunks continue when clip
  storage reaches that limit.
- `events.jsonl` contains trial settings, generation changes, I²C errors,
  FIFO overruns, threshold crossings and paths to saved chunks and clips.

The Pi anchors the trial to host UTC at startup. It estimates `elapsed_ms`
from the monotonic time of each FIFO poll, spacing its samples at the nominal
10 ms interval, and adds that elapsed time to the UTC anchor to get
`host_epoch_ms`. The timestamps are approximate and lack individual PPS
calibration. `generation` and `sequence` identify sensor restarts and ordering
within each generation. A FIFO overrun indicates at least one missing sample.
The logged overruns and sequence gaps cannot determine the full number lost.
