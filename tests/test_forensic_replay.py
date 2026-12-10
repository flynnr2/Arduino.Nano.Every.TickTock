"""Exercise the Nano's opt-in boot diagnostic rows on a host."""
from pathlib import Path
import shutil
import subprocess

import pytest

from firmware_helpers import extract_function


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Nano.Every/src"
RESTART = "ENABLE_RESTART_BREADCRUMBS"
CLOCK = "ENABLE_CLOCK_DIAG_STS"
HANDOFF = "ENABLE_EXTCLK_HANDOFF_DIAG_STS"
PERIODIC_SERIAL = "ENABLE_PERIODIC_SERIAL_DIAG_STS"
CLOCK_FAMILIES = ("clkdiag_core", "clkdiag_err", "clkdiag_id")


@pytest.mark.parametrize("enabled,families", [
    pytest.param((), (), id="standard"),
    pytest.param((RESTART,), ("PREV_BOOT",), id="restart-only"),
    pytest.param((CLOCK,), CLOCK_FAMILIES, id="clock-only"),
    pytest.param((HANDOFF,), (), id="handoff-without-clock"),
    pytest.param((CLOCK, HANDOFF), (*CLOCK_FAMILIES, "clkdiag_extclk"), id="clock-and-handoff"),
    pytest.param((PERIODIC_SERIAL,), (), id="serial-periodic-only"),
    pytest.param((RESTART, CLOCK, HANDOFF, PERIODIC_SERIAL),
                 ("PREV_BOOT", *CLOCK_FAMILIES, "clkdiag_extclk"), id="all-enabled"),
])
def test_boot_diagnostic_rows(tmp_path, enabled, families):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n#include <stddef.h>\n#define LED_BUILTIN 13\n")
    status = (SRC / "StatusTelemetry.cpp").read_text()
    serial = (SRC / "SerialParser.cpp").read_text()
    clock_start = status.index("#if ENABLE_CLOCK_DIAG_STS\nvoid emitStatusClockDiagnostics()")
    clock_end = status.index("void emitStatusSerialDiagnostics()", clock_start)
    functions = [
        extract_function(serial, "static bool sendStatusFromOwnedBufferImpl("),
        extract_function(serial, "void sendStatusFromOwnedBuffer("),
        extract_function(status, "char* prepareStatusLineBuf()"),
        extract_function(status, "void releaseStatusLineBuf()"),
        status[clock_start:clock_end],
        extract_function(status, "void emitStatusBootDiagnostics()"),
    ]
    (tmp_path / "forensic_replay_under_test.inc").write_text("\n".join(functions))
    binary = tmp_path / "forensic_replay"
    subprocess.run([compiler, "-std=c++11", "-O2", "-Wall", "-Werror=format",
                    "-DF_CPU=16000000UL", *(f"-D{flag}=1" for flag in enabled),
                    "-I", str(tmp_path), "-I", str(SRC),
                    str(ROOT / "tests/firmware/forensic_replay_test.cpp"),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    wire = subprocess.run([str(binary)], check=True, capture_output=True, text=True).stdout
    rows = {}
    for line in wire.splitlines():
        tag, code, family, *fields = line.split(",")
        assert (tag, code) == ("STS", "PROGRESS_UPDATE")
        assert family not in rows
        rows[family] = dict(field.split("=", 1) for field in fields)
    assert tuple(rows) == families

    if "PREV_BOOT" in rows:
        assert rows["PREV_BOOT"] == {"valid": "0"}
    if "clkdiag_core" in rows:
        assert rows["clkdiag_core"] == {
            "f_cpu": "16000000", "rstfr": "0x08", "osccfg": "0x02",
            "mclkctrla": "0x03", "mclkctrlb": "0x04", "mclkstatus": "0x05",
            "osc20mcaliba": "0x06", "osc20mcalibb": "0x07",
        }
        assert rows["clkdiag_err"] == {
            "osc16err3v": "-2", "osc16err5v": "1", "osc20err3v": "-4", "osc20err5v": "3",
        }
        assert rows["clkdiag_id"] == {"deviceid": "0x030201"}
    if "clkdiag_extclk" in rows:
        assert rows["clkdiag_extclk"] == {
            "pre_delay": "1", "sosc_clear": "0", "sosc_poll_iter": "258",
            "mclkctrla": "0x13", "mclkctrlb": "0x14", "mclkstatus": "0x15",
        }

    busy = subprocess.run([str(binary), "buffer-busy"], check=True, capture_output=True, text=True)
    assert busy.stdout == ""
