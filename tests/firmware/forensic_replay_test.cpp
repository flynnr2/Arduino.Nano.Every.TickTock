// Run the firmware's boot dispatch, clock formatters and STS framing on a host.
#include <cassert>
#include <cstdio>
#include <cstring>

#include "ClockSource.h"
#include "RestartBreadcrumbs.h"
#include "SerialParser.h"
#include "StatusTelemetry.h"

const struct {
  uint8_t OSCCFG;
} FUSE = {0x02};

const struct {
  uint8_t MCLKCTRLA, MCLKCTRLB, MCLKSTATUS, OSC20MCALIBA, OSC20MCALIBB;
} CLKCTRL = {0x03, 0x04, 0x05, 0x06, 0x07};

const struct {
  uint8_t OSC16ERR3V, OSC16ERR5V, OSC20ERR3V, OSC20ERR5V;
  uint8_t DEVICEID0, DEVICEID1, DEVICEID2;
} SIGROW = {0xFE, 1, 0xFC, 3, 1, 2, 3};

uint8_t getLatchedResetCause() {
  return 0x08;
}

ExtClockHandoffDiagnostics getExtClockHandoffDiagnostics() {
  return {1, 0, 258, 0x13, 0x14, 0x15};
}

bool restartBreadcrumbsFormatPrevBootLine(char* out, size_t capacity) {
  const int count = snprintf(out, capacity, "PREV_BOOT,valid=0");
  return count > 0 && static_cast<size_t>(count) < capacity;
}

void emitStatusSerialDiagnostics() {
  // A call to the periodic reporter during boot must fail the empty-row check.
  std::puts("STS,PROGRESS_UPDATE,serial_diag");
}

static char sharedFormatBuf[CSV_LINE_MAX];
static uint8_t sharedFormatBufOwner = 0;

char* tryAcquireFormatBuffer(FormatBufferOwner owner) {
  if (sharedFormatBufOwner != 0) return nullptr;
  sharedFormatBufOwner = static_cast<uint8_t>(owner);
  return sharedFormatBuf;
}

void releaseFormatBuffer(FormatBufferOwner owner) {
  if (sharedFormatBufOwner == static_cast<uint8_t>(owner)) sharedFormatBufOwner = 0;
}

bool queueCSVLine(const char* line, int length, EmissionReliability) {
  assert(length > 0 && length < static_cast<int>(CSV_LINE_MAX));
  return std::fwrite(line, 1, length, stdout) == static_cast<size_t>(length);
}

#include "forensic_replay_under_test.inc"

int main(int argc, char**) {
  if (argc == 1) {
    emitStatusBootDiagnostics();
    assert(sharedFormatBufOwner == 0);
    return 0;
  }

  const auto otherOwner = FormatBufferOwner::PendulumCore;
  char* line = tryAcquireFormatBuffer(otherOwner);
  assert(line);
  std::strcpy(line, "owned by the capture producer");
  emitStatusBootDiagnostics();
  assert(sharedFormatBufOwner == static_cast<uint8_t>(otherOwner));
  assert(std::strcmp(line, "owned by the capture producer") == 0);
}
