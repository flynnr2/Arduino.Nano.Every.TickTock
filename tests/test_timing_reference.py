import pathlib
import subprocess


def test_timing_reference(tmp_path):
    root = pathlib.Path(__file__).resolve().parents[1]
    (tmp_path / "Arduino.h").write_text('''#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#define LOW 0
#define HIGH 1
#define INPUT 0
#define SERIAL_TX_BUFFER_SIZE 64
#define USART_TXCIF_bm 0x40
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
void pinMode(uint8_t, uint8_t);
int digitalRead(uint8_t);
''')
    executable = tmp_path / "timing_reference_test"
    cmd = ["c++", "-std=c++11", "-Wall", "-Wextra", "-DF_CPU=16000000UL",
           "-I", str(tmp_path), "-I", str(root / "Nano.Every/src"),
           str(root / "Nano.Every/src/TimingReference.cpp"),
           str(root / "Nano.Every/src/GnssController.cpp"),
           str(root / "Nano.Every/src/AdafruitGps.cpp"),
           str(root / "Nano.Every/src/RmcReceiver.cpp"),
           str(root / "tests/firmware/timing_reference_test.cpp"), "-o", str(executable)]
    for flags in (["-DGNSS_TARGET=-1"],
                  ["-DGNSS_TARGET=-1", "-DPPS_UTC_MIN_MS=50", "-DPPS_UTC_MAX_MS=800"],
                  ["-DGNSS_TARGET=-1", "-DENABLE_BUFFER_DIAGNOSTICS=0"],
                  ["-DENABLE_GNSS_CONTROL=0"], ["-DGNSS_TARGET=0"],
                  ["-DGNSS_TARGET=-1", "-DDATA_SERIAL=Serial1", "-DTEST_CONFLICT"],
                  ["-DGNSS_TARGET=-1", "-DCMD_SERIAL=Serial1", "-DTEST_CONFLICT"]):
        subprocess.run(cmd[:5] + flags + cmd[5:], check=True)
        subprocess.run([str(executable)], check=True)
