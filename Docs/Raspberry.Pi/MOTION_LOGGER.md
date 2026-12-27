# SEN0405 motion logging

The Pi installer enables the motion logger at boot by default. It samples the SEN0405
three-axis accelerometer at 100 Hz alongside optical clock capture. The
`motion_bus` setting defaults to bus 1, which uses the shared I²C recovery lock.
The logger checks the LIS2DW12 identity before configuring the device and
retries if the sensor is temporarily unavailable.
The `motion_address` setting defaults to decimal 25 (`0x19`).
Use decimal 24 (`0x18`) for the alternate address. Set `motion_enabled`
to `false` to opt out on an installation without a motion sensor.

On a Pi Zero 2 W with the HAT ID pins and camera interface available, set
`dtparam=i2c_vc=on` in `/boot/firmware/config.txt` to enable I²C-0 at boot.
Wire SDA to GPIO 0 (physical pin 27) and SCL to GPIO 1 (physical pin 28), and
set `motion_bus` to `0` in the station configuration. An alternate motion bus
must be dedicated to the accelerometer. Bus-1 recovery still serves the OLED
and environmental sensors on I²C-1.

## Dedicated-bus retries

The default I²C-0 path retries driver failures at five-second intervals. It
requires no recovery service to take readings. Only on a commissioned,
exclusively reserved BSC0 installation does the motion client coordinate
with the privileged worker. It closes failed handles and requests inspection
on every third consecutive I/O error. A successful read resets the streak.
Ordinary FIFO overruns never request pulses. See the
[hardware checks and commissioning requirements](I2C_RECOVERY.md#dedicated-motion-recovery).
Changing to this client requires a planned motion restart. Monitor-only
installations can keep their previous motion release pinned until then.
Check the `pendulum-motion` row in [Health → Pi services](SERVICES.md#pi-service-health)
for the running release.

## Continuous recordings

The service stores private recordings under
`/var/lib/pendulum-motion/continuous`. Each UTC day contains a separate
session directory for each process that recorded during that day. Crossing
midnight switches directories without restarting the sensor. A restart
creates a new session and preserves the earlier gzip chunks. A graceful stop
also writes the final partial minute.

Use the gzip chunks to review individual samples, `minute-summary.csv` for
RMS and peaks, and `events.jsonl` for device errors and FIFO overrun timings.
The event log includes live lock-holder observations after sustained contention.
Use the [bus lock diagnostics](I2C_RECOVERY.md#lock-hold-diagnostics) to match
those observations and completed holds to an overrun's drain interval.
Continuous mode saves all samples and skips duplicate threshold clips. The
summary's error and overrun totals count from the process's start, including
any earlier days in that process.

The logger suspends writes if they would consume the station's
`min_free_mb` reserve. The service retries when space is available, and
existing chunks are kept for operator-managed archiving. The 24-hour
Synchronome trial produced roughly 106 MiB of raw gzip chunks, about 38 GiB
per year at the same rate. Motion data has its own directory outside the
optical recording archive, dashboard, and routine station backup.

Check the service and list recent summaries on the Pi. Open the current
session's `minute-summary.csv` and confirm rows advance after each complete
minute. Check for sequence gaps and increases in read errors or FIFO overruns.

```sh
systemctl status pendulum-motion.service
sudo -u pendulum find /var/lib/pendulum-motion/continuous -name minute-summary.csv | sort | tail
```

## Start a trial

Threshold clips are available only during a trial. Plan for a gap in the
continuous recording. On the Pi, use a deployed revision that includes
`record-motion`. Run as the `pendulum` service account so the logger can
access the sensor and the shared lock. Stop the continuous service first to
release the accelerometer for the trial. The output path must be new, with an
existing parent, and outside the station's managed data, archive and runtime
directories. This example creates a private parent in `/var/tmp` and records
for two minutes. The trial defaults to address `0x19`. Add `--address 0x18`
for the alternate address.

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
retention separately. Start the continuous service again after the trial.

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
  trial clips in the same sample format. The default threshold is 150 mg of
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
If the Pi's realtime clock steps by at least one second during continuous
logging, the service logs the change and restarts with a fresh UTC anchor.
