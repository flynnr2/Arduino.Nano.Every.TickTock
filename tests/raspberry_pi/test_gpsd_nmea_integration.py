"""Optional real-gpsd integration: no receiver or Pi installation is needed.

Set GPSD_BIN to an executable gpsd, or put gpsd on PATH.  A pseudo-terminal
feeds checksummed NMEA while the real Pi collector requests and parses gpsd.
"""
from datetime import datetime, timezone
import os
import pty
import shutil
import socket
import subprocess
import threading
import time
import tty

import pytest

from pendulum_pi.gps_health import parse_gpsd_poll, poll_gpsd


def sentence(body):
    checksum = 0
    for byte in body.encode("ascii"):
        checksum ^= byte
    return f"${body}*{checksum:02X}\r\n".encode("ascii")


@pytest.mark.parametrize(("include_gga", "diagnostics"), [(True, True), (False, True), (False, False)],
                         ids=["with-gga", "without-gga", "rmc-only"])
def test_gpsd_mixed_nmea_supplies_pi_health(monkeypatch, tmp_path, include_gga, diagnostics):
    gpsd = os.environ.get("GPSD_BIN") or shutil.which("gpsd")
    if not gpsd:
        if os.environ.get("PENDULUM_REQUIRE_GPSD") == "true":
            pytest.fail("Selected gpsd integration requires the gpsd executable")
        pytest.skip("gpsd executable is not available")
    # Bind an ephemeral local port first; gpsd will use it after the socket is
    # closed. No system gpsd service or physical serial interface is touched.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    master, slave = pty.openpty()
    os.set_blocking(master, False)
    tty.setraw(slave)
    # Retain startup diagnostics, including host device-access policy failures.
    # A file also avoids a full stderr pipe blocking a verbose gpsd process.
    gpsd_log = tmp_path / 'gpsd.log'
    with gpsd_log.open('wb') as log:
        proc = subprocess.Popen([gpsd, "-N", "-n", "-b", "-D", "2", "-S", str(port), os.ttyname(slave)],
                                stdout=subprocess.DEVNULL, stderr=log)
    stop = threading.Event()

    def feed():
        cycle = 0
        while not stop.is_set():
            now = datetime.now(timezone.utc)
            utc, date = now.strftime("%H%M%S"), now.strftime("%d%m%y")
            rmc_type, faa_mode = ("GPRMC", "A") if include_gga else ("GNRMC", "D")
            rmc = f"{rmc_type},{utc}.00,A,5100.000,N,00000.000,E,0.0,0.0,{date},,,{faa_mode}"
            bodies = []
            if include_gga:
                bodies.extend([
                    rmc,
                    f"GPGGA,{utc}.00,5100.000,N,00000.000,E,1,06,1.4,10.0,M,0.0,M,,",
                ])
            if diagnostics:
                bodies.append("GPGSA,A,3,01,02,03,04,05,06,,,,,,,2.0,1.4,1.5")
            if diagnostics and cycle % 5 == 0:
                bodies.extend([
                    "GPGSV,2,1,08,01,45,010,40,02,50,050,42,03,30,090,38,04,20,130,36",
                    "GPGSV,2,2,08,05,60,170,44,06,35,210,39,07,25,250,34,08,15,290,30",
                ])
            if not include_gga:
                # Match the receiver's GSA, optional GSV, then RMC wire order.
                bodies.append(rmc)
            try:
                if cycle == 0:
                    # Both controller families share this read-only monitor:
                    # tolerate PMTK identification/ACK replies and a binary UBX
                    # CFG-RATE readback without losing the following NMEA fix.
                    os.write(master, sentence("PMTK705,AXN_2.10_3339,5223,PA6H,1.0"))
                    os.write(master, sentence("PMTK001,314,3"))
                    ubx = bytes([6, 8, 6, 0, 0xe8, 3, 1, 0, 0, 0])
                    a = b = 0
                    for value in ubx:
                        a = (a + value) & 255
                        b = (b + a) & 255
                    os.write(master, b"\xb5\x62" + ubx + bytes([a, b]))
                for body in bodies:
                    os.write(master, sentence(body))
            except BlockingIOError:
                pass
            except OSError:
                return
            cycle += 1
            stop.wait(1.0)

    thread = threading.Thread(target=feed, daemon=True)
    thread.start()
    real_connect = socket.create_connection
    monkeypatch.setattr(socket, "create_connection",
                        lambda _address, timeout: real_connect(("127.0.0.1", port), timeout=timeout))
    try:
        # Allow gpsd to recognize the NMEA stream and collect a complete sky.
        deadline = time.monotonic() + 12
        health = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"gpsd exited with {proc.returncode} before the test could connect:\n"
                            + gpsd_log.read_text(errors='replace'))
            try:
                health = parse_gpsd_poll(poll_gpsd(timeout=2.5, wait_for_sky=diagnostics), time.time())
                if not diagnostics and health['fix_mode'] in (2, 3) and health['report_age_seconds'] is not None:
                    break
                if (health['satellites_visible'] == 8 and health['satellites_used'] == 6
                        and health['fix_mode'] == 3
                        and (include_gga or health['fix_status'] == 2)):
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.25)
        assert health is not None, gpsd_log.read_text(errors='replace')
        assert health['status'] == 'available'
        assert health['fix_mode'] in ((3,) if diagnostics else (2, 3))
        assert health['report_age_seconds'] is not None and health['report_age_seconds'] < 10
        if diagnostics:
            assert health['satellites_visible'] == 8
            assert health['satellites_used'] == 6
            assert health['hdop'] == pytest.approx(1.4)
        else:
            assert all(health[key] is None for key in ('satellites_visible', 'satellites_used', 'hdop'))
        if diagnostics and not include_gga:
            assert health['fix_status'] == 2  # RMC FAA mode D supplies DGPS status.
        # The carrier monitor has no TX path. Read-only gpsd must not send
        # discovery/configuration commands back toward the simulated receiver.
        try:
            receiver_writes = os.read(master, 4096)
        except BlockingIOError:
            receiver_writes = b''
        assert receiver_writes == b''
    finally:
        stop.set()
        thread.join(timeout=2)
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        os.close(master)
        os.close(slave)
