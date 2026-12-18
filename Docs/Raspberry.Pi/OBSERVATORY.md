# Observatory dashboard reference

This describes implemented live dashboard behaviour. For stored observations and
statistical formulas, use [DATA_FORMAT.md](DATA_FORMAT.md#observatory-display-history);
for requests and limits, use [HTTP_API.md](HTTP_API.md). Settings and restart
requirements belong to [CONFIGURATION.md](CONFIGURATION.md). Physical acceptance
remains outstanding; see the [hardware acceptance checklist](HARDWARE_TESTS.md).

## Dashboard views

The dashboard has six tabs. **Overview** shows the existing 300-period rate,
current motion and environment, with a small freshness notice. Breakbeam centring
remains available as an expandable live diagnostic. **History** keeps the seven
synchronised stacked charts, shared range, cursor, zoom, session controls, CIPM-2007
air density and recorded estimator settings. **Cycle shape** shows the
live tick/tock timing and motion patterns and their variation across repeated
15-period cycles. **Configuration** keeps Pi live settings and supported current
Nano firmware controls separate. **Data & storage** contains
recordings, date-range exports, archive/storage status and externally recorded
backup status. **Health** contains acquisition, transport, GPS receiver,
NMEA/PPS and Pi UTC reference details. All Health and Data & storage sections start
collapsed, including the individual time-reference sections. Tabs support arrow,
Home and End keys.

History requests run only while its tab is open. Cycle shape uses the normal
status update and makes no additional requests. Detailed response, earthquake,
period phase and environmental regression work stays offline; their HTTP routes
are absent. The established acquisition and environmental enrichment paths are
unchanged.

Configuration lists all shared Pi settings (except the administrator token),
with the 18 live settings editable and restart settings read-only. Nano controls
match all 16 firmware tunables. Acquisition reads them once after each validated
connection, at least five seconds apart, and shows read progress and confirmed
values without a token. Automatic reads start only after fresh accepted period
and PPS captures are flowing, yield to the receive queue and stop after the
first failed read; they never repeat a batch or automatically retry. Manual **Get parameter** is also available without a
token. Saving Pi settings, setting Nano values and other Nano commands require
the administrator token. A reconnect discards old Nano values until read again.

Recorded files show plain-language contents alongside the original filename.
Host UTC ranges come from catalogue/manifest metadata; a file inherits its
enclosing segment's range, while session ranges cover catalogued closed
segments only. Missing coverage remains unknown. These ranges do not assert
continuous capture or exact event UTC, and active bounds are provisional.

## Operator logbook

History includes a collapsible [operator logbook](LOGBOOK.md). Its entry form is
already visible whenever expanded; all manual event types use **Save entry** or
**Cancel**, resetting the form in place. Settings for station/operator attribution,
IP/browser defaults, optional location and manual overrides are separately
collapsible. Saved events are linked to the history charts as markers or intervals;
drafts have none. These annotations do not alter measured values or continuity.

The logbook database is durable application data, independently backed up with
the recording data. Browser-local preferences are not the event store. See
[LOGBOOK.md](LOGBOOK.md) for attribution, source-event semantics and deployment.

## Period, rate and display timebase

The overview, OLED and ThingSpeak use one arithmetic mean of the latest 300 accepted complete periods. Each observation's four
beam intervals are calibrated with the qualified PPS dual-EWMA frequency
available when that observation arrives; later PPS observations do not
recalibrate earlier periods. The PPS model remains unchanged.

“Filling window” means fewer than 300 fresh complete periods;
it is not an accuracy guarantee. Beat rate is `120 / period in seconds`. Each period contains two swings,
one tick and one tock, so a two-second period gives 60 BPM. Gain/loss and BPM are calculated once
from that same period and shared by the displays and publisher. History uses
stored mean values; legacy EWMA values are never substituted into this series.

The Pi display's PPS calibration rejects early extra captures using an
expected-edge candidate;
the raw recorder still receives every parsed capture before that filtering.
Cold start accepts a one-second interval within ±10% of nominal. Once
calibrated, its acceptance window is ±1.25 ms around the predicted next edge.
A late edge establishes only a recovery candidate. The frequency estimator
still requires a plausible pair with Nano `LOCKED` status; this is independent
of the Pi's chrony/GPS UTC reference.

`pps_holdover_seconds` (default 180, range 5–86400) bounds reuse of the last good
calibration. Holdover begins when Nano reports non-locked status or calibration
is five seconds old. The HTTP overview and OLED show `HOLDOVER`; history stores
that quality and calibration age. Dashed chart segments mean learning or PPS
holdover, with the exact state at the cursor. At the limit, estimates pause and
rates become unavailable; raw PPS/period recording continues. Reacquisition
retains earlier mean observations if period continuity was preserved. After an
expired calibration, resumed values are provisional until 300 fresh
calibrated periods replace them. Missing time does not count towards filling.

A new capture session/serial timeline, sequence discontinuity in periods, invalid
period intervals or capture silence of ten seconds starts new display estimates.
There is no nominal-frequency fallback before qualified PPS calibration. Restarting the acquisition
process starts fresh clock, sequence and forecast state. Restarting only analysis
resumes its exact saved causal state and replay position. For a short acquisition restart,
a bounded checkpoint of calibrated individual periods can prime the mean after
fresh PPS qualification and a current period. The checkpoint must have been
saved less than 600 seconds ago; its latest 300 samples are reused provisionally. The dashboard shows “Restored / provisional”, checkpoint
age and fresh coverage; the OLED shows `MEAN300per restored`. Restored samples leave in capture order and never count towards the required 300 fresh complete periods. Same-boot age uses
the monotonic clock. Across Pi boots both the saved and current UTC must be
verified; an initially incorrect boot date cannot admit old samples. Incompatible,
corrupt, expired or future-dated checkpoints are rejected. The checkpoint is
written off-thread every 30 seconds and at graceful shutdown. It starts being
populated after this version is installed; existing aggregate history cannot
supply individually calibrated periods. Retained display history is not recalculated.
Changing the holdover limit alone does not reset estimates. ThingSpeak retains
its stricter fresh, locked PPS requirement and skips holdover observations.

## Velocity and estimated amplitude

The motion panel reports latest tick and tock passage speeds in mm/s and angular
semi-amplitudes in degrees, plus arithmetic means of the latest 300 valid fresh
periods. Each crossing is converted before averaging: speed is `3.79 / B`, with B
in seconds, and semi-amplitude is `speed * P / (2*pi*1242)` radians, with the full
period P in seconds. Semi-amplitude means centre to peak; peak-to-peak is twice
that angle. Velocity is displayed as a speed magnitude, not a signed left/right
component or the bob's linear speed.

The 3.79 mm effective optical path (2.52 mm feature plus nominal 1.27 mm slit)
is provisional. The 1,242 mm pivot-to-beam distance is the owner measurement.
The harmonic inference assumes the sensing region is near bottom dead centre;
optical thresholds, displacement from the centre and impulse acceleration limit
absolute accuracy. No mass or point-mass pendulum length is required. These
estimates do not correct the period or environmental model.

Two aligned history charts retain the separate tick/tock 300-period means. They
share the existing ranges, zoom, cursor, session selection and startup-estimate
control. The mean takes about ten minutes to fill. A normal analysis
restart restores motion samples. New acquisition sessions, discontinuities and
calibration interruptions start fresh motion samples. First installation adds
motion to existing analysis checkpoints without replaying old captures; earlier
history lacks these values. A deliberate history rebuild can calculate them
from retained input, using these same provisional assumptions.

## Individual-period forecast diagnostics

Optional causal forecast
state remains available through `/api/status`, saved analysis results and replay
tools. The `forecast_cycle_length` setting and timing estimator are unchanged.

## Breakbeam diagnostics

The breakbeam panel shows the same 300-period arithmetic means for `tick_open_us`, `tock_open_us`,
`tick_block_us` and `tock_block_us`, plus tick-minus-tock and block-minus-block
differences in microseconds. Positive means the tick interval is longer.
Open intervals come from edges 0–1 and 2–3; blocked intervals from edges 1–2
and 3–4. Each period has equal weight. All four means share the period estimator's
capture window, PPS calibration, filling state, resets and freshness handling.

The centring proxy is `100 * (mean tick - mean tock) / mean full period`.
Zero means equal open times. Block mismatch is separately expressed as a
percentage of the mean of the two averaged block durations. The half-cycle
difference compares `(tick + tick_block) - (tock + tock_block)`.
These timing diagnostics help guide sensor adjustment, but do not measure a
physical displacement or establish correct centring: motion asymmetry and
beam/flag geometry can also affect them. Tick/tock signs do not identify physical
left/right. Ratios are calculated from the duration averages, not averaged
per-beat ratios. They are live display diagnostics; recorded captures and the
retained history schema are unchanged.

## Target and retained trends

Choose a target full period in configuration (the 2-second preset is explicit)
to display estimated gain/loss. Positive rate means gaining time. The rate is
derived from each period estimate as `86400 * (target / measured_period - 1)`
seconds per day, without additional averaging; divide by 24 for seconds per hour.
An unset target leaves rate unavailable. Gain/loss is a rate estimate, not accumulated clock error.

Period and gain/loss history charts hide estimates flagged as learning by
default, including them in neither the trace nor its vertical scale. Select
**Show startup estimates** to inspect these provisional values as dashed traces.
The control redraws loaded history without another database request; observations
remain stored. Hidden startup intervals remain gaps, environmental charts keep
their readings, and settled PPS holdover estimates remain visible as dashed
traces. Retrospective environmental fitting is available through offline analysis only.

The seven history charts default to **Full range** vertical scaling, including
all eligible visible extrema. **Central 98%** remains an optional view. For each
trace, sort the eligible loaded readings and omit `floor(count / 100)` values at
each end when setting the limits, then combine the trace limits for the
shared chart axis. This preserves tick/tock and density-formula separation.
Traces with fewer than 100 readings use their full range; rate axes still include
zero. Triangles in the top/bottom chart margins and a per-chart count identify
readings outside the central range. The trace breaks at those readings; it never
connects ordinary values to a forced limit or bridges the omitted point. Keeping
the indicators away from the line prevents artificial stems and overlapping
markers from obscuring ordinary variation. Hover shows the original readings,
including both density formulas. Scaling uses the returned display observations, which may already be
reduced for the history point budget; it is not a percentile estimate of every
raw period. Changing scale redraws locally without a query, fit or stored-data
change. Existing gaps and startup visibility rules still apply.

History contains sampled capture-time display estimates and environmental readings, not raw
metrology. It follows recording enablement, persists without an open browser,
and has independent retention and size limits (30 days / 256 MiB by default).
It shares the existing overall data budget and free-space reserve. See
[data semantics](DATA_FORMAT.md) for what is stored and [storage policy](STORAGE.md)
for raw recordings, archives and exports. Older recordings are not automatically
imported into this new history.

Current history follows saved captures and backfills processing delays.
For older status-sampled history, short publication pauses (over three seconds, up to 30 seconds) and
Chrony diagnostic changes are persisted as diagnostic boundaries without
splitting valid measurements. Longer observation gaps, backwards monotonic time,
wall-clock corrections, recording pauses and write/queue failures still split
traces. Timing, temperature/humidity and pressure have separate continuity IDs,
so an unrelated sensor or timing outage does not break another valid trace.
Offline environmental regression still requires their combined measurement continuity.
Older history can join only narrowly identified short diagnostic boundaries
with matching capture and configuration provenance; raw records remain unchanged.

## Air density

Current density and the history stack display CIPM-2007. Historical values for
the previous formula remain stored but are no longer plotted or shown at the cursor. CIPM uses local absolute pressure, SHT41 temperature and humidity and an
assumed CO₂ concentration of 400 ppm. Density requires fresh inputs within
0–40 °C, 600–1100 hPa and 0–100% RH. The same equation is used continuously across
that temperature range, with estimates outside 15–27 °C flagged as extrapolated.
Environmental regressions and compensation studies run offline.

## Station reference

To declare when a clean period begins, place `station-reference.json` beside the
Pi configuration and make the file readable by the web service. Start from
the [station reference template](../../examples/station-reference.json) and supply your
station's timestamp with an explicit timezone and optional single-line note.
History labels selections before or spanning the boundary. Capture validity
and continuity checks still apply. History displays no boundary when the file
is absent. The note is visible to dashboard readers, so use only text you want
to share on your dashboard.

Keep a copy with the station's configuration backups. To label coverage in
an [offline response](../Analysis/OFFLINE_RESPONSE.md) from the same instrument, pass the
copied file to the prepare command.

## Operator adjustment annotations

An optional `operator-context.json` beside the Pi configuration uses the existing
`pendulum-operator-context.v1` schema. The HTTP reader validates at most 64 KiB,
filters supplied events to the selected period and displays their original
approximate-time labels. History marks these observations without splitting
capture traces, PPS calibration or rolling windows. The operator context is
read-only in this dashboard. It is never inferred from measured fluctuations.

## Live cycle shape and offline response

**Cycle shape** shows direction-centred midpoint half-period timing, median tick
and tock passage velocity and estimated angular semi-amplitude at each of 15
period positions. It starts after 15 consecutive accepted periods, then
fills the latest 300-period window, including partial cycles at its ends. Phase
counts can therefore differ while filling. The profile comes from the existing
live estimator; no historical scan or background job is started. Stale and PPS
holdover states remain visible.

Each metric has a pattern chart of phase medians and a collapsible variation
panel immediately below it. Both use the same periods. The variation panels
start closed, with each title, unit and typical range widths visible. Select a
panel’s summary to open or close its chart independently. Half-period timing
is in µs, passage velocity in mm/s, and estimated semi-amplitude in degrees (°).
The swing-duration pattern subtracts the pooled median of all valid passages in
each direction in the selected window from that direction’s phase medians.

The variation charts subtract each position and direction’s own phase median
from its percentile bounds, giving each range a local zero and each chart an
independent vertical scale. Thick bars span the 25th–75th percentiles (middle
50%). Optional faint whiskers span the 5th–95th percentiles (middle 90%) and
are shown by default. Ranges require at least two samples for that metric,
position and direction. A full 300-period window gives 20 observations per
position and direction. These linearly interpolated sample percentiles
describe observed variation across cycles, including drift within the window.
Confidence intervals for the medians would answer a different question about
estimation uncertainty.

The typical widths are the medians across available tick and tock positions
of the middle 50% and middle 90% range widths. The shared cursor shows the
signed range offsets when hovering over a variation chart. The passage table
keeps the medians, original percentile bounds on the pattern scale and each
metric’s sample count.

Swing duration is measured between consecutive optical passage midpoints. It equals
the exit-to-exit interval minus half the change in blocked-passage duration. The first tick after a continuity boundary has no
preceding blocked passage and is excluded. Each interval retains the PPS
calibration applied when its period arrived. Older motion checkpoints can retain
velocity/amplitude but acquire timing values only from new captures.

Positions follow Nano sequence modulo 15, with an arbitrary origin that can change
on reset. Tick/tock do not identify physical left/right. The optical profile is
not a force measurement, an independently identified impulse phase, or the
reference-corrected timing response. Geometry and amplitude remain provisional
optical estimates. Rate and longer-term motion trends stay in Overview/History.

Detailed response analysis is prepared and viewed entirely on a computer. It
retains independent means of exactly 15 valid PPS-calibrated periods and individual
periods corrected by a frozen zero-mean phase template, with original coverage,
reference lineage and target. The Pi no longer serves `/api/response` or a
prepared-result viewer. Existing derived artifacts are not deleted by this update.

Use the [offline response workflow](../Analysis/OFFLINE_RESPONSE.md) and downloadable
[command reference](../../Raspberry.Pi/pendulum_pi/static/offline-response.txt). Work from a verified
complete copy of enriched recordings and required frozen reference history.
Ordinary dashboard exports are bounded recording downloads; they do not promise
the complete evidence union or frozen reference cache.

## Backup status

The dashboard reads an optional `backup-status.json` beside the configuration,
at most 64 KiB. This is an external verification record and should identify the
backup time, location, manifest, verification and restoration evidence. The
page reports its recorded fields rather than performing verification itself.
Without this record it explicitly reports **No verified backup status available**.
Storage/archive status alone does not establish that an off-Pi backup is complete
or restorable.
