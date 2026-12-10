"""Exercise the production capture transitions with simulated registers."""
from pathlib import Path
import shutil
import subprocess

import pytest

from firmware_helpers import extract_function

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Nano.Every/src"


def test_optical_capture_polarity_and_transition(tmp_path):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text("#pragma once\n#include <stdint.h>\n#define LED_BUILTIN 13\n")
    (tmp_path / "util").mkdir()
    (tmp_path / "util/atomic.h").write_text(
        "#pragma once\n#define ATOMIC_RESTORESTATE 0\n"
        "#define ATOMIC_BLOCK(x) for (bool once=true; once; once=false)\n")
    source = (SRC / "PendulumCapture.cpp").read_text()
    init = (SRC / "CaptureInit.cpp").read_text()
    parts = [extract_function(source, signature) for signature in (
        "static inline void configureOpticalEdges()", "bool captureTryPopEdge(",
        "void captureResetOptical()", "ISR(TCB1_INT_vect)")]
    parts.append(extract_function(init, "void tcb1_init_IR_capt()"))
    (tmp_path / "optical_under_test.inc").write_text("\n".join(parts))
    binary = tmp_path / "optical_test"
    subprocess.run([compiler, "-std=c++11", "-O2", "-DF_CPU=16000000UL",
                    "-DENABLE_TCB_LATENCY_DIAG=0", "-I", str(tmp_path), "-I", str(SRC),
                    str(ROOT / "tests/firmware/optical_polarity_test.cpp"),
                    str(SRC / "PeriodAssembler.cpp"), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
