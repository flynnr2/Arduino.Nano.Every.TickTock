# GPS/PPS UTC timekeeping with chrony

## Selected design and implementation status

Use **GPS NMEA plus a directly wired PPS input as the Pi's preferred UTC
reference**, with internet NTP retained for fallback and independent comparison.
A local PPS avoids Wi-Fi/network delivery variation and can maintain UTC without
internet access when the GPS supplies valid time. See the
[GPSD timing guide](https://gpsd.gitlab.io/gpsd/gpsd-time-service-howto.html).

This document specifies the agreed deployment. The application installer does
not install or configure gpsd/chrony. A separate, repeatable OS commissioning
helper, [`deploy/provision-timekeeping.py`](deploy/provision-timekeeping.py),
provides a read-only preflight by default and an explicit fresh-host apply mode. The application provides read-only
chrony health and gpsd receiver diagnostics; independent GPS validity and
event-to-UTC mapping remain separate work. The instructions below are
commissioning work for the physical Pi, not evidence of an already tested
deployment.

## Connections and responsibilities

- In the existing Pi-owned receiver arrangement, GPS TX/RX connect only to the
  Pi UART, GPIO15/RX and GPIO14/TX respectively. gpsd owns this UART; the
  application consumes GPS information from gpsd rather than opening a competing
  serial reader. The [A8 Nano-owned variant](#a8-nano-owned-receiver-variant)
  instead leaves Pi TX disconnected and uses gpsd as a receive-only monitor.
- The original 3.3 V GPS PPS branches directly to Pi **GPIO17 / physical pin 11**.
  The separate Nano branch must match the actual board: the discrete breadboard
  uses AHCT125 gate 1 with its 5 V output only to Nano A3/D17; carrier routing and
  shunts follow that carrier's guide. The Pi branch remains raw 3.3 V and
  unswitched. Grounds are common. Follow the exact
  [wiring schedule](WIRING.md#shared-pps-for-pi-utc-and-nano-capture).
- Linux timestamps the Pi's PPS rising edge. NMEA supplies the UTC date and
  second; chrony associates these and disciplines the Pi system clock.
- Nano Every continues hardware capture of PPS and optical edges. It performs
  no Pi clock-setting work. The A8 receiver-control firmware parses receiver
  status, including RMC for the PMTK profile, for its own discipline eligibility;
  gpsd still supplies Pi receiver diagnostics and UTC seconds. Nano USB message
  arrival is not a precision reference for the Pi clock.

The kernel supports PPS timestamping independently of application scheduling;
USB delivery introduces additional latency and jitter. See
[Linux PPS documentation](https://docs.kernel.org/driver-api/pps.html).

## Operating policy

Use GPS/PPS when valid and selectable; retain several network NTP sources for
fallback and comparison. Preference must not force an invalid GPS source to be
trusted. If GPS timing is unavailable but network time is usable, chrony can
select network time. If neither is usable, the Pi continues with its estimated
clock rate in holdover; UTC accuracy then degrades with time. Report that state
as having no current external reference, rather than claiming GPS lock merely
because a daemon is running or a pulse is present.

Recording must continue regardless of UTC availability. Once external time
returns, chrony reacquires it without resetting the Nano. A Pi reboot still
loses measurements during downtime; do not buffer, invent or backfill them.
The Nano's capture readiness and the Pi's UTC quality are separate states.

## Read-only preflight on any host

From a Git checkout on the Pi, this command inspects configuration, packages,
units, the UART, PPS source and device owners. It does not install packages,
write files, open the UART for reading, control services, change the clock or
reboot:

```sh
python3 Raspberry.Pi/deploy/provision-timekeeping.py --check
```

The default with no arguments is the same check. It is safe to run during
recording. Active or automatically enabled Pendulum units are reported as
**apply blockers**, together with custom configuration and missing prerequisites;
the check leaves them alone. Exit 1 means commissioning is blocked or inspection
is incomplete, not that the recording application has failed. If process/device
ownership or the root-only commissioning baseline cannot be read, the output
requests a separate read-only check with `sudo`; root is not required just to
start the preflight.

No universal NMEA calibration is supplied. To render the complete candidate
chrony diff, set `NMEA_OFFSET` to the **operator-measured signed latency
compensation in seconds for this receiver, baud rate and OS profile**, then run:

```sh
python3 Raspberry.Pi/deploy/provision-timekeeping.py --check --nmea-offset-seconds "$NMEA_OFFSET"
```

An existing installation with manually configured GPS reference clocks can be
reported as outside the supported stock layout. That is expected: this helper
is a fresh-host commissioning tool, not an in-place migration of a recording Pi.

## Fresh-host OS commissioning

Do this only before commissioning capture on a new or deliberately rebuilt Pi.
There is no live commissioning or physical qualification implied by a successful
preflight or by repository tests.

1. Apply the [boot settings](WIRING.md#raspberry-pi-os-configuration) separately,
   including `dtoverlay=pps-gpio,gpiopin=17`, and reboot as part of initial OS
   setup. The helper never edits boot configuration or reboots. Its preflight
   requires `/dev/serial0` to resolve to the on-board `ttyAMA0` or `ttyS0`, no
   serial kernel console, and `/dev/pps0` to identify device-tree `pps-gpio`
   GPIO17. Presence and source checks do not establish pulse freshness.
2. Install prerequisites explicitly, before running the helper:

   ```sh
   sudo apt update
   sudo apt install gpsd gpsd-clients chrony pps-tools
   ```

   Package installation can change the active time daemon; this is an OS
   commissioning action, never a step to run during recording. Resolve any
   reported competing clock service separately, keeping usable network time
   until chrony is ready. The helper neither installs packages nor disables
   another clock service. It rejects active or automatically enabled
   timesyncd, ntp/ntpsec, OpenNTPD and PTP clock services.
3. Measure NMEA latency against an independently usable time source and verify
   the GPS date and whole-second association. Record the measured signed offset,
   receiver/firmware, baud, OS and package versions with commissioning evidence
   under `workbench/`. Set `NMEA_OFFSET` to that measured value. Values at or
   outside ±0.5 seconds require manual second-association investigation; the
   helper refuses them rather than guessing a different second.
4. Review the read-only plan above. Apply only on a non-recording fresh host:

   ```sh
   sudo python3 Raspberry.Pi/deploy/provision-timekeeping.py --apply --fresh-host-commissioning --nmea-offset-seconds "$NMEA_OFFSET"
   ```

   The helper refuses running Pendulum processes/units and automatically enabled
   Pendulum units, including timers. It never stops or starts application
   services. Disablement and capture commissioning are separate deliberate
   operator actions; there is no override switch for recording hosts.
5. Complete the [hardware acceptance checks](HARDWARE_TESTS.md): live PPS
   sequence, valid GPS UTC, correct date/second association against independent
   network time, source selection, GPS loss, network loss, recovery and reboot.
   Record the final configuration and hardware evidence. Service activation
   alone does not qualify physical timing.

The supported input is the native Debian/Raspberry Pi OS layout: unmodified
package chrony main configuration and daemon defaults, native systemd units
without overrides, no extra chrony `conf.d` snippets, and stock/simple gpsd
assignments. Unrelated network sources, configuration comments and the optional
stock `GPSD_SOCKET` value are preserved. A modified main chrony file, custom
include tree, unsupported GPS devices/options, non-native service ownership,
UART/PPS owners outside their native units or an unbounded `makestep` policy
block application. The helper deliberately does not support arbitrary legacy
configurations.

The concrete managed changes are:

- gpsd defaults: `START_DAEMON="true"`, `DEVICES="/dev/serial0"`,
  `GPSD_OPTIONS="-n -b -s 9600"`, `USBAUTO="false"`. Only the GPS UART is listed;
  USB auto-discovery must not attach the Nano. `-b` keeps gpsd receive-only, so
  it cannot become a competing receiver-configuration writer. gpsd runs
  continuously even without an application client and stays on its native
  local socket/listener. For a Nano-owned Adafruit profile 5 at 38400, add
  `--gps-baud 38400` to the helper's preflight and fresh-host commissioning
  commands. The default on a fresh host is 9600. A managed rerun preserves its
  configured rate unless a baud is specified.
- One marked block appended to `/etc/chrony/chrony.conf`:

  ```conf
  refclock SHM 0 refid NMEA precision 1e-1 offset <operator-measured-seconds> noselect
  refclock PPS /dev/pps0 refid GPS lock NMEA prefer
  ```

  This is a description of generated lines, not a pasteable calibration. Sole
  receiver NMEA uses SHM unit 0; chrony opens the kernel PPS device directly.
  `noselect` keeps delayed NMEA out of direct clock selection while `lock NMEA`
  pairs PPS with GPS seconds. NMEA uses a conservative 0.1-second precision
  rather than inheriting a misleadingly fine default. Native daemons must start as root for initial
  device/SHM access before their distribution privilege drop. Debian chrony
  may declare `User=_chrony` while its packaged `ExecStart=!/usr/sbin/chronyd`
  deliberately starts the daemon as root; the helper checks that exact native
  credential exception rather than rejecting the declared service user.
  An unprivileged startup without the exception remains blocked. No world-writable
  SHM or device permission change is introduced. SHM avoids a dependency on
  newer gpsd NMEA SOCK support or a custom socket-start ordering unit.
- Enable native `gpsd.socket`, `gpsd.service` and `chrony.service`; restart
  gpsd socket/service, then chrony when files or startup state need changing.
  These OS services remain independent of all Pendulum services. Distro network
  pools and finite startup `makestep` correction are retained. **Starting chrony
  can therefore make its normal initial clock correction before capture is
  commissioned.** The helper issues no forced step command and rejects recurring
  unlimited automatic steps and chrony `local` reference mode.

Before changing files, the helper backs up the managed originals under
`/var/backups/pendulum-timekeeping/` and preserves the first stock baseline under
`/var/lib/pendulum-timekeeping/`, both root-only. It preserves file ownership and
mode, parses the resulting configuration with `chronyd -p`, and restores changed
files plus the prior enablement/active state of only these three OS units after
a handled failure. Restoration errors and the backup path are reported explicitly.
A power loss or process kill cannot be automatically rolled back; retain the
reported backup for operator recovery. Successful unchanged reruns perform no
writes or restarts. Package changes or operator edits outside the marked block
require fresh review and can cause a later apply refusal.

The syntax and native layout were checked against the
[Debian gpsd defaults](https://sources.debian.org/src/gpsd/3.25-5%2Bdeb13u2/packaging/deb/etc_default_gpsd/),
[Debian gpsd unit](https://sources.debian.org/src/gpsd/3.25-5%2Bdeb13u2/systemd/gpsd.service.in/),
[Debian chrony unit](https://sources.debian.org/src/chrony/4.6.1-3%2Bdeb13u2/debian/chrony.service/),
[systemd executable prefixes](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html#Command%20lines),
[gpsd manual](https://gpsd.io/gpsd.html), and
[chrony configuration reference](https://chrony-project.org/doc/latest/chrony.conf.html).
The installed target versions and physical behavior still need acceptance.

## A8 Nano owned receiver variant

This Nano-owned receiver interface was introduced for the A.8 carrier and
receiver-control firmware; use the matching interface and power schedule for
the published A.9 carrier. Follow the actual board revision's wiring and level
conditioning. The preserved breadboard arrangement is a separate wiring profile. The Nano alone sends receiver configuration through `Serial1`.
Receiver TX also feeds Pi RX at the Pi-safe signal level; leave Pi TX
unconnected to receiver RX. gpsd remains the sole OS process opening the Pi GPS
UART, but runs as a passive monitor rather than a second configuration owner.
Nano data/commands remain on USB. The Pi's GPS PPS branch is unswitched and
continues to carry GNSS PPS when the Nano selects an external reference.

Configure the effective gpsd service options with continuous polling and
receive-only mode, `-n -b`, restricted to the intended GPS UART. Confirm those
options on the running service; the distribution service/defaults layout may
differ. Set the GPS UART to the receiver's actual selected baud. The normal
rates are 9600 for M8T/M10S and 38400 for F10T/F9T and Adafruit profile 5.
A u-blox receiver
found at a fallback rate must instead use that actual rate, reported in Nano
`reference status`. The 115200-baud Nano USB port is a separate transport.

The Nano configures 1 Hz RMC in every GNSS build. Builds with GNSS diagnostics
also request GSA at 1 Hz and GSV every five seconds. GGA is disabled in both
modes. The Pi uses RMC for timekeeping in either mode. Its dashboard reads the
firmware's `gnss_diag` setting to decide whether to wait for the satellite view.
The shared receiver stream may contain UBX/PMTK configuration replies. Verify
gpsd produces fresh TPV in either mode and full SKY in diagnostics mode.
See the [firmware stream contract](../Docs/Firmware_Updates.md#shared-receiver-stream-for-the-pi).

After configuring this variant, repeat the GPS/PPS/chrony acceptance checks,
including correct UTC date and PPS second association against an independent
reference such as separately sourced network time. After changing the sentence
schedule, measure RMC sample latency and recheck the configured chrony NMEA
offset. Select `--gps-baud 38400`
when commissioning a fresh host with profile 5. On an existing system, coordinate
the gpsd rate with the Nano firmware change and verify the stream before
recording. Comparing PPS with an oscillator disciplined by that same PPS
establishes system diagnostics, not
independent absolute PPS accuracy. The existing working installation and
recorded baseline remain separate until this variant passes board acceptance.

## Verification and monitoring

On the Pi, useful diagnostics are:

```sh
sudo ppstest /dev/pps0
cgps -s
chronyc sources -v
chronyc sourcestats -v
chronyc tracking
```

Stop the continuous tools with Ctrl+C. Check that PPS assert sequence advances
once per second, GPS reports valid UTC, and chrony actually selects the intended
source with sensible offset/uncertainty. PPS presence alone does not establish
valid UTC. Compare against independent network time to detect an incorrect date
or whole-second association before relying on GPS offline.

The dashboard's Pi UTC health panel reads `chronyc -n -c tracking` and `sources`
in a background worker every ten seconds, with a one-second timeout per command.
It requires agreement between the selected source and tracking report, rather
than inferring synchronisation from a running daemon. It reports selected
GPS/PPS or NTP source, reference age, last offset and chrony's error estimate at
collection time. This estimate is conditional on the upstream clock being
correct; it is not an independent accuracy guarantee.

Another background worker polls gpsd on `127.0.0.1:2947` for fix mode,
optional fix status, satellites used and in view, HDOP and receiver report ages.
It waits up to seven seconds for a complete streamed SKY report because a
one-shot POLL can contain only the latest partial satellite update, then pauses
briefly before sampling again. It requires one active receiver. TPV report age
above 30 seconds clears fix claims. A timestamped SKY report must be at most
30 seconds old to expose satellite/HDOP values. When gpsd omits the optional
SKY timestamp, counts from a newly received SKY report can appear alongside
a fresh timestamped TPV report; their individual age remains unknown. An empty
satellite array without nSat is not interpreted as zero satellites in view.
Missing age is not an independent freshness check. gpsd failures do not mask
chrony status.
The web page reads these cached results without opening the GPS UART. Both
collectors become unavailable when their cached checks exceed 30 seconds.
They run within acquisition in serial, replay and demo modes; these diagnostics
describe the host OS, not simulated GPS hardware. They do not
install services, change the clock or independently certify GPS UTC. A configured
GPS/PPS reference name and a receiver fix are not independent accuracy checks.
Direct GPS validity and Pi PPS freshness remain commissioning checks using the
OS diagnostics above.
Nano PPS state remains a separate display. Retain hardware commissioning evidence.

## Meaning of recorded time

Chrony corrects the Pi wall clock, not Nano capture counters. Even with accurate
Pi UTC, USB receipt time is later than the event. Exact UTC labelling of a Nano
event needs a verified association between Nano PPS captures and UTC seconds.
The measurement CSVs preserve the Nano ticks and include host wall-clock and
monotonic receipt coordinates. PCPS includes a PPS UTC association when the
Nano reports an eligible label from the Adafruit PMTK profile.
See [DATA_FORMAT.md](DATA_FORMAT.md#utc-and-capture-time) for host timestamps,
monotonic timing, segment age rotation and unsynchronised startup limitations.


## Adafruit PPS UTC in PCPS

Every Nano build with GNSS UART support includes association for the Adafruit
Ultimate GPS Breakout at 38,400 baud with 1 Hz RMC. Builds with GNSS diagnostics
also request 1 Hz GSA and GSV every five seconds. GGA is disabled in both modes.
Its 40–850 ms RMC-start window is provisional and was measured on the Nano bench
with the earlier GGA/GSA/GSV workload. Recheck it with the configured stream.
Independent absolute UTC validation remains open. Establish the bounds for the
exact receiver/configuration and override them with the build option below.
PCPS UTC cells stay blank when receiver communication, configuration or
pairing evidence is missing. The external PPS source and the u-blox receiver
profiles provide raw PPS timestamps without UTC labels.

1. Feed the same receiver PPS to the Nano and the Pi PPS GPIO. For the test,
   synchronize the Pi to qualified independent network time. Check chrony's
   tracking uncertainty, and verify the Pi is using independent sources
   while collecting the reference pulse times. The receiver under test cannot
   supply the UTC label for this comparison.
2. Observe PPS and GNSS TX together with a UART decoder or logic analyser.
   Compare the RMC date and second against the independently UTC-stamped
   pulse. Measure the lag from the PPS rising edge to the first byte of RMC,
   including bursts containing GSV. Check cold start, loss of fix and
   reacquisition. Choose bounds that include normal serial service variation
   and stop short of the next pulse.
3. Build in isolation with
   `python3 tools/build_nano.py --profile production --pps-utc-window-ms MIN MAX --build-path build/pps-utc`,
   substituting the two measured bounds. The limits accepted by the prototype
   are 30 through 900 ms. The lower guard gives margin for the Nano's 20 ms
   UART servicing limit. A build for capacity measurement can use a synthetic
   window. A recorded hardware run needs the measured one.
4. On the bench, compare labelled PCPS rows against the independently
   UTC-stamped physical pulses. Use the same physical edge for each
   comparison. With the reference uncertainty comfortably below 100 ms,
   require agreement within 100 ms to detect a whole-second offset. Test
   reacquisition and inspect PCPS through UART delays, missing labels and a
   Nano reset. Blank UTC cells are the expected result when pairing evidence
   is incomplete.

The Nano requires recently serviced UART input, a checksum-valid active
whole-second RMC sentence, phase inside the configured window, and three
consecutive pairs before publishing a label. PPS cadence and the date/second
progression are both checked. Those checks cannot detect a consistent
one-second labelling error. The prototype uses the independent UTC comparison
as a bench acceptance test. Its runtime checks use the configured lag window
and receiver data. PCPS reports the source as `nmea_rmc`.
