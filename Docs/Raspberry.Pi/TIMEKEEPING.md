# GPS/PPS UTC timekeeping with chrony

GNSS time on the Pi is optional for Nano USB capture. If using it on a new
station, [commission timekeeping](#fresh-host-os-commissioning) **before
activating the receiver application**.

## Selected design and implementation status

Use GNSS NMEA for the UTC second and a directly wired PPS for its boundary.
Keep network NTP for fallback and independent comparison.

Configure gpsd and chrony separately from the Pi application. The
[provisioning helper](../../Raspberry.Pi/deploy/provision-timekeeping.py)
provides a read-only check and an explicit fresh-host apply mode. The dashboard
reports gpsd and chrony diagnostics. Verify the actual timing independently
with the checks below.

## Connections and responsibilities

- **Pi-owned breadboard.** The GPS UART connects to the Pi alone. Build the
  Nano with `--gnss-target pps-only` for PPS and optical capture.
- **A.11 Carrier with Nano-owned GNSS.** The Nano controls GNSS over `Serial1`.
  Connect the Pi as a [receive-only monitor](#nano-owned-gnss-receiver).
- In either arrangement, wire raw 3.3 V GNSS PPS to Pi GPIO17 (physical pin 11)
  and follow the capture hardware's guide for the separate Nano branch. The Pi
  branch stays on GNSS when the Nano selects a different reference.
  [Wiring and levels](WIRING.md)
- gpsd owns the Pi GPS UART. chrony uses NMEA and kernel PPS timestamps to
  discipline Pi UTC. Nano USB carries independent capture data and commands.
  [GPSD time service](https://gpsd.gitlab.io/gpsd/gpsd-time-service-howto.html) ·
  [Linux PPS](https://docs.kernel.org/driver-api/pps.html)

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

Complete this sequence on a new or deliberately rebuilt Pi from the project Git
checkout. The helper refuses active Pendulum processes and units and any
automatically enabled Pendulum units, including timers.

1. Apply the [UART and PPS boot settings](WIRING.md#uart-and-pps-for-pi-gnss-time).
   If the GNSS feed is still to be wired, power down and connect it using the
   [wiring for your hardware](#connections-and-responsibilities). Boot with
   GNSS and PPS connected. Reconnect, refresh `sudo` with `sudo -v`, and check
   that the serial console is disabled, `/dev/serial0` resolves to `ttyAMA0` or
   `ttyS0` and `/dev/pps0` uses the GPIO17 `pps-gpio` source.
2. Install the OS packages. This can change the active time daemon, so do it
   before capture. Keep network time available and resolve any competing
   clock daemons reported by the helper. This includes active or enabled
   timesyncd, ntp/ntpsec, OpenNTPD and PTP clock services.

   ```sh
   sudo apt update
   sudo apt install gpsd gpsd-clients chrony pps-tools
   ```

   On Raspberry Pi OS Lite, allow time for `gpsd-clients` and its graphical
   diagnostic dependencies to install.

3. [Measure the receiver's NMEA compensation](#measure-the-nmea-compensation)
   while the Pi is synchronized to independent network time. Set `NMEA_OFFSET`
   to the measured signed compensation in seconds.
4. Check the plan. The supported UART rates are 9600 (default) and 38400.
   Add `--gps-baud 38400` to both commands for a receiver at that rate,
   such as Nano-owned Adafruit profile 5. If the preflight requests
   privileged reads, rerun the same check with `sudo`.

   ```sh
   python3 Raspberry.Pi/deploy/provision-timekeeping.py --check --nmea-offset-seconds "$NMEA_OFFSET"
   ```

   Review the plan and resolve any blockers before applying it.

   ```sh
   sudo python3 Raspberry.Pi/deploy/provision-timekeeping.py --apply --fresh-host-commissioning --nmea-offset-seconds "$NMEA_OFFSET"
   ```

5. Use the [OS verification commands](#verification-and-monitoring) to confirm
   live PPS, valid GNSS UTC, date and second association against independent
   network time, and chrony source selection. Return to the
   [recording checklist](SETUP_CHECKLIST.md#3-check-the-hardware-and-prepare-the-release).
   After activation, complete the [hardware acceptance checks](HARDWARE_TESTS.md), including
   GNSS/network loss, recovery and reboot. Record the results with the final
   configuration.

### Measure the NMEA compensation

Wait for `chronyc sources -v` to show a selected network source (`^*`) and
`chronyc tracking` to show `Leap status` as `Normal`. Allow the clock to settle
after the first synchronization or a clock step. For the second-association
check, the chrony error estimate should be comfortably below 100 ms. Add the
absolute `System time` offset, `Root dispersion` and half the `Root delay`.

On a fresh host with `gpsd.service` inactive, start a temporary receive-only
reader on the Pi. Set `GPS_BAUD` to the receiver's configured UART rate, either
`9600` or `38400`.

```sh
GPS_BAUD=RECEIVER_BAUD
sudo gpsd -N -n -b -s "$GPS_BAUD" -S 2948 /dev/serial0
```

In another Pi terminal, use `cgps -s localhost:2948` to check for a valid fix
and current UTC. Exit `cgps` and collect samples with the Pi still on network
time. Use `sudo ppstest /dev/pps0` to confirm that consecutive asserts fall
near consecutive whole UTC seconds.

```sh
sudo ntpshmmon -o -t 45
```

Use the median `Offset` from fresh `NTP0` samples for `NMEA_OFFSET`. A late
NMEA report gives a positive offset. Verify the GNSS date and confirm the
samples agree with the observed PPS seconds. If the absolute offset reaches
0.5 seconds or the samples span a whole-second ambiguity, resolve the pairing
before applying. Keep the measured compensation, receiver, baud, OS and
package versions in private commissioning evidence. Stop the foreground
gpsd with Ctrl+C before running the provisioning check.
[GPSD SHM sample fields](https://gpsd.io/ntpshmmon.html)

<details>
<summary>Supported OS layout, configuration changes and rollback</summary>

The helper makes no changes to boot configuration or Pendulum application
units. Its check verifies the configured PPS device source against the GPIO17
device-tree node. On kernels that expose PPS as a virtual device, it uses the
PPS source name to identify the matching platform device bound to `pps-gpio`.
Physical checks verify pulse freshness and UTC accuracy.

The supported input is the native Debian/Raspberry Pi OS layout: unmodified
package chrony main configuration and daemon defaults, native systemd units
without overrides, no extra chrony `conf.d` snippets, and stock/simple gpsd
assignments. The helper checks the packaged configuration digest. On Debian
Trixie, `ucf` installs the main chrony configuration from the package template
in `/usr/share/chrony/chrony.conf`. Unrelated network sources, configuration
comments and the optional stock `GPSD_SOCKET` value are preserved. A modified
main chrony file, custom include tree, unsupported GPS devices/options, non-native service ownership,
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

</details>

<a id="a8-nano-owned-receiver-variant"></a>

## Nano-owned GNSS receiver

Use the [receive-only wiring](WIRING.md#nano-owned-gnss-receive-only-monitor).
gpsd must poll continuously without sending GNSS configuration (`-n -b`).
Restrict it to the GPS UART and set the actual rate from Nano `reference status`.
Typical rates are 9600 for M8T/M8Q/M10S and 38400 for F10T/F9T and Adafruit profile 5.
For a fresh Adafruit host, select `--gps-baud 38400` in the provisioning helper.

The Nano requests RMC at 1 Hz. With GNSS diagnostics enabled it adds GSA at
1 Hz and GSV every five seconds. GGA remains disabled. Verify fresh TPV in both
modes and complete SKY when diagnostics are enabled, including through receiver
configuration replies.
[Firmware receiver stream](../Development/Firmware_Updates.md#shared-receiver-stream-for-the-pi)

After changing receiver target, baud or sentence schedule, measure NMEA latency
again and check the configured chrony offset. Verify UTC date and PPS second
association against an independent clock. Use the
[receive-only checklist](HARDWARE_TESTS.md#receive-only-gnss-monitor-acceptance)
before accepting the installation.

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
once per second and GPS reports valid UTC. Allow several source polls after
starting chrony. When PPS is selected, `chronyc sources -v` marks `GPS` as `#*`
and `chronyc tracking` names `GPS`. Check that the `NMEA` row receives samples
as well. Its reach register can be nonzero while it shows `#?` because it
supplies UTC second labels under `noselect`. Check the offset and uncertainty,
and compare against independent network time to detect an incorrect date or
whole-second association before relying on GPS offline.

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

For Pi recordings used to diagnose Nano timing, use Nano Normal
(`set verbosity 1`) or Full (`set verbosity 2`) so the recorder receives
periodic `PPS_DIAG` and, for managed GNSS, `ref` snapshots. Full also captures
the extra diagnostics enabled in the build and is restored on every Nano boot.
[Nano verbosity commands](../Nano.Every/Nano_Every_Setup.md#adjust-diagnostic-verbosity)

## Meaning of recorded time

Chrony corrects the Pi wall clock, not Nano capture counters. Even with accurate
Pi UTC, USB receipt time is later than the event. Exact UTC labelling of a Nano
event needs a verified association between Nano PPS captures and UTC seconds.
The measurement CSVs preserve the Nano ticks and include host wall-clock and
monotonic receipt coordinates. PCPS includes a PPS UTC association when the
Nano reports an eligible label from its active managed GNSS receiver.
See [DATA_FORMAT.md](DATA_FORMAT.md#utc-and-capture-time) for host timestamps,
monotonic timing, segment age rotation and unsynchronised startup limitations.


<a id="adafruit-pps-utc-in-pcps"></a>

## PPS UTC in PCPS

Every Nano build with GNSS UART support can associate 1 Hz RMC with PPS when
the managed GNSS reference is active. The provisional 40–850 ms RMC-start window
was measured on the Nano bench with an Adafruit Ultimate GPS Breakout at
38,400 baud and the earlier GGA/GSA/GSV workload. Recheck it with the configured
receiver and stream. Independent absolute UTC validation remains open. Establish
the bounds for the exact receiver and configuration, then override them with the
build option below. PCPS UTC cells stay blank when the Nano uses external PPS
or when receiver communication, configuration or pairing evidence is missing.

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
3. From the repository root, build the driver for the receiver tested above:

   ```sh
   python3 tools/build_nano.py --gnss-target RECEIVER_TARGET --profile production \
     --pps-utc-window-ms MIN MAX --build-path build/pps-utc
   ```

   Replace `RECEIVER_TARGET` with the matching GNSS target and `MIN MAX` with
   the measured bounds, where `30 <= MIN < MAX <= 900` ms. The 30 ms lower
   guard allows for the Nano's 20 ms UART servicing limit.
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
