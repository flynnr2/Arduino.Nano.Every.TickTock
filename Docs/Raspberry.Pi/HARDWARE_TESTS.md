# Raspberry Pi hardware acceptance checks

Commission the assembled system using the [wiring](WIRING.md) and
[installation](INSTALL.md) guides. This checklist complements automated tests.
Complete and record only the checks that apply to your wiring, including the
[receive-only monitor](#receive-only-gnss-monitor-acceptance) for Nano-owned GNSS.
Use [OS timekeeping diagnostics](TIMEKEEPING.md) to verify Pi UTC.

Back up recordings before fault testing. Prefer stopped-service rewiring or
software-injected faults to disconnecting live bare wires.

## Recording an operating baseline

Keep an acceptance record for your own installation: board and OS versions,
installed source/dependency records, firmware build settings, selected wiring,
service status and the checks completed below. Retain configuration and
recordings in a protected off-device backup; do not publish credentials or
machine-specific operating logs with the source.

A healthy process or status sample does not establish electrical or metrology
acceptance. Record reboot, disconnect, power and retention-pressure checks
separately, and identify the Nano's flashed binary and build settings.

## 1. Unpowered and initial electrical checks

- [ ] Check header orientation, common ground, USB OTG host adapter and data
      cable. Connect Nano capture to Pi USB. Verify all Pi-facing logic and I²C
      pull-ups are 3.3 V before connecting the Pi.
- [ ] For the **breadboard**, verify the
      [AHCT pin schedule](WIRING.md#preferred-quad-buffer-pin-schedule-pps-clock-and-photogate),
      including channel enables, bypass and the unused channel. Check the PPS,
      clock and photogate waveforms at the Nano and the LED current-limiting
      circuit. Build for `--gnss-target pps-only` when the GPS UART goes to the Pi.
- [ ] For a **carrier**, complete the actual
      [revision's assembly and acceptance checks](../../Hardware/NanoEveryCarrier/README.md).
      Verify its supply path, PPS selection, level conditioning and shunts.
      For Pi GNSS monitor wiring, keep Pi TX disconnected.
- [ ] Verify the actual Nano pin assignments and build. For a 16 MHz external
      clock, check the waveform at D2/PA0 before handoff and the supply margins
      under load. Check the original PPS level and edge at Pi GPIO17 (pin 11).
- [ ] Check breakout supply limits, shared I²C bus 1, power budget, connector
      strain relief and sensor placement away from Pi heat.

Also complete the [bus recovery and fixed-speed acceptance checks](I2C_RECOVERY.md#hardware-acceptance),
and verify the [OLED screens and changed-page transfers](OLED.md).

## 2. OS and peripheral discovery

With application services stopped:

```sh
cat /etc/os-release
readlink -f /dev/serial0
ls -l /dev/serial/by-id/
ls -l /dev/i2c-1
i2cdetect -l
sudo i2cdetect -y 1 0x44 0x44
sudo i2cdetect -y 1 0x76 0x77
sudo i2cdetect -y 1 0x3c 0x3d
```

- [ ] `/dev/serial0` resolves to the GPS UART; no login prompt or OS boot
      output is sent to GPS RX. GPS baud matches the module (default 9600).
- [ ] Nano firmware uses Serial for both data and commands at 115200; acquisition
      opens the observed Nano USB by-id path, never the GPS UART.
- [ ] Once gpsd is deployed, it alone owns the GPS UART and polls continuously;
      it does not probe the Nano USB port. Verify valid NMEA/fix data on the Pi
      while Nano capture continues. In the breadboard PPS-only build, gpsd
      receives NMEA independently of Nano capture. For Nano-owned GNSS, check
      the receive-only profile below.
- [ ] Bus 1 sees SHT4x, BMP280 and OLED at their configured addresses. Both
      `sensor_bus` and `oled_bus` are `1`. Neither application workers nor
      another diagnostic tool use the bus during these scans.
- [ ] The service account can open serial and I²C devices without running the
      application as root.
- [ ] Restart `pendulum-sensors` and check the BMP280 channel is warming up
      before its first fresh pressure reading. Confirm the discarded startup
      conversion does not appear in sensor history or plots. Repeat after bus
      recovery; compare the first published pressure with subsequent readings.
- [ ] Wi-Fi and SSH work with the GPIO UART/Bluetooth configuration applied.

### GPS/PPS and chrony acceptance

These checks require the separately commissioned OS services described in
[TIMEKEEPING.md](TIMEKEEPING.md). Use OS diagnostics for independent acceptance;
a healthy acquisition dashboard is not proof of valid Pi UTC.

- [ ] Identify `/dev/pps0` as the GPIO17 source. With `ppstest`, verify rising
      assert events advance once per second and reach the Pi at 3.3 V.
- [ ] Confirm gpsd has valid UTC and chrony pairs NMEA with the correct PPS
      second. Compare the date and offset with independent network time; rule
      out a one-second offset. Record the measured NMEA correction and config.
- [ ] In Time-reference health, compare the displayed fix type, optional fix
      status, satellites used/in view and report ages with gpsd's own diagnostics.
      Confirm `PI.CSV` periodic health rows record the same receiver readings.
      Disconnect the receiver and verify stale counts and fix claims disappear.
- [ ] With GPS valid, `chronyc sources -v` selects the GPS/PPS reference;
      `chronyc tracking` and `chronyc sourcestats -v` show credible offsets and
      uncertainty. Only chrony disciplines the system clock.
- [ ] Safely simulate GPS timing loss: confirm network NTP becomes the selected
      source once GPS is rejected. A PPS pulse alone must not imply valid UTC.
- [ ] Remove network access while GPS is valid: GPS/PPS keeps time and local
      recording continues. Restore access and verify network sources return.
- [ ] Make both external references unavailable: verify the Pi continues on
      its own clock, with no fresh external synchronisation. Record holdover
      duration and uncertainty; do not treat stale source details as GPS lock.
      Recording Nano counters continues even when UTC is unavailable.
- [ ] Restore timing and verify reacquisition without resetting the Nano or
      inventing events. Check Nano capture continuity and PPS/optical drop
      counters throughout. Physical GPS PPS removal can affect Nano PPS health;
      distinguish that expected effect from a software-induced capture fault.
- [ ] Verify startup UTC correction and normal gradual clock corrections do not
      replace Nano counters. Host receipt times remain receipt times. Check a
      Pi reboot creates a new session and an acknowledged, unfilled gap.
- [ ] Compare the implemented chrony panel's selected source, reference age,
      last offset and error estimate with OS diagnostics. Verify unavailable or
      stale checks are labelled, and `PI.CSV` health rows retain the observations.
      Receiver fix diagnostics are separate; independent GPS time validity and
      direct Pi PPS freshness are not implemented application checks. Verify
      those with the OS tools above rather than expecting dashboard proof.

<a id="a8-receive-only-gps-monitor-acceptance"></a>

### Receive-only GNSS monitor acceptance

Run these checks as well as the GPS/PPS/chrony checks above for a carrier with
Nano-owned GNSS and a Pi monitor. Record results for the actual board.

- [ ] Verify the board revision, level conditioning and receive-only Pi branch:
      receiver TX reaches Pi RX and Nano RX, only Nano TX drives receiver RX,
      Pi TX is disconnected, and no 5 V signal reaches Pi GPIO.
- [ ] Confirm Nano ownership of receiver configuration and gpsd's effective
      `-n -b` options on the intended GPS UART, with no Nano USB auto-discovery.
      Confirm the GPS UART baud matches `reference status`: 9600/38400 or the
      actual u-blox fallback rate. PMTK profile 5 uses 38400 after discovery.
- [ ] For every receiver model used, verify RMC at 1 Hz with GGA disabled.
      With GNSS diagnostics enabled, verify GSA at 1 Hz and GSV every five seconds,
      plus complete SKY, satellite counts and HDOP on the Pi. With diagnostics
      disabled, verify no GSA or GSV. Confirm fresh TPV in both modes.
      Repeat while Nano setup/restart produces UBX/PMTK replies; passive parsing
      must continue and Nano capture must remain continuous.
- [ ] Verify receiver startup/recovery and gpsd restart do not introduce a
      competing receiver configuration writer. Record the selected baud,
      receiver firmware, Nano build and effective gpsd service configuration.
- [ ] Change Nano PPS source using the actual board's procedure and confirm
      Pi GPIO17 continues receiving raw GNSS PPS throughout.
- [ ] Recheck chrony's UTC date and PPS second association against an
      independent reference. Recheck the NMEA offset after changing the sentence
      schedule because the RMC sample can have a different serial latency. Residuals against
      the oscillator disciplined by this PPS are capture/discipline diagnostics,
      not independent absolute accuracy evidence. Record the comparison path
      and any whole-second error.

See [timekeeping for Nano-owned GNSS](TIMEKEEPING.md#nano-owned-gnss-receiver)
and the [firmware stream contract](../Development/Firmware_Updates.md#shared-receiver-stream-for-the-pi).

## 3. Join the Nano stream and verify output

Start the [installed services](INSTALL.md#check-service-health) with the
configured peripherals and serial input. Keep the Nano running before starting the Pi receiver.

- [ ] The receiver requests `emit meta`, validates metadata, and becomes ready
      without a Nano reset or changes to timing settings.
- [ ] Raw serial evidence, Nano status records and Pi diagnostics are recorded.
      A startup/session record distinguishes this receiver run from earlier runs.
- [ ] PPS rows appear when PPS is present, and period rows appear when the
      pendulum is moving. The dashboard shows fresh capture/serial state.
- [ ] Latest temperature, humidity and pressure are physically plausible. A
      missing or stale reading is visibly marked and is not silently reused as
      a fresh measurement.
- [ ] OLED shows useful measurement and health information and refreshes while
      the browser is connected. Confirm its orientation and legibility.
- [ ] Downloaded `PCSW.CSV` and `PCPS.CSV` have the exact header order in
      [the measurement CSV reference](DATA_FORMAT.md#measurement-csvs).
- [ ] Match a sample of recorded capture ticks to the original Nano serial
      records and compare both receipt coordinates with the matching RAW rows.
      Check that PCPS carries the PPS drop counter and PCSW carries the optical
      and dropped period record counters.
- [ ] Environmental columns retain units °C, percent RH and hPa. `STS.CSV`
      retains `ts_ms,raw`; `PI.CSV` provides Pi diagnostics in place of `UNO.CSV`.
- [ ] Run the existing analysis against a sufficiently long completed segment
      containing both PPS and period rows. Confirm loading, time reconstruction
      and results without manual CSV column changes.

## 4. Logging during monitoring and downloads

Use a recording long enough that downloading it takes several seconds.

- [ ] Browse live status and repeatedly download completed logs while recording.
      Start several browser connections, including one slow download.
- [ ] Download an active log: verify its documented snapshot behaviour and that
      complete rows form a valid CSV. Confirm the on-disk log keeps growing.
- [ ] Compare capture counts and sequence continuity against a quiet baseline.
      Downloads must not introduce unexplained acquisition gaps or hide drop
      counters; record the duration, sizes and observed counts.
- [ ] Make a supported configuration change and verify it is applied or reported
      as requiring restart. Invalid values produce an error without damaging
      the saved configuration or interrupting acquisition.
- [ ] Verify download paths cannot escape the configured log directory and that
      the interface exposes only the intended logs and configuration.

## 5. Failure and recovery

Use reversible tests with the service stopped when electrical changes are needed.
Some cases are safer using replay or a disposable test data directory than on
the only live recording.

- [ ] **Serial disconnected:** mark capture stale/disconnected; retain previous
      logs. On reconnect, request metadata and resume only with a valid contract.
- [ ] **Pi software restart:** verify USB power, Nano uptime and GPS/clock
      continuity; mark a new receiver session and resume after metadata.
      Accept missing measurements during downtime. Do not deliberately reset the
      Nano, fabricate rows, or join counters across the gap without evidence.
- [ ] **USB unplug/shared supply interruption:** expect the USB-powered Nano
      to lose power; verify a fresh capture epoch is handled on reconnect.
- [ ] **Nano restart:** detect its new epoch/metadata, separate incompatible
      capture continuity, and resume with a clear diagnostic trail.
- [ ] **One sensor unavailable:** make just that sensor unavailable using a
      configuration/test harness or power-off rewire; show missing/stale values
      while preserving serial acquisition and the other available readings.
- [ ] **OLED unavailable:** with the shared bus electrically healthy, serial
      logging and sensor acquisition continue; expose OLED failure and recovery.
- [ ] **Shared I²C bus fault:** serial logging continues, but both sensors and
      OLED may fail. Show stale/missing environmental values and peripheral
      errors; verify recovery after the bus fault is removed. Separate workers
      do not provide electrical bus or power-rail isolation.
- [ ] **Wi-Fi lost:** recording continues locally. Reconnecting the browser shows
      current status and the logs recorded during the outage.
- [ ] **Malformed input or metadata mismatch:** preserve raw evidence, mark the
      fault and refuse invalid capture rows; a later valid metadata replay can
      restore readiness.
- [ ] **Low/full storage:** use a disposable directory/filesystem or injected
      write failure. Show an explicit storage fault, preserve existing logs,
      and do not claim continued durable recording. Never fill the Pi root
      filesystem merely to test this behaviour.
- [ ] **Application crash/restart:** supervision restores the application and
      opens a clearly identified session. The prior log remains readable to
      its last complete row; report any recovery limitations.

## 6. Sustained operation and shutdown

- [ ] Run at least 24 hours, preferably 72, with real PPS and period captures and periodic
      downloads. Record serial errors, Nano drop counters, receiver drops,
      memory use, free disk space, restarts and peripheral failures. Investigate
      unexplained growth or gaps rather than declaring success from uptime.
- [ ] Check storage growth against the configured free-space reserve and record
      the chosen flush policy. Measurements after the last durable flush can
      be lost on abrupt power failure; a normal reboot gap is accepted.
- [ ] Confirm log/session separation and metadata are sufficient for later
      analysis without relying on the web interface being available.
- [ ] Stop services cleanly, verify final logs, then run `sudo poweroff`. Restart
      and confirm automatic acquisition, peripheral updates and web service.

Hardware acceptance is complete only after the relevant boxes above have
recorded evidence. Automated tests establish software behaviour with simulated
inputs; they do not establish electrical correctness or unattended Pi reliability.
