"""Host checks of the real shared latency queue, processor and wire formatters."""
from pathlib import Path
import shutil
import subprocess

import pytest

from firmware_helpers import extract_function

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Nano.Every/src"


def summary(now, drops, tick, tock, pps):
    fields = [f"LTS,m={now},d={drops}"]
    for prefix, values in zip(("t1t", "t1k", "t2p"), (tick, tock, pps)):
        fields.extend(f"{prefix}_{key}={value}"
                      for key, value in zip(("n", "l", "min", "max", "sp"), values))
    return ",".join(fields)


@pytest.mark.parametrize("trace_all,trace_flags", [
    pytest.param(False, [], id="default-spike-only"),
    pytest.param(True, ["-DENABLE_TCB_LATENCY_TRACE_ALL=1"], id="every-event"),
])
def test_shared_latency_queue_processing_and_wire(tmp_path, trace_all, trace_flags):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n")
    capture = (SRC / "PendulumCapture.cpp").read_text()
    telemetry = (SRC / "PendulumTelemetry.cpp").read_text()
    core = (SRC / "PendulumCore.cpp").read_text()
    functions = [extract_function(capture, signature) for signature in (
        "static inline uint8_t tcbLatency_mask(",
        "static inline void tcbLatencyTracePushIsr(",
        "bool captureTryPopTcbLatencyTrace(",
        "uint32_t captureDroppedTcbLatencyTraceEvents(")]
    functions += [extract_function(telemetry, signature) for signature in (
        "void emit_tcb_latency_trace_event(", "void emit_tcb_latency_summary(")]
    functions.append(extract_function(core, "static void processTcbLatencyDiagnostics("))
    (tmp_path / "latency_under_test.inc").write_text("\n".join(functions))
    binary = tmp_path / "latency"
    subprocess.run([compiler, "-std=c++11", "-O2", "-Wall", "-Werror=format",
                    "-DF_CPU=16000000UL", *trace_flags,
                    "-I", str(tmp_path), "-I", str(SRC),
                    str(ROOT / "tests/firmware/latency_diagnostics_test.cpp"),
                    "-o", str(binary)], check=True, capture_output=True, text=True)
    lines = subprocess.run([str(binary)], check=True, capture_output=True, text=True).stdout.splitlines()
    expected = []
    if trace_all:
        expected.append("LT,m=100,s=11,t=1,e=T,x=100001,l=20,c=1000,n=1020")
    expected.append("LT,m=100,s=22,t=1,e=K,x=200002,l=200,c=2000,n=2200")
    if trace_all:
        expected.append("LT,m=100,s=33,t=2,e=P,x=300003,l=40,c=3000,n=3040")
    expected.append("LT,m=100,s=44,t=1,e=T,x=100004,l=161,c=1000,n=1161")
    if trace_all:
        expected.append("LT,m=100,s=55,t=1,e=K,x=200005,l=159,c=2000,n=2159")
    expected.append("LT,m=100,s=66,t=2,e=P,x=300006,l=160,c=3000,n=3160")
    zero = (0, 0, 0, 0, 0)
    expected += [summary(5000, 0, (2, 161, 20, 161, 1), (2, 159, 159, 200, 1),
                         (2, 160, 40, 160, 1)), summary(10000, 0, zero, zero, zero),
                 summary(15000, 3, zero, zero, zero)]
    if trace_all:
        for index in list(range(5, 8)) + list(range(8, 16)):
            latency = 50 + index if index < 8 else 100 + index - 8
            expected.append(f"LT,m={19999 if index < 13 else 20000},s={index},t=1,e=T,x={400000 + index},"
                            f"l={latency},c={4000 + index},n={4000 + index + latency}")
    expected += [summary(20000, 3, (11, 107, 55, 107, 0), zero, zero),
                 summary(25000, 3, zero, zero, zero)]
    max_u32, max_u16 = (1 << 32) - 1, (1 << 16) - 1
    max_bucket = (max_u32, max_u16, max_u16, max_u16, max_u32)
    expected.append(summary(max_u32, max_u32, max_bucket, max_bucket, max_bucket))
    assert lines == expected
