# Pi HTTP interface

Use the documented named fields and allow additional object keys. The API
has no route-version prefix or schema negotiation.
[Implementation](../../Raspberry.Pi/pendulum_pi/web.py) ·
[Measurement and history fields](DATA_FORMAT.md) ·
[Settings](CONFIGURATION.md) · [Archive policy](STORAGE.md)

## Access and shared limits

All `GET` routes below are read-only and unauthenticated, including command-result
polling and downloads. `POST /api/commands` with `get PARAM` for an exact
documented Nano tunable also needs no token, but retains the JSON and same-origin
checks below. Administration (`POST /api/config` and all other Nano commands)
requires:

- A configured nonempty `api_token` and an exact `Authorization: Bearer TOKEN` header.
- `Content-Type: application/json` with a JSON body, at most 8192 bytes.
- If `Origin` is supplied, its scheme and authority must match the request, with
  no path, query or fragment. `Sec-Fetch-Site: cross-site` is rejected.

An empty configured token gives `403` for administration, a missing/wrong bearer
token gives `401`, origin failures give `403`, and a non-JSON content type gives
`415`. Bad JSON/input normally gives `400`; oversized bodies give `413`. The
application's handlers for `400`, `401`, `403`, `404`, `409`, `413`, `415`, `429`
and `503` return `{"error":"message"}`. Unsupported HTTP methods and unexpected
server errors are not covered by that JSON-error handler; clients must also
handle ordinary HTTP error responses.

Logbook `POST` and `PATCH` writes use the same JSON body limit and same-origin
checks, but do not require the administrator token or a login. They record LAN
operator observations, not administration commands. Machine/browser and operator
labels are attribution context, not authentication. Restrict access to the service
accordingly; see [logbook provenance](LOGBOOK.md#attribution-settings).

Responses set `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
`Referrer-Policy: no-referrer` and a same-origin content-security policy. There is
no built-in TLS. Use the [deployment network guidance](CONFIGURATION.md#administrator-token-and-network-access)
for access to credentials and recordings.

The supplied server uses six request threads, at most 24 connections, backlog
24, a 30-second channel timeout, an 8 KiB request-body limit and a 16 KiB request-header
limit. Application semaphores allow two combined archive/individual downloads
and two concurrent history queries per web process. They return `429`
when occupied. The two download routes share a 512 KiB/s source-byte budget per
web process. Reads are paced before streaming or compressing each chunk.
Status, catalogue and file browsing remain independent of that budget. The
channel timeout is not a promise that every computation or stream finishes
within 30 seconds. Configuration saves and command submissions use a thread lock and the
shared runtime file `web-mutation.lock`.

## Route inventory

| Method | Route                         | Result / purpose                                                |
| ------ | ----------------------------- | --------------------------------------------------------------- |
| GET    | `/`                           | Dashboard HTML                                                  |
| GET    | `/static/<path:filename>`     | Bundled dashboard assets, using Flask's static-file handler     |
| GET    | `/api/status`                 | Acquisition, display, environment and storage health snapshot   |
| GET    | `/api/health/services`        | Cached service state, releases, activity and deployment history |
| GET    | `/api/history`                | Bounded sampled display-history query                           |
| GET    | `/api/logbook/context`        | Detected connection/browser attribution defaults                |
| GET    | `/api/logbook`                | Bounded event timeline, intervals and reported state            |
| GET    | `/api/logbook/events/<ident>` | One event, optionally including its revision history            |
| POST   | `/api/logbook/events`         | Record one manual operator event                                |
| PATCH  | `/api/logbook/events/<ident>` | Append an audited correction to an event                        |
| GET    | `/api/config`                 | Redacted configuration and editable-field list                  |
| POST   | `/api/config`                 | Save validated live settings                                    |
| POST   | `/api/commands`               | Queue one permitted Nano command                                |
| GET    | `/api/commands/<ident>`       | Poll one command result                                         |
| GET    | `/api/catalogue`              | Paginated completed recording sets                              |
| GET    | `/api/export/estimate`        | Validate selection and estimate an archive download             |
| GET    | `/api/export`                 | Stream a selected recording collection as tar.gz                |
| GET    | `/api/files`                  | Paginated recording-directory listing                           |
| GET    | `/api/download/<path:value>`  | Download one permitted recording file                           |

`HEAD`/`OPTIONS` behaviour is supplied by Flask for the registered routes.
History queries reject unknown query keys; clients should send only
the parameters documented below.

## Service inventory

`GET /api/health/services` returns `sampled_utc`, `refreshing`, `services` and `deployments`.
The first request starts a background check and can return a null sample time.
While refreshing, the endpoint serves the previous snapshot. The Health tab
checks again for the completed result. Probes run only on demand, at most once
per ten seconds, independently of the live measurement endpoint.

Each row identifies the unit, display label, active state and substate. The
installed revision comes from the managed release associated with that service.
Uptime is in seconds. Restart counts are systemd's automatic restarts, so a
manual restart can change uptime without increasing that counter. Timed jobs
include the next scheduled UTC run when available. Each last-success timestamp
has a label explaining what was observed. Backlogs include a count and its unit.
Missing evidence and inapplicable values use JSON null. The response excludes
command arguments, private file paths, log contents and station credentials.

The I²C worker row includes `recovery` with `state`, `attempts`, `blocked`,
`pending_restore` and `updated_utc` from the current invocation. Missing or
invalid evidence yields null. The separate watchdog time measures liveness.
The same row can include `recovery_buses`, keyed by `0` and `1`. Each bus
reports mode, state, observed faults, persistent incidents, attempts, releases,
failures, resumptions and the latest event with its UTC timestamp. Counters
cover observed events since boot. Unavailable evidence yields null. See
[recovery evidence](I2C_RECOVERY.md) for interpretation.
The host diagnostics and clock-save rows include `revision_scope` as `running`,
`next_run` or null. The probe checks the installed files against the diagnostics
receipt and loaded units. Unverified revisions remain null.

For an idle scheduled job, `revision` identifies its next configured release.
`deployments` contains up to 12 recent attempts, newest first. Each item
includes `utc`, the candidate's 40-character Git `revision`, service `targets`,
a `full` boolean and a `result` of `activated`, `rolled_back` or `failed`.
For example, a `thingspeak` target can represent selecting the next scheduled
command. A failed or rolled-back candidate may differ from a service's current
revision. The first snapshot or a station without readable history returns an
empty list. Clients supporting older releases should also accept an absent
`deployments` field. The existing probe reads this bounded local history when
sampling the service inventory.

## Status and live display

`GET /api/status` combines enrichment’s `status.json` and `receiver.json`
with `analysis.json` and `storage.json`. The enrichment reader incorporates
transport state from the raw worker’s `nano-receiver.json`. Web requests
never open USB or I²C devices. Without an acquisition snapshot the response
contains only a sparse set of fields including derived health. Normal snapshot groups include `version`, `source`,
`boot_id`, `updated_utc`, `updated_monotonic`, `uptime_seconds`, `connected`,
`ready`, `capture_stale`, `last_capture_age_seconds`, `transport`, `logging`,
`counters`, `contract`, `latest`, `display`, `history`, `time_health`, `gps_health`,
`environment`, `oled`, `nano_tunables` and `config_error`. The web layer adds `storage`,
`backup`, `service_stale`, `snapshot_age_seconds` and `healthy`. `backup` is a
bounded receipt read from the configuration directory’s `backup-status.json`; it
reports externally verified backup metadata when present and otherwise reports
that no verified status is available. It is not a live backup check or proof of
physical restore. `analysis` separately
reports processing lag, saved data time and analysis-service freshness; `healthy`
is capture health. `logging.written_capture` and `logging.committed_capture`
distinguish written from durable captures. `measurement_observed_utc` identifies
the saved result time. Opening a page does not advance it.

`capture_stale` and `last_capture_age_seconds` describe the last accepted
capture at the acquisition snapshot. `capture_state` distinguishes `recent`,
`no_recent_capture` and `processing_backlog`. A backlog requires live,
queued capture candidates and a lagging processing frontier on the validated
connection, with no newly reported receive queue drops. A fresh independent
receiver snapshot for the same acquisition process and connection can also
identify a backlog during a stale acquisition heartbeat. `last_enqueued_capture_age_seconds`
and `capture_processing_lag_seconds` describe the receiver evidence and
input processing delay. The saved measurement and recording health indicators
retain their own freshness checks.

The legacy-named `last_swing_received_monotonic` records receipt of a complete PCSW period record.
It and `last_pps_received_monotonic` identify the
latest accepted, nonduplicate CSW and CPS receipts in acquisition, independently
of analysis progress. They are null before receipt and after acquisition
recovery until fresh validated records arrive. These are Pi-local monotonic
timestamps, not Nano edge UTC. The OLED uses them for its three-second feed
warnings, evaluating feed age at a fresh acquisition snapshot's observation time
rather than adding later display/publication delay. A snapshot that certifies a
three-second feed gap still warns. Acquisition and analysis/result freshness
remain separate.

A snapshot is fresh when its monotonic age is between zero and five seconds.
Storage has its own age and `stale` flag, with a threshold of
`max(15, 3*storage_interval_seconds)` seconds. Missing or invalid ages are stale.
A stale acquisition snapshot makes available chrony/gpsd status unavailable;
GPS fix/satellite values are cleared. `healthy` requires fresh, running,
connected, metadata-ready acquisition, recent captures, no configuration or
logging error, and active recording when recording is enabled. It does not
assert chrony synchronisation, sensor health or successful archiving; inspect
those groups separately. [TIMEKEEPING.md](TIMEKEEPING.md) owns UTC interpretation.

The current `display.window` contains one PPS-calibrated 300-period
mean: `model`, `window_periods`, `window_seconds`, `count`, `elapsed_seconds`, `filling_periods`, `filling_seconds`,
`learning`, `period_us`, `beats_per_minute`, `gain_seconds_per_day`, and component/balance
metrics. One period contains two swings (beats). A 2 s period gives
`beats_per_minute=60`. Earlier snapshots used `bpm=30` for oscillations per
minute. `tick_open_us` and `tock_open_us` are the beam-open components for
each direction. Their corresponding blocked durations are `tick_block_us` and
`tock_block_us`. `model=period_mean_300periods_pps_dual_ewma_v2` identifies calibration by the
unchanged PPS dual EWMA. OLED and HTTP use the same snapshot; ThingSpeak reads
these values directly. There are no current `display.short`/`display.long` period
estimators. `display.pps` still exposes its existing fast, slow and blended PPS
frequency estimates.

`display.available`, `display.stale`, `display.timebase` and `window.learning`
must be interpreted together. A fresh but filling mean is provisional until
300 fresh complete periods accumulate. There is no nominal calibration fallback.
Calibration expiry or stale period evidence masks current mean values and the
next forecast. After calibration resumes, previous measurements may remain in a
provisional refilling mean, with 300 fresh complete periods required before it is ready.

`display.motion` identifies `model=optical_motion_station_geometry_v2` for
configured geometry or `model=optical_motion_3.79mm_1242mm_v1` for legacy geometry, with
`available`, `stale`, `revision`, geometry (`effective_path_mm`,
`pivot_to_beam_mm`), `count`, `window_periods`, `learning`, `latest`, `mean` and
`cycle`. The geometry and estimates that require an unset dimension are null.
If calibration history is unavailable, `model=optical_motion_geometry_unavailable`
identifies captures without motion estimates.
Both value groups have `tick_velocity_mm_s`, `tock_velocity_mm_s`,
`tick_amplitude_deg` and `tock_amplitude_deg`. History schema 4 stores the four
mean values as selectable series, with `quality.motion_learning`,
`quality.motion_count`, geometry provenance and separate motion continuity.
Older points have null motion values. `cycle.periods=15` counts periods per pattern,
and `cycle.half_phases=30` counts swing positions. `cycle` also reports `complete_cycles`,
`candidate_phase` and 30 `points` containing `phase`, `side`, `count`,
`velocity_mm_s` and `amplitude_deg`. Parent display/capture freshness still gates
all current readings. See [motion interpretation](OBSERVATORY.md#velocity-and-estimated-amplitude).

`display.forecast` is the optional causal next-period diagnostic, with
`enabled`, `cycle_length`, `model`, `version`, `half_life_seconds`, `learning`,
`available`, `stale`, `revision`, `reset_reason`, `next`, `last`, `results` and `recent`.
`next` binds its frozen duration, mean-only baseline and learned pattern to
`origin_seq` and `target_seq`. `last` retains the scored observation, frozen
prediction and signed errors; `recent` reports pattern and baseline RMSE over a
300-scored-period window. Disabled, unavailable or stale forecasts
have no next prediction. Errors are observed minus predicted duration. Sequence
gaps and unavailable calibration reset the forecast; it does not feed the rate
estimate. Historical scored values remain historical diagnostics, not current
predictions. `results` contains up to 120 scored results for the current model
revision, including `elapsed_seconds` and `observed_epoch` (Pi receipt time,
nullable for offline callers). It survives stale polls and clears on model reset.
`window_seconds` reports the actual measured duration of the included periods; it
is not a fixed time cutoff. `filling_periods` counts fresh calibrated periods
towards 300. `window.priming` reports `active`, `restored_samples`, `fresh_periods`, `fresh_seconds` and
`checkpoint_age_seconds`; active restoration is provisional. `mean_checkpoint`
reports checkpoint worker/restore health separately from capture health.

The **Cycle shape** tab reads `display.motion.cycle` from the normal status
response. It makes no separate query and performs no retrospective analysis.
Positions are sequence-relative median optical estimates from the latest
300 period records. The window can include partial 15-period cycles at its ends.
Each phase includes `count` motion samples and `half_period_count` timing samples.
The median fields are accompanied by `half_period_p05_us`, `half_period_p25_us`,
`half_period_p75_us`, `half_period_p95_us`, and the equivalent
`velocity_p05_mm_s` / `velocity_p25_mm_s` / `velocity_p75_mm_s` /
`velocity_p95_mm_s` and `amplitude_p05_deg` / `amplitude_p25_deg` /
`amplitude_p75_deg` / `amplitude_p95_deg` fields. Percentiles are linearly
interpolated from each phase's observations in the same rolling window and
are null with fewer than two applicable samples. Timing bounds subtract the
same selected-window direction median as `half_period_deviation_us`; velocity
and amplitude bounds remain in their absolute units. These ranges describe
observed spread, not confidence intervals.
Detailed response preparation and viewing are [offline only](../Analysis/OFFLINE_RESPONSE.md);
`/api/response` is absent.

## History queries

The response includes bounded `operator_context.events` annotations from the
configuration directory’s `operator-context.json`, filtered to the requested
receipt-time range. These are operator reports, not capture events; they annotate
plots and do not alter capture continuity, calibration or rolling windows. Invalid
or unavailable context is reported as `operator_context_error`.

Both History and Logbook return `reference_boundary` from the optional
[station reference](OBSERVATORY.md#station-reference). It is null when absent
or invalid. Invalid or unreadable configuration also sets
`reference_boundary_error`. A configured value includes UTC `occurred_at`,
`source`, `title` and `notes`.

The detailed chart response, reduction, estimator provenance and continuity
boundaries are owned by
[observatory display history](DATA_FORMAT.md#observatory-display-history).

| Route                      | Parameters and bounds                                                                                                                                    |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/api/history`             | `start`, `end`: finite Unix seconds, `0 <= start < end`, at most 366 days; defaults: last hour ending now                                                |
| `/api/history`             | `max_points`: integer 32–2000, default 1000; optional `session`: 1–128 letters/digits/underscore/dot/colon/hyphen                                        |
| `/api/history`             | `series`: optional comma-separated allowed series names; at most 9 names, each at most 40 characters; see history owner for names                        |

Unknown parameters, invalid ranges, unrecognised series and invalid session
identities return `400`. The history route returns `503` for database/filesystem
unavailability. The history query has an eight-second execution budget covering SQLite and
summary reduction. Responses use the compact `chart-v2` projection described in
the history owner. Larger responses use low-effort gzip when accepted by the
client; compression does not change values or the point budget. Optional display
fields have a fixed nullable shape: absent recorded values appear as JSON `null`.
Missing historical learning flags still mean `true`; explicit `null` and `false`
flags retain their recorded meanings. Selected observation IDs, values,
continuity and targets are preserved. Full stored provenance remains available
in the history database and recordings.
The history point budget can reduce the returned chart representation;
read its reduction metadata. None of these routes scans raw recordings. There are fifteen available history series;
the current HTTP parser limits an explicit list to nine names. Omit `series`
to select all fifteen. Current records fill `window_period_s` and
`window_rate_s_day` from the shared 300-period mean; retired period EWMA columns
remain only for historical records and are null for new ones. The mean's current
model identity distinguishes PPS dual-EWMA calibration from earlier mean records;
older stored model identities and values are preserved. See the history owner
for schema-3 migration and model boundaries. Current chart means do not fall
back to historical EWMA series.

## Operator logbook

`GET /api/logbook/context` returns `defaults` (`station`, `operator`, `ip`,
`browser`, `location`), `observed` connection metadata and `location_role`.
The observed IP is the connection peer: forwarded headers are not trusted as
identity. Their presence is reported as `proxy_headers_present`. Browser details
are the reported user-agent. No geolocation lookup or permission prompt occurs on
this route. Device coordinates are optional client-supplied settings, separate
from the clock's site.

`GET /api/logbook` accepts only `start`, `end` and `limit`. Times are ISO timestamps
with explicit timezone or numeric Unix seconds. The default range is the last
30 days ending now; the maximum is 366 days. `limit` is 1–1000, default 500.
The response contains `events`, `intervals`, `state`, `start`, `end`, `truncated`,
`followups`, `latest_entry` and `reference_boundary`. `followups` includes
`open_services`, `deferred`, their corresponding `*_total` counts and `truncated`;
each list contains at most 20 current records regardless of the chart date range.
COA entries marked **In progress** remain open intervals until completed.
State is the last reported case/clock state, not a sensor
assertion. The reference boundary is operator-declared context; it is not a
fabricated measurement or event. Logbook queries are separate from `/api/history`
and never change measurement values, analysis windows or capture validity.

`GET /api/logbook/events/<ident>` returns `{"event":{...}}`. Add `revisions=1`
to include all saved revisions, oldest first; the default is `revisions=0`.
Unknown query keys or other `revisions` values return `400`.

`POST /api/logbook/events` accepts `type`, optional `title`, `occurred_at`,
`end_at`, `time_certainty`, `notes`, `details`, `attribution`, `related_ids`,
`assessment` and `client_id`. Allowed manual types are `note`, `case-open`,
`case-close`, `check`, `winding`, `time-set`, `rating`, `stoppage`, `restart`,
`coa`, `disruption` and `reference`. Omitted occurrence time or `"now"` resolves
when saved. `time_certainty` defaults to `exact`; other values are `approximate`,
`bounded`, `observed` and `predicted`. `end_at` cannot precede the occurrence.
Bounded events require `details.time_bounds` with explicit `lower` and `upper`
timestamps enclosing the occurrence. Comparison windows in `details.comparison`
use paired `before_start`/`before_end` and `after_start`/`after_end` timestamps;
each included pair must be in chronological order.

Notes are at most 4000 characters, a title 160, station/operator labels 120 each,
reported IP 128 and browser text 512. `details` is a bounded JSON object, not
executable instructions. A general note needs text; rating needs `details.method`
and `details.change`; COA needs `details.reason`; deferred tasks need a reason
and next action. `attribution` accepts station/operator, reported IP/browser,
optional location and provenance. The server adds its independently observed
connection data, recorded time and a bounded snapshot of displayed status.
Location edits marked manual discard detected accuracy/fix time. Clearing location
also removes location provenance from future entries.

Success is `201 {"event":{...}}`. The returned stable ID and revision 1 identify
the durable record. A retry with the same `client_id` and matching content returns
the existing event; conflicting reuse returns `409`. Internal source integrations
use stable source IDs and automatic provenance; the public create route cannot
submit automatic event types or spoof an automatic source. The logbook has no automatic feed from the
[case motion recorder](MOTION_LOGGER.md) or external seismic services. The analysis service observes
fresh acquisition status approximately every five seconds. After its first
baseline it records evidenced application restarts, detected recording-gap
intervals and an informational `processing-lag` event when delayed acquisition
still has fresh capture candidates queued. A current receiver observation from
the validated connection can also establish the informational event during a
stale acquisition heartbeat. Gap detection uses capture loss, stopped
acquisition and unavailable recording. The events document the
observed acquisition state and detection time.

`PATCH /api/logbook/events/<ident>` requires the current integer `revision`, a
nonempty `correction_reason`, optional `editor` attribution, and the changed
event fields. Success is `200 {"event":{...}}` with an incremented revision.
Earlier revisions, original attribution and retry identity remain intact.
Automatic detection facts cannot be corrected through this route; add notes,
assessment or related event IDs. A stale revision returns `409`; an absent
event returns `404`. Invalid input returns `400`. Database/filesystem failure
returns `503` and does not stop acquisition. There is no delete route.

Storage and deployment details are in [LOGBOOK.md](LOGBOOK.md).

## Configuration

`GET /api/config` returns:

```json
{"settings": {"...": "all shared settings except api_token"}, "editable": ["..."], "nano_parameters": {"...": {"type": "integer", "min": 1, "max": 15, "default": 3, "label": "...", "description": "..."}}, "administration_enabled": true}
```

Paths are strings (or null for an unset archive). `GET /api/config` includes the
latest saved calibration in its settings. `POST /api/config` accepts a
nonempty object containing only live field/value changes, for example:

```json
{"target_period_s": 2.0, "forecast_cycle_length": 15}
```

Save `optical_path_mm` and `pivot_to_beam_mm` in a separate patch from other
settings. This updates the calibration history at the current durable Nano
receipt frontier and leaves the shared station configuration untouched.

The full resulting settings must pass the [configuration constraints](CONFIGURATION.md).
Success is `200 {"saved":true,"applies":"within one second"}`. The response
confirms a saved Pi configuration; the acquisition reload normally occurs on its
one-second periodic cycle. It is not an acknowledgement from a running Nano or
proof that acquisition is currently running. Invalid fields, types or coupled
values return `400` and leave the saved settings unchanged. Retired
`short_minutes` and `long_minutes` are rejected in API patches; only loading an
existing configuration file ignores them. Current settings expose no period mean
window or pattern adaptation-rate setting.

## Nano commands

`POST /api/commands` requires exactly `{"command":"TEXT"}`. The Pi accepts only
these case-sensitive command forms, with exact single spaces and a maximum of
63 characters:

- `get PARAM`
- `set PARAM UNSIGNED_INTEGER`
- `emit meta`
- `emit startup`
- `repair eeprom`

The exact supported tunable names and firmware limits are returned in
`GET /api/config` as `nano_parameters`; defaults describe firmware, never a
confirmed device reading. A `get` for one of those exact names needs no token,
even when administration is disabled. Other commands keep administrator
authentication. All submissions retain same-origin/JSON and bounded queue checks.

Acquisition automatically reads each supported tunable once per validated serial
connection, at least five seconds apart, giving explicit queued commands
priority. Automatic reads require accepted period data less than five seconds old,
accepted PPS data less than three seconds old and an empty receive queue. The
batch runs once per connection and stops after its first failure without retrying. `GET /api/status` includes
`nano_tunables` with `generation`, `state`, `values`, `errors`, `pending`,
`complete`, `fresh`, `updated_monotonic`, `age_seconds`, `automatic_stopped`,
`fence` and `error`. Values come only from
matching sent get/set acknowledgements on that connection. Reconnects clear
values; automatic read failures are reported without retrying or reconnecting
the serial link. A timed-out read must pass an ordered metadata acknowledgement
before any later command is sent. If that response fence fails, commands pause
for the connection (`state: blocked`); capture continues, and queued requests get
an explicit not-sent error. A new validated serial connection clears the pause.
Monitoring never supplies a default as a current value.

`nano_tunables.commissioning` maps commissioning parameter names to objects
with `label`, numeric `value` and formatted `display`. The values come from
the latest supported Nano settings report on the validated serial connection.
The map is empty when the report or connection is unavailable.

`PARAM` starts with an ASCII letter followed by letters, digits or underscores.
A set value uses decimal digits and must not exceed 4294967295. The Pi validates
syntax; the Nano validates supported parameters and firmware value limits. See
[Command_Interface_Contract.md](../Development/Command_Interface_Contract.md) for exact
firmware meanings, EEPROM saving/repair and acknowledgement content.

Success returns `202 {"id":"<32 lowercase hex characters>","state":"queued"}`.
This means the request was written to the runtime queue. It does not mean serial
transmission or execution. At most 32 queued/recently in-flight request identities
are accepted; further requests get `429`. A command/results directory scan reaching
512 entries gives `503` and requires acquisition maintenance. Posting is possible
while acquisition is unavailable, but the request can then expire.

Poll `GET /api/commands/<ident>`. A malformed identity or absent result gives
`404`. Results contain `id`, `command`, `state`, `updated_monotonic`, and usually
`response` (the initial web-written `queued` result omits `response`). Runtime
monotonic timestamps are for local freshness, not portable UTC. State meanings:

| State     | Meaning                                                                                           |
| --------- | ------------------------------------------------------------------------------------------------- |
| `queued`  | On disk, or acquisition accepted it and is awaiting serial transmission                           |
| `sent`    | Serial owner reported transmission; awaiting a matching Nano status acknowledgement               |
| `ok`      | Matching `STS` success observed after sending, in the same serial connection generation           |
| `error`   | Validation, expiry, transport/interruption or Nano error; inspect `response` for execution status |
| `timeout` | No timely matching acknowledgement; execution/persistence may be uncertain                        |

Acquisition dispatches one command at a time, only with a connected serial source
and validated metadata. Replay/demo commands fail in acquisition. Unsent requests
older than 30 seconds or predating acquisition startup are rejected; mutations
are never automatically replayed after restart. The ten-second acknowledgement
timer starts when acquisition accepts a request for dispatch, and timeout is
checked only after the receive-event queue is empty so an already-received
acknowledgement is not discarded behind captures. A timed-out parameter read
uses the ordered metadata acknowledgement described above. A timeout on other
commands blocks dispatch and forces a transport reconnect and metadata rejoin.
Polling
also presents a `timeout` when a stored `queued`/`sent` result is over 30 seconds
old; this is a response overlay, not a cancellation or durable state transition.
Acquisition retains only the most recent 256 result files by modification time;
results are runtime state and can disappear on reboot.

Matching success uses command verb/parameter and connection generation; the wire
has no transaction identifier. For mutating commands whose successful firmware
path saves EEPROM, `ok` reports the firmware's verified-save acknowledgement.
The Pi does not independently read EEPROM back. An ambiguous timeout or transport
error still requires inspection before resubmission, because execution may have
occurred even if its acknowledgement was lost.

## Catalogue and exports

`GET /api/catalogue` reads the storage worker's completed-set catalogue. Optional
`start` and `end` must be supplied together as ISO dates (`YYYY-MM-DD`, midnight
UTC) or ISO timestamps with an explicit UTC offset. The end is exclusive and must
be later than the start. This date syntax differs from history's numeric Unix
seconds. With no range, it lists all catalogued sets.

`cursor` is an integer offset, default 0, allowed 0–1000000; `limit` is 1–100,
default 50. Results are sorted descending by start time and path. The object
contains `segments`, `total`, `updated_utc`, `time_semantics`, and `next_cursor`
(integer or null). Each segment exposes identity/path/session/segment, coverage,
`files` and `archive` information described in
[manifest and catalogue metadata](DATA_FORMAT.md#manifest-and-catalogue-metadata).
A missing catalogue behaves as an empty catalogue; an invalid or over-32-MiB
catalogue gives `503`. Pagination is an offset over the current catalogue, not a
stable snapshot across requests.

`GET /api/export/estimate` and `GET /api/export` require the same `start`/`end`
range syntax. `kind` is `measurements` (default: PCSW/PCPS), `summary` (SUMMARY)
or `full` (PCSW/PCPS/STS/PI/RAW/SUMMARY). Selection includes whole overlapping,
cleanly closed segments using host-recorded coverage, including recorded clock
excursions; it is not an event-UTC filter. Active segments are excluded. Expired
local files are reported as unavailable; these routes do not fetch archive copies.

The estimate returns `format_version: 1`, `kind`, `requested_start_utc`,
`requested_end_utc_exclusive`, `time_semantics`, `segment_count`, `segments`,
`unavailable_file_count`, `source_bytes`, `maximum_download_bytes` and
`download_limit_bytes`. Segment provenance records retained and unavailable files,
identity and coverage. The byte maximum includes conservative tar/gzip overhead,
not just source file bytes. Both estimate and download reject an estimate above
`export_max_mb` with `413`.

Download returns `application/gzip`, attachment `pendulum-<kind>.tar.gz`, with
`X-Export-Maximum-Bytes`. It streams without a temporary archive and includes
`export.json`, per-segment manifests and selected plain/gzip files in their session
folders. The embedded `export.json` contains selection/provenance fields; byte
estimates are added to the HTTP estimate after that embedded payload is built and
are not included in it. Extract before offline analysis; preserve boundaries.

Invalid date/kind gives `400`; no overlapping completed sets or no retained files
of that kind gives `404`; duplicate identity, unsafe paths, unavailable/changed
catalogued members or missing manifests gives `409`. Malformed coverage or a
busy/unavailable catalogue gives `503`. Catalogue/estimate hold a shared storage
lock during planning; exports hold it through streaming. Maintenance takes the
exclusive lock, and new locked reads fail promptly with `503` while it runs.
Errors occurring after stream headers have been sent may terminate the download;
clients must handle incomplete archives rather than expect a JSON error then.

## Individual file browsing and downloads

`GET /api/files` takes `path` relative to `data_dir` (default empty root), plus
`cursor`/`limit` with the same numeric bounds as catalogue pagination. It returns
`path`, `entries`, `next_cursor`. Entries have `name`, `path`, `directory`,
`bytes` (null for directories) and `modified` (Unix seconds). Ordering is the
filesystem's iteration order, not sorted. The cursor indexes directory entries,
including skipped entries; each request scans at most 1000 entries beyond its
offset. Concurrent file changes can alter subsequent pages.

Each entry also includes `label`, `description`, nullable `recording_start_utc`
and `recording_end_utc`, `coverage_scope`, `recording_state` and
`host_clock_warning`. Segment/file ranges describe the enclosing segment's
host-clock interval from catalogue or bounded manifest metadata. Session ranges
cover `catalogued_closed_segments` only, not necessarily the entire session.
They do not prove capture continuity or exact event UTC. Active bounds are
provisional. Missing/corrupt metadata leaves null ranges while browsing remains
available; modification timestamps are never used as recording coverage.

Path components must match `[A-Za-z0-9][A-Za-z0-9_.-]{0,95}`, may not be `.` or
`..`, and paths may contain at most four components. Symlink traversal is refused.
Only directories within the listing depth and allowlisted files are returned.
A missing data root returns an empty root listing; absent/unsafe subpaths give
`404`. Listing itself does not take the shared storage lock.

`GET /api/download/<path:value>` allows only regular, non-symlink files beneath
the data root whose final name is PCSW.CSV, PCPS.CSV, STS.CSV, PI.CSV, RAW.jsonl,
SUMMARY.CSV, manifest.json or catalogue.json; gzip variants are permitted only
for CSV/JSONL files. It returns an `application/octet-stream` attachment with
`Content-Length` for a fixed prefix observed when opened. It can download active
files. Plain CSV/JSONL prefixes end at the last complete newline found in the
last MiB (`409` if none exists); JSON and compressed files use their observed
byte length. This is not an atomic multi-file snapshot. A missing/unsafe file
gives `404`, maintenance contention gives `503`, and this route shares the two
active-download slots with `/api/export` (`429` when full). There is no
`export_max_mb` ceiling on an individual-file download.


### Derived air density

`/api/status.environment` includes `density_kg_m3`, `density_legacy_kg_m3`,
`density_delta_kg_m3`, `density_delta_ppm`, `density_model`,
`density_co2_ppm`, and `density_extrapolated`. Both sensor channels must be fresh.
The observatory evaluates CIPM-2007 over 0–40 °C, 600–1100 hPa and 0–100% RH,
with CO₂ assumed at 400 ppm. The extrapolation flag is true outside the paper's
15–27 °C temperature range, false within it, and null when density is unavailable.
`/api/history` recalculates density and its flag from the stored sensor readings.

Density is exposed in `/api/status` and derived for returned `/api/history`
sensor observations. Historical environmental relationship endpoints are not
part of the current Pi API. Seismic work runs offline; see
[offline earthquake analysis](../Analysis/EARTHQUAKES.md) and
[offline response analysis](../Analysis/OFFLINE_RESPONSE.md).
