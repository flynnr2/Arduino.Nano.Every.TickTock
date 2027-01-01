#include "BufferDiagnostics.h"
#if ENABLE_BUFFER_DIAGNOSTICS
#include "Config.h"
#include "UartDiagnostics.h"
#include "PendulumCapture.h"
#include "PeriodAssembler.h"
#include "SerialParser.h"
#include "PlatformTime.h"
#include <stdio.h>

namespace {
void appendHex(char*& out, const void* data, uint8_t size) {
  const uint8_t* bytes = static_cast<const uint8_t*>(data);
  static const char hex[] = "0123456789abcdef";
  *out++ = ',';
  while (size--) {
    const uint8_t byte = *bytes++;
    *out++ = hex[byte >> 4]; *out++ = hex[byte & 15];
  }
  *out = 0;
}
}

void bufferDiagnosticsReportAfterLoop() {
  if (!Tunables::fullDiagnostics()) return;
  static uint32_t lastReport;
  const uint32_t now = platformMillis();
  if (uint32_t(now - lastReport) < BUFFER_DIAGNOSTICS_PERIOD_MS) return;
  lastReport = now;
  UartDiagnosticsSnapshot gnss, usb;
  if (!uartDiagnosticsSnapshot(1, gnss) ||
      !uartDiagnosticsSnapshot(3, usb)) return;
  uint8_t ir, pps, trace, cmd, ubxTx, pmtkRx;
  uint16_t format, ubxRx;
  captureBufferHighWater(ir, pps, trace);
  serialBufferHighWater(cmd, format);
  referenceFrameHighWater(ubxRx, ubxTx, pmtkRx);
  constexpr auto owner = FormatBufferOwner::StatusTelemetry;
  char* line = tryAcquireFormatBuffer(owner);
  if (!line) return;
  // Version 1: decimal uptime, then fixed-width little-endian byte blocks.
  // UART blocks: sw/hw/fe/pe uint16 counters, RX/TX uint8 peaks.
  // Buffer block: ir/pps/period/trace/pps-event/ref-event/command uint8 peaks,
  // formatter and UBX RX uint16 peaks, then UBX TX/PMTK RX uint8 peaks.
  const uint8_t values[] = {ir, pps, periodBufferHighWater(), trace,
      ppsDiagnosticBufferHighWater(), referenceBufferHighWater(), cmd,
      uint8_t(format), uint8_t(format >> 8), uint8_t(ubxRx), uint8_t(ubxRx >> 8),
      ubxTx, pmtkRx};
  static_assert(sizeof(UartDiagnosticsSnapshot) == 10, "UART wire block layout");
  static_assert(sizeof("BUF,1,4294967295") + 3U + 2U*(20U+sizeof(values)) < CSV_PAYLOAD_MAX,
                "Buffer telemetry must fit at counter saturation");
  const int n = snprintf(line, CSV_PAYLOAD_MAX, "BUF,1,%lu", (unsigned long)now);
  if (n > 0) {
    char* end = line + n;
    appendHex(end, &gnss, sizeof gnss);
    appendHex(end, &usb, sizeof usb);
    appendHex(end, values, sizeof values);
    trySendStatusFromOwnedBuffer(owner, StatusCode::ProgressUpdate, line);
  }
  releaseFormatBuffer(owner);
}
#endif
