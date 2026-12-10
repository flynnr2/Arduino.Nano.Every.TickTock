"""Exercise production PPS processing with host-side capture/serial substitutes."""
from pathlib import Path
import shutil
import subprocess

import pytest

from firmware_helpers import extract_function


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Nano.Every" / "src"


@pytest.mark.parametrize("gnss_enabled", [0, 1])
def test_production_pps_processing(tmp_path, gnss_enabled):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required for firmware regression tests")
    source = (SRC / "PendulumCore.cpp").read_text()
    globals_ = source[source.index("static_assert(sizeof(uint16_t)"):
                      source.index("void resetRuntimeStateAfterTunablesChange()")]
    (tmp_path / "pps_runtime_under_test.inc").write_text(
        globals_ + "\n" + extract_function(source, "void resetRuntimeStateAfterTunablesChange()")
        + "\n" + extract_function(source, "void resetPpsRuntimeAfterSettingsChange()")
        + "\n" + extract_function(source, "static uint32_t process_pps(uint8_t budget_remaining)")
    )
    (tmp_path / "Arduino.h").write_text(
        "#pragma once\n#include <stdint.h>\n#define LED_BUILTIN 13\n"
    )
    binary = tmp_path / "pps_runtime_test"
    command = [compiler, "-std=c++11", "-O2", "-Werror=format", "-DF_CPU=16000000UL",
               f"-DENABLE_GNSS_CONTROL={gnss_enabled}", "-DENABLE_RESTART_BREADCRUMBS=0",
               "-DENABLE_TCB_LATENCY_DIAG=0", "-DENABLE_PERIODIC_SERIAL_DIAG_STS=0",
               "-I", str(tmp_path), "-I", str(SRC),
               str(ROOT / "tests" / "firmware" / "pps_runtime_test.cpp")]
    command += [str(SRC / name) for name in ("PpsValidator.cpp", "FreqDiscipliner.cpp", "TunablesRuntime.cpp")]
    subprocess.run(command + ["-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_nano_settings_and_eeprom_recovery(tmp_path):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "startup_replay_under_test.inc").write_text(extract_function(
        (SRC / "PendulumCore.cpp").read_text(), "void emitStartupNow()"))
    binary = tmp_path / "nano_config_test"
    command = [compiler, "-std=c++11", "-O2", "-DF_CPU=16000000UL",
               "-I", str(tmp_path), "-I", str(ROOT / "tests/firmware/config_stubs"), "-I", str(SRC),
               str(ROOT / "tests/firmware/eeprom_config_test.cpp")]
    command += [str(SRC / name) for name in (
        "EEPROMConfig.cpp", "TunablesRuntime.cpp", "TunableRegistry.cpp", "TunableCommands.cpp")]
    subprocess.run(command + ["-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
