"""Run production capture setup, reset, ISR and assembly against fake AVR registers."""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Nano.Every/src"


@pytest.fixture(scope="module", params=[0, 1], ids=["buffer-diag-off", "buffer-diag-on"])
def capture_startup_binary(tmp_path_factory, request):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    tmp_path = tmp_path_factory.mktemp("capture_startup")
    (tmp_path / "avr").mkdir()
    (tmp_path / "util").mkdir()
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n#include <avr/io.h>\n"
        "#define LED_BUILTIN 13\n#define ISR(vector) void vector()\n"
        "inline void cli() {}\n")
    (tmp_path / "util/atomic.h").write_text(
        "#pragma once\n#define ATOMIC_RESTORESTATE 0\n"
        "#define ATOMIC_BLOCK(x) for (bool once = true; once; once = false)\n")
    (tmp_path / "avr/io.h").write_text("""#pragma once
#include <stdint.h>
struct FakeTcb {
  uint8_t CTRLA = 0, CTRLB = 0, INTCTRL = 0, INTFLAGS = 0, EVCTRL = 0;
  uint16_t CNT = 0, CCMP = 0;
};
struct FakeEvsys { uint8_t CHANNEL1, CHANNEL2, USERTCB1, USERTCB2; };
extern FakeTcb TCB0, TCB1, TCB2;
extern FakeEvsys EVSYS;
extern uint8_t SREG;
constexpr uint8_t TCB_CAPTEI_bm = 1, TCB_FILTER_bm = 2, TCB_EDGE_bm = 4;
constexpr uint8_t TCB_CLKSEL_CLKDIV1_gc = 0, TCB_CLKSEL_gm = 6, TCB_ENABLE_bm = 1;
constexpr uint8_t TCB_CNTMODE_INT_gc = 0, TCB_CNTMODE_CAPT_gc = 2, TCB_CAPT_bm = 1;
constexpr uint8_t EVSYS_GENERATOR_PORT1_PIN0_gc = 1;
constexpr uint8_t EVSYS_CHANNEL_CHANNEL1_gc = 1, EVSYS_CHANNEL_CHANNEL2_gc = 2;
#define _SFR_MEM_ADDR(reg) 0
""")
    source = (SRC / "PendulumCapture.cpp").read_text()
    # Replace only AVR-only LDS instructions. Production timestamp projection,
    # side state, init/reset register writes, ISR publication and assembly run.
    start = source.index("  asm volatile(")
    end = source.index('\n}', start)
    source = source[:start] + "  tcb0Cnt = TCB0.CNT;\n  captureCnt = TCB1.CNT;" + source[end:]
    (tmp_path / "capture_under_test.inc").write_text(source)
    binary = tmp_path / "capture_startup_test"
    subprocess.run([
        compiler, "-std=c++11", "-O2", "-DF_CPU=16000000UL",
        "-DENABLE_TCB_LATENCY_DIAG=1",
        f"-DENABLE_BUFFER_DIAGNOSTICS={request.param}",
        "-I", str(tmp_path), "-I", str(SRC),
        str(ROOT / "tests/firmware/capture_startup_test.cpp"),
        str(SRC / "CaptureInit.cpp"), str(SRC / "PeriodAssembler.cpp"),
        "-o", str(binary),
    ], check=True)
    return binary


@pytest.mark.parametrize("reinit", [0, 1])
@pytest.mark.parametrize("initially_blocked", [0, 1])
@pytest.mark.parametrize("blocked_high", [0, 1])
def test_capture_startup_polarity(capture_startup_binary, reinit, initially_blocked, blocked_high):
    subprocess.run([str(capture_startup_binary), str(reinit), str(initially_blocked), str(blocked_high)],
                   check=True)
