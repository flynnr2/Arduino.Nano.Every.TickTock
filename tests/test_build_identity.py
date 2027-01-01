"""Run the production identity formatter, flags and replay paths on a host."""
from pathlib import Path
import csv
import importlib.util
import shutil
import subprocess

import pytest

from firmware_helpers import extract_function

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Nano.Every/src"


# Git and dirty state are formatted independently of the three feature fields.
# Exercise all stamps with production flags and each feature profile with a clean stamp.
IDENTITY_WIRE_CASES = [
    pytest.param({}, "0068", 0, id="clean-production"),
    pytest.param({"ENABLE_BUFFER_DIAGNOSTICS": 0}, "0068", 0, id="stock-core"),
    pytest.param({}, "0068", 1, id="dirty-production"),
    pytest.param({}, "0068", None, id="unstamped-production"),
    pytest.param({"ENABLE_STACK_CANARY_STS": 0}, "0068", 0, id="clean-canary-off"),
    pytest.param({"ENABLE_GNSS_CONTROL": 0}, "0048", 0, id="clean-gnss-off"),
    pytest.param({"GNSS_TARGET": 0}, "0048", 0, id="pps-only"),
    pytest.param({"ENABLE_GNSS_DIAGNOSTICS": 0}, "0068", 0, id="gnss-diags-off"),
    pytest.param({"GNSS_TARGET": 1}, "0068", 0, id="neo-m8t"),
    pytest.param({"GNSS_TARGET": 2}, "0068", 0, id="neo-f10t"),
    pytest.param({"GNSS_TARGET": 3}, "0068", 0, id="max-m10s"),
    pytest.param({"GNSS_TARGET": 4}, "0068", 0, id="zed-f9t"),
    pytest.param({"GNSS_TARGET": 5}, "0068", 0, id="adafruit-target"),
    pytest.param({"GNSS_TARGET": 6}, "0068", 0, id="max-m8q"),
    pytest.param({"ENABLE_TCB_LATENCY_DIAG": 0}, "0060", 0, id="clean-capture-only"),
    pytest.param({"ENABLE_TCB_LATENCY_TRACE_ALL": 1}, "0078", 0, id="clean-every-event"),
    pytest.param({"ENABLE_TCB_LATENCY_DIAG": 0, "ENABLE_RMC_STATS": 1}, "0060", 0, id="gnss-stats"),
    pytest.param({"ENABLE_RESTART_BREADCRUMBS": 1}, "0468", 0, id="clean-restart-forensics"),
    pytest.param({"ENABLE_CLOCK_DIAG_STS": 1, "ENABLE_EXTCLK_HANDOFF_DIAG_STS": 1},
                 "0868", 0, id="clean-clock-forensics"),
    pytest.param({"ENABLE_PERIODIC_SERIAL_DIAG_STS": 1}, "1068", 0, id="clean-serial-forensics"),
    pytest.param({"ENABLE_RESTART_BREADCRUMBS": 1, "ENABLE_CLOCK_DIAG_STS": 1,
                  "ENABLE_PERIODIC_SERIAL_DIAG_STS": 1, "USE_ARDUINO_TIMEBASE": 1,
                  "ENABLE_TCB_LATENCY_TRACE_ALL": 1}, "5c78", 0, id="clean-retained-flags"),
]


FLAG_MACROS = {
    3: "ENABLE_TCB_LATENCY_DIAG", 4: "ENABLE_TCB_LATENCY_TRACE_ALL",
    5: "ENABLE_GNSS_CONTROL", 6: "USE_EXTCLK_MAIN",
    10: "ENABLE_RESTART_BREADCRUMBS", 11: "ENABLE_CLOCK_DIAG_STS",
    12: "ENABLE_PERIODIC_SERIAL_DIAG_STS",
    14: "USE_ARDUINO_TIMEBASE",
}


@pytest.mark.parametrize("bit,name", tuple(FLAG_MACROS.items()), ids=list(FLAG_MACROS.values()))
def test_identity_flag_bit_assignment(tmp_path, bit, name):
    """Check each documented bit independently so swapped bits cannot hide."""
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n#include <stddef.h>\n")
    defines = {macro: 0 for macro in FLAG_MACROS.values()}
    defines[name] = 1
    expected = 1 << bit
    if bit == 4:  # Trace-all is effective only with latency diagnostics.
        defines["ENABLE_TCB_LATENCY_DIAG"] = 1
        expected |= 1 << 3
    source = tmp_path / "flag.cpp"
    source.write_text('#include "StsHeader.h"\n'
                      f'static_assert(StsHeader::identityFlags() == {expected}, "identity bit");\n')
    subprocess.run([compiler, "-std=c++11", "-fsyntax-only", "-DF_CPU=16000000UL",
                    *(f"-D{macro}={value}" for macro, value in defines.items()),
                    "-I", str(tmp_path), "-I", str(SRC), str(source)],
                   check=True, capture_output=True, text=True)


def test_identity_reserved_bits_stay_zero(tmp_path):
    """Reserved bits remain clear with current flags enabled."""
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n#include <stddef.h>\n")
    source = tmp_path / "reserved.cpp"
    source.write_text('#include "StsHeader.h"\n'
                      'static_assert((StsHeader::identityFlags() & ((1u << 0) | (1u << 1) | (1u << 2) | (1u << 7) | (1u << 8) | (1u << 9) | (1u << 13) | (1u << 15))) == 0, "reserved bits");\n'
                      'static_assert(StsHeader::identityFlags() == EXPECTED_FLAGS, "gated flags");\n')
    all_flags = {macro: 1 for macro in FLAG_MACROS.values()}
    inactive_trace = {macro: 0 for macro in FLAG_MACROS.values()}
    inactive_trace["ENABLE_TCB_LATENCY_TRACE_ALL"] = 1
    for defines, expected in ((all_flags, 0x5c78), (inactive_trace, 0)):
        subprocess.run([compiler, "-std=c++11", "-fsyntax-only", "-DF_CPU=16000000UL",
                        f"-DEXPECTED_FLAGS={expected}",
                        *(f"-D{macro}={value}" for macro, value in defines.items()),
                        "-I", str(tmp_path), "-I", str(SRC), str(source)],
                       check=True, capture_output=True, text=True)



@pytest.mark.parametrize("macro,value", [
    ("DUAL_PPS_PROFILING", 0), ("DUAL_PPS_PROFILING", 1),
    ("SAMPLE_DIAGNOSTIC_DETAIL", 2),
    ("ENABLE_ENV_SENSORS", 0), ("ENABLE_ENV_SENSORS", 1),
    ("ENABLE_ENV_SHT4X", 0), ("ENABLE_ENV_SHT4X", 1),
    ("ENABLE_ENV_BMP280", 0), ("ENABLE_ENV_BMP280", 1),
    ("ENABLE_MEMORY_TELEMETRY_STS", 0), ("ENABLE_MEMORY_TELEMETRY_STS", 1),
    ("MEMORY_TELEMETRY_PERIOD_MS", 5000),
    ("ENABLE_MEMORY_LOW_WATER_WARN_STS", 0), ("ENABLE_MEMORY_LOW_WATER_WARN_STS", 1),
    ("MEMORY_LOW_WATER_WARN_BYTES", 256),
    ("ENABLE_DIAGNOSTIC_TELEMETRY", 0),
    ("ENABLE_DIAGNOSTIC_TELEMETRY", 1),
    ("PPS_TUNING_TELEMETRY", 0),
    ("PPS_TUNING_TELEMETRY", 1),
    ("ENABLE_PPS_BASELINE_TELEMETRY", 0),
    ("ENABLE_PPS_BASELINE_TELEMETRY", 1),
    ("ENABLE_PPS_DETAILED_METRICS", 0),
    ("ENABLE_PPS_DETAILED_METRICS", 1),
    ("PPS_TUNE_WIN_SIZE", 24),
    ("ENABLE_PERIODIC_FLUSH", 0),
    ("ENABLE_PERIODIC_FLUSH", 1),
    ("FLUSH_PERIOD_MS", 250),
    ("ENABLE_ADAFRUIT_PPS_UTC", 0), ("ENABLE_ADAFRUIT_PPS_UTC", 1),
])
def test_retired_selector_define_is_rejected(tmp_path, macro, value):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n#include <stddef.h>\n")
    source = tmp_path / "retired.cpp"
    source.write_text('#include "Config.h"\n')
    result = subprocess.run([compiler, "-std=c++11", "-fsyntax-only", "-DF_CPU=16000000UL",
                             f"-D{macro}={value}", "-I", str(tmp_path),
                             "-I", str(SRC), str(source)], capture_output=True, text=True)
    assert result.returncode != 0
    assert f"{macro} has been retired; remove it from build flags" in result.stderr


@pytest.mark.parametrize("defines,message", [
    (["ADAFRUIT_PPS_UTC_MIN_MS=40"], "use PPS_UTC_MIN_MS"),
    (["ADAFRUIT_PPS_UTC_MAX_MS=850"], "use PPS_UTC_MAX_MS"),
    (["PPS_UTC_MIN_MS=0", "PPS_UTC_MAX_MS=0"], "PPS UTC window must satisfy"),
])
def test_retired_or_disabled_pairing_window_is_rejected(tmp_path, defines, message):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n#include <stddef.h>\n")
    source = tmp_path / "window.cpp"
    source.write_text('#include "Config.h"\n')
    result = subprocess.run([compiler, "-std=c++11", "-fsyntax-only", "-DF_CPU=16000000UL",
                             *(f"-D{define}" for define in defines), "-I", str(tmp_path),
                             "-I", str(SRC), str(source)], capture_output=True, text=True)
    assert result.returncode != 0
    assert message in result.stderr


@pytest.mark.parametrize("defines,flags,dirty", IDENTITY_WIRE_CASES)
def test_identity_wire_and_replay(tmp_path, defines, flags, dirty):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n#include <stddef.h>\n")
    status = (SRC / "StatusTelemetry.cpp").read_text()
    serial = (SRC / "SerialParser.cpp").read_text()
    core = (SRC / "PendulumCore.cpp").read_text()
    functions = [
        extract_function(serial, "static bool sendStatusFromOwnedBufferImpl("),
        extract_function(serial, "void sendStatusFromOwnedBuffer("),
    ]
    functions += [extract_function(status, signature) for signature in (
        "char* prepareStatusLineBuf()", "void releaseStatusLineBuf()",
        "void emitBuildIdentity()", "void emitActiveSettings()", "void emitStatusProtocolReplayRequired()",
        "void emitStatusBootHeaders()")]
    functions += [extract_function(core, signature) for signature in (
        "void emitStartupNow()", "void emitMetadataNow()")]
    (tmp_path / "build_identity_under_test.inc").write_text("\n".join(functions))
    binary = tmp_path / "identity"
    options = [f"-D{key}={value}" for key, value in defines.items()]
    if dirty is not None:
        options += ['-DGIT_SHA="0123456789ab"', f"-DBUILD_DIRTY={dirty}"]
    subprocess.run([compiler, "-std=c++11", "-O2", "-Wall", "-Werror=format",
                    "-DF_CPU=16000000UL", *options, "-I", str(tmp_path),
                    "-I", str(SRC), str(ROOT / "tests/firmware/build_identity_test.cpp"),
                    str(SRC / "TunableRegistry.cpp"), str(SRC / "TunablesRuntime.cpp"),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    wire = subprocess.run([str(binary)], check=True, capture_output=True, text=True).stdout
    git, state = ("unknown", "unknown") if dirty is None else ("0123456789ab", str(dirty))
    target = defines.get("GNSS_TARGET", 5 if defines.get("ENABLE_GNSS_CONTROL", 1) else 0)
    target_names = ("pps-only", "neo-m8t", "neo-f10t", "max-m10s", "zed-f9t", "adafruit", "max-m8q")
    utc = int(bool(target))
    canary = defines.get("ENABLE_STACK_CANARY_STS", 1)
    stats = ",rmc_stats=1" if defines.get("ENABLE_RMC_STATS") else ""
    identity = (f"STS,PROGRESS_UPDATE,build_id,git={git},dirty={state},flags={flags},"
                f"pps_utc={utc},stack_canary={canary},"
                f"gnss_target={target_names[target]},"
                f"gnss_diag={utc * defines.get('ENABLE_GNSS_DIAGNOSTICS', 1)},"
                f"buf={defines.get('ENABLE_BUFFER_DIAGNOSTICS', 1)}{stats}\n")
    settings = (f"STS,PROGRESS_UPDATE,settings,1,4294967295,1,{target},0,0,600,500,-700000000,700000000,0,"
                "3,8,50,150,175,600,30,300,900,5,65535,2200,2200,2000,60000,120000\n")
    assert wire == (identity + settings) * 4  # boot, protocol replay, startup, late attach
    assert len(identity) < 128 + len(",buf=1") + len(stats)
    spec = importlib.util.spec_from_file_location("identity_capture", ROOT / "tools/nano_capture.py")
    logger = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(logger)
    out = tmp_path / "capture"
    with logger.Capture(out) as capture:
        capture.feed(wire.encode())
        assert capture.counts["STS"] == 8 and capture.malformed == 0
        assert capture.firmware_build == identity.strip().split(",", 2)[2]
        assert capture.settings_report["status"] == settings.strip().split(",", 2)[2]
    with (out / "STS.CSV").open() as stream:
        rows = list(csv.DictReader(stream))
    assert [row["family"] for row in rows] == ["build_id", "settings"] * 4
    assert [row["raw"] for row in rows] == wire.splitlines()
