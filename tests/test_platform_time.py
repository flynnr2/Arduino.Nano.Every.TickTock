"""Check actual platform microsecond conversion and Arduino delegation."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("clock_hz,arduino_timebase", [
    (16_000_000, 0), (20_000_000, 0), (16_384_000, 0), (16_000_000, 1),
])
def test_platform_micros(tmp_path, clock_hz, arduino_timebase):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text('''#pragma once
#include <stdint.h>
#include <stddef.h>
#define LED_BUILTIN 13
uint32_t micros();
uint32_t millis();
void delay(uint32_t);
''')
    binary = tmp_path / "platform_time_test"
    subprocess.run([
        compiler, "-std=c++11", "-O2", "-Wall", "-Wextra",
        f"-DF_CPU={clock_hz}UL", f"-DUSE_ARDUINO_TIMEBASE={arduino_timebase}",
        "-DDISABLE_ARDUINO_TCB3_TIMEBASE=0",
        "-I", str(tmp_path), "-I", str(ROOT / "Nano.Every/src"),
        str(ROOT / "Nano.Every/src/PlatformTime.cpp"),
        str(ROOT / "tests/firmware/platform_time_test.cpp"),
        "-o", str(binary),
    ], check=True)
    subprocess.run([str(binary)], check=True)
