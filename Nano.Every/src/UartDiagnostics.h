#pragma once

#include <stdint.h>

// Per-boot software drops, hardware overflow flag observations, framing
// errors and parity errors saturate at UINT16_MAX. Peaks count bytes queued
// in the software rings, including the byte most recently queued.
struct UartDiagnosticsSnapshot {
    uint16_t sw, hw, fe, pe;
    uint8_t rx_peak, tx_peak;
};

// USART1 is GNSS and USART3 is the USB bridge on Nano Every.
// A snapshot is atomic and returns false for other USART numbers.
bool uartDiagnosticsSnapshot(uint8_t instance, UartDiagnosticsSnapshot& out);
uint8_t uartDiagnosticsCoreVersion();
