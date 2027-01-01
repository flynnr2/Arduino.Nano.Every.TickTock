#include "StackCanary.h"

#if ENABLE_STACK_CANARY_STS
#include <avr/io.h>
#include <stdint.h>
#include <stdio.h>
#include <util/atomic.h>

#include "PlatformTime.h"
#include "SerialParser.h"

extern char __heap_start;
extern void* __brkval;

namespace StackCanary {
namespace {
constexpr uint16_t stackGuardBytes = 32U;
uintptr_t paintBegin;
uintptr_t paintEnd;
uint16_t minimumUntouched;
uint32_t lastReportMs;
bool heapMoved;

uintptr_t heapTop() {
  return reinterpret_cast<uintptr_t>(__brkval ? __brkval : &__heap_start);
}

__attribute__((always_inline)) inline uint8_t marker(uintptr_t address) {
  return (address & 1U) ? 0xA5U : 0x5AU;
}
}

__attribute__((noinline)) void paintBeforeSetup() {
  paintBegin = heapTop();
  paintEnd = paintBegin;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    // Keep the SP snapshot and paint in one frame with interrupts masked.
    const uintptr_t stack = SP;
    if (stack > paintBegin && stack - paintBegin > stackGuardBytes) {
      paintEnd = stack - stackGuardBytes;
      for (uintptr_t address = paintBegin; address < paintEnd; ++address)
        *reinterpret_cast<volatile uint8_t*>(address) = marker(address);
    }
  }
  minimumUntouched = paintEnd - paintBegin;
}

__attribute__((noinline)) void reportAfterLoop() {
  const uint32_t now = platformMillis();
  if (now - lastReportMs < STACK_CANARY_REPORT_PERIOD_MS) return;
  lastReportMs = now;

  heapMoved |= heapTop() != paintBegin;
  uintptr_t cursor = paintBegin;
  const uintptr_t scanEnd = paintBegin + minimumUntouched;
  // Keep interrupts enabled. Writes behind this scan remain visible later.
  while (cursor < scanEnd &&
         *reinterpret_cast<volatile const uint8_t*>(cursor) == marker(cursor))
    ++cursor;
  minimumUntouched = cursor - paintBegin;
  if (!Tunables::fullDiagnostics()) return;

  constexpr auto owner = FormatBufferOwner::StatusTelemetry;
  char* line = tryAcquireFormatBuffer(owner);
  if (!line) return;
  const int length = snprintf(line, CSV_PAYLOAD_MAX,
      "stack_canary,v=1,ms=%lu,painted_bytes=%u,untouched_min_bytes=%u,heap_moved=%u",
      static_cast<unsigned long>(now), static_cast<unsigned int>(paintEnd - paintBegin),
      static_cast<unsigned int>(minimumUntouched), static_cast<unsigned int>(heapMoved));
  if (length > 0 && length < static_cast<int>(CSV_PAYLOAD_MAX))
    trySendStatusFromOwnedBuffer(owner, StatusCode::ProgressUpdate, line);
  releaseFormatBuffer(owner);
}
}
#endif
