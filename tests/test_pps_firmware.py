"""Exercise production PPS processing with host-side capture/serial substitutes."""
from pathlib import Path
import shutil
import subprocess

import pytest

from firmware_helpers import extract_function


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "Nano.Every" / "src"


@pytest.mark.parametrize("target,rmc_policy,latency_diag,buffer_diag,rmc_stats", [
    (*case, False) for case in (
        (0, False, 0, 1), (5, False, 0, 1), (5, True, 0, 1), (5, True, 1, 1),
        (1, True, 1, 1), (2, True, 1, 1), (3, True, 1, 1), (4, True, 1, 1),
        (5, True, 1, 0), (6, True, 1, 1), (6, True, 1, 0),
    )
] + [(target, True, 0, 1, True) for target in range(1, 7)])
def test_production_pps_processing(tmp_path, target, rmc_policy, latency_diag, buffer_diag, rmc_stats):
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
        """#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#define LOW 0
#define HIGH 1
#define INPUT 0
#define USART_TXCIF_bm 0x40
#define SERIAL_TX_BUFFER_SIZE 64
struct UartRegisters { uint8_t STATUS; };
extern UartRegisters USART1;
class FakeSerial {
 public:
  void begin(unsigned long);
  void end();
  int available();
  int availableForWrite();
  int read();
  size_t write(uint8_t);
};
extern FakeSerial Serial, Serial1;
void pinMode(uint8_t,uint8_t);
int digitalRead(uint8_t);
"""
    )
    binary = tmp_path / "pps_runtime_test"
    harness = "rmc_pps_runtime_test.cpp" if rmc_policy else "pps_runtime_test.cpp"
    command = [compiler, "-std=c++11", "-O2", "-Werror=format", "-DF_CPU=16000000UL",
               f"-DGNSS_TARGET={target}", "-DENABLE_RESTART_BREADCRUMBS=0",
               f"-DENABLE_BUFFER_DIAGNOSTICS={buffer_diag}",
               f"-DENABLE_RMC_STATS={int(rmc_stats)}",
               f"-DENABLE_TCB_LATENCY_TRACE_ALL={int(latency_diag and buffer_diag)}",
               f"-DENABLE_TCB_LATENCY_DIAG={latency_diag}", "-DENABLE_PERIODIC_SERIAL_DIAG_STS=0",
               "-I", str(tmp_path), "-I", str(SRC),
               str(ROOT / "tests" / "firmware" / harness)]
    sources = ["PpsValidator.cpp", "FreqDiscipliner.cpp", "TunablesRuntime.cpp"]
    if rmc_policy:
        sources += ["TimingReference.cpp", "GnssController.cpp", "AdafruitGps.cpp", "RmcReceiver.cpp"]
    command += [str(SRC / name) for name in sources]
    subprocess.run(command + ["-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


@pytest.mark.parametrize("target", range(7))
def test_nano_settings_and_eeprom_recovery(tmp_path, target):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "startup_replay_under_test.inc").write_text(extract_function(
        (SRC / "PendulumCore.cpp").read_text(), "void emitStartupNow()"))
    binary = tmp_path / "nano_config_test"
    command = [compiler, "-std=c++11", "-O2", "-DF_CPU=16000000UL",
               f"-DGNSS_TARGET={target}", "-I", str(tmp_path), "-I", str(ROOT / "tests/firmware/config_stubs"), "-I", str(SRC),
               str(ROOT / "tests/firmware/eeprom_config_test.cpp")]
    command += [str(SRC / name) for name in (
        "EEPROMConfig.cpp", "TunablesRuntime.cpp", "TunableRegistry.cpp", "TunableCommands.cpp")]
    subprocess.run(command + ["-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
