"""Copy and instrument the pinned Arduino megaAVR core for a project build."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import shutil


CORE_VERSION = "1.8.8"
HEADER = Path(__file__).resolve().parents[1] / "Nano.Every/src/UartDiagnostics.h"
SOURCE_SHA256 = {
    "UART.h": "810f442de964012514e8b9155c8fd923e5ddb1afca64300ab6a76b604a6222d3",
    "UART.cpp": "1178e3b049dd1c97e4c2044b59b6ee567911571dc27937f4eb27a61d33f1dbef",
    "UART_private.h": "d7b6a71ec26bed8d632da13a9208e7b2bb46907a3dc82f9faab996dcef064184",
}
RX_SIGNATURE = "void UartClass::_rx_complete_irq(void)\n{\n"
RX_END = "}\n\n#endif // whole file"
TX_PUBLISH = "    _tx_buffer_head = i;"
DIAGNOSTICS_DECLARATIONS = """\
#if ENABLE_BUFFER_DIAGNOSTICS
#include "UartDiagnostics.h"

#ifndef ARDUINO_AVR_NANO_EVERY
#error The UART diagnostics overlay requires Arduino Nano Every
#endif

static_assert(SERIAL_RX_BUFFER_SIZE <= 256 && SERIAL_TX_BUFFER_SIZE <= 256,
              "UART diagnostics occupancy requires 8-bit ring indices");

void uartDiagnosticsRecordRx(volatile USART_t* module, uint8_t status,
                             uint8_t queued, bool ringDrop);
#endif

"""
DIAGNOSTICS_CORE = """\
#if ENABLE_BUFFER_DIAGNOSTICS
namespace {
volatile UartDiagnosticsSnapshot uartDiagnostics[2];

void incrementCounter(volatile uint16_t& counter)
{
    const uint16_t next = counter + 1;
    if (next != 0) counter = next;
}

__attribute__((always_inline)) inline volatile UartDiagnosticsSnapshot* uartDiagnosticsFor(volatile USART_t* module)
{
    if (module == &USART1) return &uartDiagnostics[0];
    if (module == &USART3) return &uartDiagnostics[1];
    return nullptr;
}
}

void uartDiagnosticsRecordRx(volatile USART_t* module, uint8_t status,
                             uint8_t queued, bool ringDrop)
{
    volatile UartDiagnosticsSnapshot* stats = uartDiagnosticsFor(module);
    if (!stats) return;
    if (queued > stats->rx_peak) stats->rx_peak = queued;
    if (ringDrop) incrementCounter(stats->sw);
    if (status & USART_BUFOVF_bm) incrementCounter(stats->hw);
    if (status & USART_FERR_bm) incrementCounter(stats->fe);
    if (status & USART_PERR_bm) incrementCounter(stats->pe);
}

bool uartDiagnosticsSnapshot(uint8_t instance, UartDiagnosticsSnapshot& out)
{
    if (instance != 1 && instance != 3) return false;
    const volatile UartDiagnosticsSnapshot& stats =
        instance == 1 ? uartDiagnostics[0] : uartDiagnostics[1];
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        // Copy the object representation through character lvalues. The
        // compact loop preserves volatile reads while interrupts are masked.
        const auto* source = reinterpret_cast<const volatile unsigned char*>(&stats);
        auto* destination = reinterpret_cast<unsigned char*>(&out);
        for (uint8_t count = sizeof(stats); count != 0; --count)
            *destination++ = *source++;
    }
    return true;
}

uint8_t uartDiagnosticsCoreVersion() { return 1; }
#endif

"""
RX_INSTRUMENTED = """\
#if ENABLE_BUFFER_DIAGNOSTICS
  // RXDATAL advances the receive buffer. Sample its status first.
  const uint8_t status = _hwserial_module->RXDATAH;
  const uint8_t c = _hwserial_module->RXDATAL;
  uint8_t queued = 0;
  bool ringDrop = false;
  if (!(status & USART_PERR_bm)) {
    const rx_buffer_index_t next = (_rx_buffer_head + 1) % SERIAL_RX_BUFFER_SIZE;
    const rx_buffer_index_t tail = _rx_buffer_tail;
    if (next != tail) {
      _rx_buffer[_rx_buffer_head] = c;
      _rx_buffer_head = next;
      // The indices make this numerator nonnegative. Unsigned modulo lets
      // AVR compile the power-of-two ring size to a mask.
      queued = static_cast<unsigned int>(SERIAL_RX_BUFFER_SIZE + next - tail)
             % SERIAL_RX_BUFFER_SIZE;
    } else {
      ringDrop = true;
    }
  }
  uartDiagnosticsRecordRx(_hwserial_module, status, queued, ringDrop);
  if (!(status & USART_PERR_bm) && bound != NULL) bound->write(c);
#else
"""
TX_INSTRUMENTED = """\
#if ENABLE_BUFFER_DIAGNOSTICS
    volatile UartDiagnosticsSnapshot* stats = uartDiagnosticsFor(_hwserial_module);
    if (stats) {
        // Keep head publication and observation together so the DRE handler
        // cannot consume the new byte before its occupancy has been counted.
        ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
            _tx_buffer_head = i;
            const uint8_t queued =
                static_cast<unsigned int>(SERIAL_TX_BUFFER_SIZE + i - _tx_buffer_tail)
                % SERIAL_TX_BUFFER_SIZE;
            if (queued > stats->tx_peak) stats->tx_peak = queued;
        }
    } else
#endif
    {
        _tx_buffer_head = i;
    }"""


def _replace(source: str, marker: str, replacement: str) -> str:
    if source.count(marker) != 1:
        raise ValueError(f"Expected exactly one megaAVR core overlay marker: {marker!r}")
    return source.replace(marker, replacement, 1)


def prepare_core(source_core: Path, output: Path) -> dict:
    """Write the overlay to a fresh build-only directory and return its identity."""
    source_core, output = source_core.resolve(), output.resolve()
    if output.is_relative_to(source_core):
        raise ValueError("Nano core overlay must be outside the installed core")
    source = {}
    for name, expected in SOURCE_SHA256.items():
        data = (source_core / name).read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"{source_core / name} does not match Arduino megaAVR {CORE_VERSION}")
        source[name] = data

    uart = source["UART.cpp"].decode("ascii")
    uart = _replace(uart, "void UartClass::_tx_data_empty_irq", DIAGNOSTICS_CORE + "void UartClass::_tx_data_empty_irq")
    uart = _replace(uart, TX_PUBLISH, TX_INSTRUMENTED)
    rx = source["UART_private.h"].decode("ascii")
    rx = _replace(rx, RX_SIGNATURE,
                  DIAGNOSTICS_DECLARATIONS + RX_SIGNATURE + RX_INSTRUMENTED)
    rx = _replace(rx, RX_END, "#endif\n" + RX_END)
    overlay = {"UART.cpp": uart.encode("ascii"), "UART_private.h": rx.encode("ascii"),
               "UartDiagnostics.h": HEADER.read_bytes()}

    shutil.copytree(source_core, output)
    for name, data in overlay.items():
        (output / name).write_bytes(data)
    return {"version": CORE_VERSION, "source_sha256": dict(SOURCE_SHA256),
            "overlay_sha256": {name: sha256(data).hexdigest() for name, data in overlay.items()}}
