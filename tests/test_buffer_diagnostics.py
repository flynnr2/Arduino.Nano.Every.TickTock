"""Exercise the production BUF encoder and strict host decoder together."""

from pathlib import Path
import struct
import subprocess

import pytest

from tools.nano_buffer_diagnostics import decode_buffer_diagnostics


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "Nano.Every" / "src"
FIXTURES = ROOT / "tests" / "firmware"
UART1_HEX = "23016745ab89efcd0102"
UART3_HEX = "feffffff000001003f3e"
BUFFER_HEX = "1f06070f03023f80014101407f"
PAYLOAD = f"BUF,1,10000,{UART1_HEX},{UART3_HEX},{BUFFER_HEX}"


@pytest.mark.parametrize("enabled", [True, False], ids=["production-default", "disabled"])
def test_firmware_buffer_reporter(tmp_path, enabled):
    executable = tmp_path / "buffer_diagnostics"
    flags = [] if enabled else ["-DENABLE_BUFFER_DIAGNOSTICS=0"]
    subprocess.run([
        "c++", "-std=c++11", "-DGNSS_TARGET=-1", "-O2", "-Wall", "-Wextra", "-Werror=format", "-DF_CPU=16000000UL",
        *flags, "-I", str(FIXTURES / "config_stubs"), "-I", str(SOURCE),
        str(SOURCE / "BufferDiagnostics.cpp"), str(SOURCE / "GnssController.cpp"),
        str(SOURCE / "AdafruitGps.cpp"), str(SOURCE / "RmcReceiver.cpp"), str(FIXTURES / "buffer_diagnostics_test.cpp"),
        "-o", str(executable),
    ], check=True)
    reports = subprocess.check_output([str(executable)]).splitlines()
    if not enabled:
        assert reports == []
        return
    assert reports[0] == ("STS,PROGRESS_UPDATE," + PAYLOAD).encode()
    saturated_uart = "ffffffffffffffff3f3f"
    assert reports[2] == (f"STS,PROGRESS_UPDATE,BUF,1,4294967295,"
                          f"{saturated_uart},{saturated_uart},{BUFFER_HEX}").encode()
    decoded = [decode_buffer_diagnostics(report) for report in reports]
    assert [row["ms"] for row in decoded] == [10000, 50000, 4294967295, 9999]
    assert decoded[0] == decode_buffer_diagnostics(PAYLOAD)
    assert all(all(row[port]["saturated"].values()) for row in decoded[2:] for port in ("uart1", "uart3"))


def test_decode_buffer_record():
    decoded = decode_buffer_diagnostics(f"STS,PROGRESS_UPDATE,{PAYLOAD}\r\n".encode())
    assert decoded == {
        "ms": 10000,
        "uart1": {"sw": 0x0123, "hw": 0x4567, "fe": 0x89AB, "pe": 0xCDEF,
                  "rx_peak": 1, "tx_peak": 2,
                  "saturated": {"sw": False, "hw": False, "fe": False, "pe": False}},
        "uart3": {"sw": 65534, "hw": 65535, "fe": 0, "pe": 1,
                  "rx_peak": 63, "tx_peak": 62,
                  "saturated": {"sw": False, "hw": True, "fe": False, "pe": False}},
        "peaks": {"ir": 31, "pps": 6, "period": 7, "trace": 15, "pps_event": 3,
                  "ref_event": 2, "cmd": 63, "format": 384, "ubx_rx": 321,
                  "ubx_tx": 64, "pmtk_rx": 127},
    }
    assert decode_buffer_diagnostics(PAYLOAD.upper() + "\n") == decoded


@pytest.mark.parametrize("record", [
    PAYLOAD.replace("BUF,1", "BUF,2"),
    PAYLOAD.replace("BUF,1", "BUF,01"),
    PAYLOAD.replace("BUF,1", "LTS,1"),
    PAYLOAD.replace("10000", "4294967296"),
    PAYLOAD.replace("10000", "-1"),
    PAYLOAD.replace("10000", "1.0"),
    PAYLOAD.replace("10000", "１２３"),
    PAYLOAD.replace(UART1_HEX, UART1_HEX[:-1]),
    PAYLOAD.replace(UART3_HEX, UART3_HEX + "00"),
    PAYLOAD.replace(BUFFER_HEX, BUFFER_HEX[:-1]),
    PAYLOAD.replace(UART1_HEX, UART1_HEX[:-1] + "g"),
    PAYLOAD.replace(UART1_HEX, UART1_HEX[:-1] + " "),
    PAYLOAD.replace(BUFFER_HEX, BUFFER_HEX[:-1] + "\0"),
    PAYLOAD + ",",
    PAYLOAD + "\n\n",
    "STS,OK," + PAYLOAD,
    PAYLOAD.encode() + b"\xff",
])
def test_reject_malformed_buffer_record(record):
    with pytest.raises(ValueError):
        decode_buffer_diagnostics(record)


@pytest.mark.parametrize("block,index", [(3, 4), (3, 5), (4, 4), (4, 5)])
def test_reject_uart_peak_above_ring_capacity(block, index):
    fields = PAYLOAD.split(",")
    values = list(struct.unpack("<HHHHBB", bytes.fromhex(fields[block])))
    values[index] = 64
    fields[block] = struct.pack("<HHHHBB", *values).hex()
    with pytest.raises(ValueError, match="exceeds capacity 63"):
        decode_buffer_diagnostics(",".join(fields))


@pytest.mark.parametrize("index,capacity", list(enumerate([31, 7, 7, 15, 3, 3, 63, 384, 384, 64, 127])))
def test_enforce_buffer_peak_capacity(index, capacity):
    values = [0] * 11
    values[index] = capacity
    assert decode_buffer_diagnostics(
        PAYLOAD.replace(BUFFER_HEX, struct.pack("<BBBBBBBHHBB", *values).hex()))
    values[index] += 1
    with pytest.raises(ValueError, match=f"exceeds capacity {capacity}"):
        decode_buffer_diagnostics(PAYLOAD.replace(BUFFER_HEX, struct.pack("<BBBBBBBHHBB", *values).hex()))
