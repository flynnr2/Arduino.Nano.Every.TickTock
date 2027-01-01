"""Run production serial transport/parser against paced UART and receiver rings."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("trace_all,mutations", [(0, 1), (1, 1), (0, 0)])
def test_serial_cooperative_transport_and_commands(tmp_path, trace_all, mutations):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    (tmp_path / "Arduino.h").write_text('''#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
class __FlashStringHelper;
#define F(s) reinterpret_cast<const __FlashStringHelper*>(s)
uint32_t micros();
class FakeSerial {
public:
 int available();
 int read();
 int availableForWrite();
 size_t write(const uint8_t*, size_t);
};
extern FakeSerial Serial;
''')
    (tmp_path / "avr").mkdir()
    (tmp_path / "avr/pgmspace.h").write_text(
        "#pragma once\n#include <stdio.h>\n#include <string.h>\n#include <strings.h>\n"
        "#define PSTR(s) (s)\n#define pgm_read_byte(p) (*(p))\n"
        "#define strcasecmp_P strcasecmp\n#define strlen_P strlen\n#define snprintf_P snprintf\n")
    (tmp_path / "util").mkdir()
    (tmp_path / "util/atomic.h").write_text(
        "#pragma once\n#define ATOMIC_RESTORESTATE 0\n"
        "#define ATOMIC_BLOCK(x) for (bool once = true; once; once = false)\n")
    source = (ROOT / "Nano.Every/src/SerialParser.cpp").read_text()
    # Compile the complete implementation, replacing platform includes and
    # other subsystems, not the transport or command state machine.
    (tmp_path / "serial_under_test.inc").write_text(
        source[source.index("constexpr size_t CMD_BUFFER_SIZE"):])
    binary = tmp_path / "serial_cooperative_test"
    subprocess.run([
        compiler, "-std=c++11", "-O2", "-Wall", "-Wextra",
        f"-DCLI_ALLOW_MUTATIONS={mutations}", "-DF_CPU=16000000UL", f"-DENABLE_TCB_LATENCY_TRACE_ALL={trace_all}",
        "-I", str(tmp_path), "-I", str(ROOT / "Nano.Every/src"),
        str(ROOT / "tests/firmware/serial_cooperative_test.cpp"),
        str(ROOT / "Nano.Every/src/SerialHelp.cpp"),
        str(ROOT / "Nano.Every/src/TunableRegistry.cpp"),
        str(ROOT / "Nano.Every/src/TunablesRuntime.cpp"),
        "-o", str(binary),
    ], check=True)
    subprocess.run([str(binary)], check=True)
