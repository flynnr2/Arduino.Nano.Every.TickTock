"""Exercise the production Nano stack watermark using simulated SRAM addresses."""

from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "Nano.Every" / "src"
FIXTURES = ROOT / "tests" / "firmware"


@pytest.mark.parametrize("enabled, period", [(None, None), (1, 37), (0, None)],
                         ids=["production-default", "short-period", "disabled"])
def test_stack_canary(tmp_path, enabled, period):
    (tmp_path / "avr").mkdir()
    (tmp_path / "avr" / "io.h").write_text("""#pragma once
#include <stdint.h>
uintptr_t fakeStackPointer();
#define SP fakeStackPointer()
""")
    (tmp_path / "util").mkdir()
    (tmp_path / "util" / "atomic.h").write_text("""#pragma once
extern bool interruptsEnabled;
class SimulatedAtomicBlock {
 public:
  SimulatedAtomicBlock() : previous_(interruptsEnabled) { interruptsEnabled = false; }
  ~SimulatedAtomicBlock() { interruptsEnabled = previous_; }
  explicit operator bool() const { return active_; }
  void finish() { active_ = false; }
 private:
  bool previous_;
  bool active_ = true;
};
#define ATOMIC_RESTORESTATE 0
#define ATOMIC_BLOCK(mode) for (SimulatedAtomicBlock atomic; atomic; atomic.finish())
""")
    executable = tmp_path / "stack_canary"
    flags = [f"-DEXPECTED_CANARY_PERIOD_MS={period or 10000}UL"]
    if enabled is not None:
        flags.append(f"-DENABLE_STACK_CANARY_STS={enabled}")
    if period is not None:
        flags.append(f"-DSTACK_CANARY_REPORT_PERIOD_MS={period}UL")
    subprocess.run([
        "c++", "-std=c++11", "-O2", "-Wall", "-Wextra", "-Werror=format", "-DF_CPU=16000000UL",
        *flags, "-I", str(tmp_path), "-I", str(FIXTURES / "config_stubs"), "-I", str(SOURCE),
        str(SOURCE / "StackCanary.cpp"), str(FIXTURES / "stack_canary_test.cpp"),
        "-o", str(executable),
    ], check=True)
    scenarios = ("report", "below", "guard", "one-byte", "heap-start") if enabled != 0 else ("disabled",)
    for scenario in scenarios:
        subprocess.run([str(executable), scenario], check=True)
