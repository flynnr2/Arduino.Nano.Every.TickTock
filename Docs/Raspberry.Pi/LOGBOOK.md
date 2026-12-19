# Operator logbook

The dashboard logbook records observations, interventions and service work beside
the recorded history. It does not change capture data, correct the clock, or
exclude measurements from analysis.

## Recording an event

Expand **Operator’s logbook** in History. Its **Record an event** form is already
visible: there is no separate reveal button. Choose an event, review its time and
details, then use **Save entry** or **Cancel**. Every manual event follows that
same flow, including case opening/closing and routine checks.

Save records the event and resets the form in place to **Observation / note** and
**Now**. Cancel clears only the unsaved draft and leaves the form visible. Saved
settings and existing entries remain intact. Validation errors preserve the draft.
**Now** means the occurrence time at saving; use the alternative time control for
an earlier observation. Times display in Europe/London with GMT or BST, while
stored timestamps identify an unambiguous instant.

Rating entries record method, change and intended effect without declaring the
adjustment successful. COA means **Clean, Oil & Adjust**. Its tasks start as
**Not recorded**, with **Done**, **Deferred** and **Not applicable** choices.
Deferred work retains its reason and next action. Work completion and satisfactory
performance are separate assessments.

Open services and deferred work remain visible above the timeline, including when
their original entry is outside the chart selection. Correct the service record
to add its completion time or update a deferred task. The collapsed heading shows
the latest entry and outstanding-work counts. Comparison windows are explicit;
the logbook warns when they overlap another recorded intervention. These are
views of recorded measurements, not newly calculated 24-hour rate averages.

Case opening/closing and stoppage/restart events can form intervals. A clock found
stopped has a discovery time; that is not automatically its stopping time.
Recording gaps do not establish a stopped pendulum.

## Attribution settings

**Logbook settings** is a separate collapsible section. It supplies a suggested
station label, the connection IP observed by the service, browser/platform details,
and an optional operator name or initials. These are context, not verified identity
or a login. A reported IP/browser override is retained separately from the
service-observed connection details.

**Save settings** applies changes to future entries. Saved labels and overrides
are remembered in that browser and are not silently replaced when detected
connection details change. Different browsers or profiles on the same machine can
have different station settings. Each saved event retains its attribution snapshot.

Device location is optional. **Use device location** requests a single fix after
the operator chooses it; there is no continuous location watch. It needs browser
permission and a secure context. Ordinary remote LAN HTTP may not offer that
capability; the rest of the logbook and manual coordinates remain usable. A browser
fix may use GPS or other positioning sources, so it is labelled device location.

Location edits are settings drafts until saved. Manual coordinates do not inherit
the detected fix’s accuracy or capture time. Saving a cleared location omits it
from future entries while historical entries retain their previous snapshots.
The submitting device’s location is separate from the clock’s site and is not used
to choose seismic arrival times automatically.

## History and event provenance

Saved entries have an occurrence time and a separate recorded time. Corrections
retain previous revisions rather than replacing the audit history silently.
Use **Correct entry** and supply a reason; automatic entries offer **Review /
annotate**, preserving the source's detection facts. Optional titles, evidence
references, linked entries and assessments keep the observation separate from
later interpretation. Bounded occurrence times retain earliest/latest limits.
Unsaved and cancelled drafts have no chart markers. Markers and interval overlays
link the timeline to the selected history range; selecting a marker opens its
entry, and **Show on chart** navigates to the relevant period.

Automatic source entries carry their producing device/service rather than the
browser viewing them. An earthquake origin time, predicted local arrival and
observed local motion are different pieces of evidence. A detection or catalogue
association does not establish an effect on the clock.

The analysis service checks fresh acquisition status approximately every five
seconds. After establishing a baseline it records an application restart when
the boot identity changes or acquisition uptime falls. Missing captures,
stopped acquisition and unavailable recording can open a recording-gap interval.
Fresh accepted capture and recording health close the detected interval. When
recent capture candidates are queued while acquisition processes older input,
the logbook records an informational processing delay. Current receiver
evidence can establish that observation during a stale acquisition heartbeat.
Gap and restart decisions use fresh acquisition status. A confirmed gap stays
open until capture recovery is observed. These annotations describe detection
times and acquisition state. Capture continues independently of logbook health.

Internal integrations can record idempotent source events; this release does not
install a new Raspberry Shake or vibration sensor polling service.

The logbook API returns the optional
[station reference](OBSERVATORY.md#station-reference) as contextual evidence.
The declaration remains separate from logbook events, capture validity,
and continuity checks.

## Storage and recovery

Events and their revisions live in **`data_dir/logbook.sqlite3`**, separate from
the capture and sampled-history databases. Browser settings alone are not the
logbook. The data directory must be writable by the web-service account.

The existing [off-device backup](BACKUP.md) snapshots every SQLite database under
the data directory using SQLite’s online backup API and checks its integrity.
That includes the logbook once created. Do not copy a live database without its
transaction state or treat its WAL/SHM files as an independent backup. Browser-local
preferences can be re-entered; saved event attribution remains in the database.

## Deployment

Commit and merge the reviewed revision, then pull it on the Pi through Git.
The wheel already includes all `pendulum_pi` modules and `static/*`, so the new
logbook module and dashboard asset need no separate file transfer or dependency.

Use the [targeted logbook activation](INSTALL.md#update-logbook-web-and-analysis-without-interrupting-capture)
for the approved additive logbook change. It updates only web and analysis using
immutable release commands. Acquisition, sensors, OLED, storage and I²C recovery
keep their existing environments and process identities. No reboot is needed.

On the Pi, from a clean checkout of the merged revision:

```sh
git pull --ff-only
bash Raspberry.Pi/deploy/install.sh --check
sudo bash Raspberry.Pi/deploy/install.sh --revision REVIEWED_COMMIT --prepare-only
```

Preparation builds a fresh release without stopping acquisition. It requires root,
available wheel downloads and free disk space. Keep the printed release ID.
The targeted preflight checks the existing verified [off-device backup](BACKUP.md)
receipt and checkpoints an existing logbook with SQLite's online backup API. It
does not require a new full-system backup solely because that receipt is more than
an hour old. Run its check before activation:

```sh
sudo python3 Raspberry.Pi/deploy/activate-logbook.py --revision REVIEWED_COMMIT --activate RELEASE_ID --check
sudo python3 Raspberry.Pi/deploy/activate-logbook.py --revision REVIEWED_COMMIT --activate RELEASE_ID
```

Follow [installed-revision verification](INSTALL.md#verify-what-is-installed).
Check the separate web and analysis activation receipts; the global producer
revision deliberately remains the baseline used by the other services.
A source pull is not installation, and preparation is not activation.

The targeted path rejects unrelated producer, dependency, configuration or unit
changes. A release that changes an existing recording format or other producer
logic needs separate review and the full-release recovery procedure.

After activation, verify that the form stays visible after Save/Cancel, a saved
entry survives a web-service restart, source attribution distinguishes observed
values from overrides, timeline/chart links work, and the next verified backup
contains an integrity-checked logbook database. Test with clearly labelled operator
observations; do not seed the live log with synthetic service or disturbance events.

The [HTTP reference](HTTP_API.md#operator-logbook) describes the transport contract.
