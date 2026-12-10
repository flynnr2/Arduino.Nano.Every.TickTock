"""Exercise the copied megaAVR UART core with synthetic register reads."""
from pathlib import Path
import runpy
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
OVERLAY = runpy.run_path(str(ROOT / "tools/nano_core_overlay.py"))
PREPARE = OVERLAY["prepare_core"]

REGISTERS = r"""
#pragma once
#include <stdint.h>
#include <string>

#define RAMEND 0x3fff
#define RAMSTART 0x2800
#define F_CPU 16000000UL
#define ISR(vector) void vector()

extern std::string receiveReads;
struct RxRegister {
    char name;
    uint8_t value;
    operator uint8_t() const volatile {
        receiveReads += name;
        return value;
    }
};

struct USART_t {
    RxRegister RXDATAH{'H', 0};
    RxRegister RXDATAL{'L', 0};
    uint8_t CTRLA = 0, CTRLB = 0, CTRLC = 0, STATUS = 0, TXDATAL = 0;
    uint16_t BAUD = 0;
};
extern USART_t USART1, USART3;
extern uint8_t SREG;
struct CpuInterrupt { uint8_t STATUS, LVL1VEC; };
extern CpuInterrupt CPUINT;
struct PortMux { uint8_t USARTROUTEA; };
extern PortMux PORTMUX;
struct SignatureRow { int8_t OSC16ERR5V; };
extern SignatureRow SIGROW;
inline void cli() { SREG &= 0x7f; }
inline void pinMode(uint8_t, uint8_t) {}
inline void digitalWrite(uint8_t, uint8_t) {}

constexpr uint8_t INPUT_PULLUP = 2, OUTPUT = 1, HIGH = 1;
constexpr uint8_t USART_PERR_bm = 0x02, USART_FERR_bm = 0x04, USART_BUFOVF_bm = 0x40;
constexpr uint8_t USART_DREIE_bm = 0x20, USART_DREIF_bm = 0x20, USART_TXCIF_bm = 0x40;
constexpr uint8_t USART_RXCIE_bm = 0x80, USART_RXEN_bm = 0x80, USART_TXEN_bm = 0x40;
constexpr uint8_t USART_RXMODE_CLK2X_gc = 2, USART_RXMODE_NORMAL_gc = 0;
constexpr uint8_t CPU_I_bm = 0x80, CPUINT_LVL0EX_bm = 1;
constexpr uint16_t USART_CMODE_ASYNCHRONOUS_gc = 0, USART_CHSIZE_8BIT_gc = 3;
constexpr uint16_t USART_PMODE_DISABLED_gc = 0, USART_SBMODE_1BIT_gc = 0;
"""

PINS = r"""
#pragma once
#include <avr/io.h>

#define HWSERIAL0 (&USART3)
#define HWSERIAL0_RXC_VECTOR usbRx
#define HWSERIAL0_DRE_VECTOR usbDre
#define HWSERIAL0_DRE_VECTOR_NUM 38
#define HWSERIAL0_MUX 0x40
#define PIN_WIRE_HWSERIAL0_RX 24
#define PIN_WIRE_HWSERIAL0_TX 25
#define HWSERIAL1 (&USART1)
#define HWSERIAL1_RXC_VECTOR gpsRx
#define HWSERIAL1_DRE_VECTOR gpsDre
#define HWSERIAL1_DRE_VECTOR_NUM 27
#define HWSERIAL1_MUX 0x04
#define PIN_WIRE_HWSERIAL1_RX 0
#define PIN_WIRE_HWSERIAL1_TX 1
"""

ATOMIC = r"""
#pragma once
#include <avr/io.h>

struct TestAtomicGuard {
    uint8_t saved = SREG;
    bool active = true;
    TestAtomicGuard() { cli(); }
    ~TestAtomicGuard() { SREG = saved; }
};
#define ATOMIC_RESTORESTATE 0
#define ATOMIC_BLOCK(_) for (TestAtomicGuard guard; guard.active; guard.active = false)
"""

HARNESS = r"""
#include <cassert>
#include "UART.h"
#include "UartDiagnostics.h"

std::string receiveReads;
USART_t USART1, USART3;
uint8_t SREG = CPU_I_bm;
CpuInterrupt CPUINT{};
PortMux PORTMUX{};
SignatureRow SIGROW{};
void usbRx();
void gpsRx();
void usbDre();
void gpsDre();
void serialEvent() {}
void serialEvent1() {}

size_t arduino::Print::write(const uint8_t*, size_t) { return 0; }

void receive(USART_t& port, void (*irq)(), uint8_t status, uint8_t byte) {
    port.RXDATAH.value = status;
    port.RXDATAL.value = byte;
    receiveReads.clear();
    irq();
    assert(receiveReads == "HL");
}

int main() {
    static_assert(SERIAL_RX_BUFFER_SIZE == 64 && SERIAL_TX_BUFFER_SIZE == 64,
                  "Nano Every rings retain their stock sizes");
    assert(SREG == CPU_I_bm);
    USART3.STATUS = USART_DREIF_bm;
    assert(Serial.write('d') == 1 && USART3.TXDATAL == 'd');
    USART3.STATUS = 0;
    USART1.STATUS = 0;

    receive(USART3, usbRx, USART_BUFOVF_bm, 'u');
    receive(USART1, gpsRx, USART_PERR_bm | USART_BUFOVF_bm | USART_FERR_bm, 'p');
    assert(Serial.read() == 'u');
    assert(Serial1.read() == -1);
    Serial1.bind(Serial);
    receive(USART1, gpsRx, USART_FERR_bm, 'f');
    assert(Serial1.read() == 'f');
    assert(Serial.availableForWrite() == 62);
    usbDre();
    assert(USART3.TXDATAL == 'f');

    for (int i = 0; i < 63; ++i) {
        receive(USART1, gpsRx, 0, i);
        usbDre();
    }
    receive(USART1, gpsRx, USART_FERR_bm, 'x');
    usbDre();
    assert(USART3.TXDATAL == 'x'); // Full RX still forwards a parity-clean byte.
    assert(Serial1.available() == 63 && Serial1.read() == 0);
    receive(USART1, gpsRx, 0, 'r');
    usbDre();
    assert(Serial1.available() == 63);
    for (int i = 1; i < 63; ++i) assert(Serial1.read() == i);
    assert(Serial1.read() == 'r');

    for (int i = 0; i < 63; ++i) assert(Serial.write(i) == 1);
    assert(Serial.availableForWrite() == 0);
    for (int i = 0; i < 63; ++i) {
        usbDre();
        assert(USART3.TXDATAL == i);
    }
    assert(Serial.availableForWrite() == 63);
    Serial1.write('w');
    gpsDre();
    assert(USART1.TXDATAL == 'w');

#if ENABLE_BUFFER_DIAGNOSTICS
    assert(uartDiagnosticsCoreVersion() == 1);
    UartDiagnosticsSnapshot usb{}, gps{};
    assert(uartDiagnosticsSnapshot(3, usb));
    assert(uartDiagnosticsSnapshot(1, gps));
    assert(!uartDiagnosticsSnapshot(2, gps));
    assert(usb.sw == 0 && usb.hw == 1 && usb.fe == 0 && usb.pe == 0);
    assert(usb.rx_peak == 1 && usb.tx_peak == 63);
    assert(gps.sw == 1 && gps.hw == 1 && gps.fe == 3 && gps.pe == 1);
    assert(gps.rx_peak == 63 && gps.tx_peak == 1);

    for (int i = 0; i < 63; ++i) {
        receive(USART1, gpsRx, 0, i);
        usbDre();
    }
    for (int i = 0; i < 65536; ++i) {
        receive(USART1, gpsRx, USART_BUFOVF_bm | USART_FERR_bm, 0);
        usbDre();
        receive(USART1, gpsRx, USART_PERR_bm, 0);
    }
    SREG = 0;
    assert(uartDiagnosticsSnapshot(1, gps));
    assert(SREG == 0);
    assert(gps.sw == UINT16_MAX && gps.hw == UINT16_MAX
        && gps.fe == UINT16_MAX && gps.pe == UINT16_MAX);
#endif
}
"""


def test_core_overlay_rejects_changed_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "UART.h").write_text("modified stock header\n")
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="does not match Arduino megaAVR"):
        PREPARE(source, output)
    assert not output.exists()


def test_uart_diagnostics_core(tmp_path):
    # This harness exercises the exact compiler inputs generated from the
    # installed pinned core. Python-only test environments skip it.
    candidates = (Path.home() / "Library/Arduino15", Path.home() / ".arduino15")
    import os
    cores = ([Path(os.environ["PENDULUM_AVR_CORE"])] if os.environ.get("PENDULUM_AVR_CORE") else
             [root / "packages/arduino/hardware/megaavr/1.8.8/cores/arduino" for root in candidates])
    source = next((path for path in cores if path.is_dir()), None)
    compiler = shutil.which("c++")
    if source is None or compiler is None:
        if os.environ.get("PENDULUM_REQUIRE_AVR_CORE") == "true":
            pytest.fail("Required pinned Arduino core or host C++ compiler is missing")
        pytest.skip("Requires a host C++ compiler and installed Arduino megaAVR 1.8.8 core")

    overlay = tmp_path / "overlay"
    metadata = PREPARE(source, overlay)
    assert metadata["version"] == "1.8.8"
    assert (source / "UART.h").read_bytes() == (overlay / "UART.h").read_bytes()
    # A discarded volatile scalar is loaded on AVR. The mock class needs
    # an explicit conversion to model that load in the stock parity path.
    rx = overlay / "UART_private.h"
    rx.write_text(rx.read_text().replace(
        "\n    (*_hwserial_module).RXDATAL;\n",
        "\n    (void)static_cast<uint8_t>((*_hwserial_module).RXDATAL);\n",
    ))
    (overlay / "Arduino.h").write_text("#pragma once\n#include <avr/io.h>\n")
    (overlay / "pins_arduino.h").write_text(PINS)
    (overlay / "avr").mkdir()
    (overlay / "avr/io.h").write_text(REGISTERS)
    (overlay / "avr/interrupt.h").write_text("#pragma once\n#include <avr/io.h>\n")
    (overlay / "util").mkdir()
    (overlay / "util/atomic.h").write_text(ATOMIC)
    harness = overlay / "harness.cpp"
    harness.write_text(HARNESS)
    for enabled in (0, 1):
        exe = tmp_path / f"uart-diagnostics-{enabled}"
        subprocess.run([
            compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror", "-Wno-reorder",
            "-DARDUINO_AVR_NANO_EVERY", f"-DENABLE_BUFFER_DIAGNOSTICS={enabled}",
            "-I", str(overlay), "UART.cpp", "UART0.cpp", "UART1.cpp",
            "harness.cpp", "-o", str(exe),
        ], check=True, cwd=overlay)
        subprocess.run([str(exe)], check=True, timeout=5)
