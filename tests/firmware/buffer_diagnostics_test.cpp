#include "AdafruitGps.h"
#include "BufferDiagnostics.h"
#include "GnssController.h"

#include <cassert>

#if ENABLE_BUFFER_DIAGNOSTICS
#include "PendulumCapture.h"
#include "PeriodAssembler.h"
#include "SerialParser.h"
#include "UartDiagnostics.h"

#include <cstdio>
#include <cstring>

namespace Tunables { uint8_t verbosity = 2; }

namespace {
uint32_t now;
unsigned gnssSnapshots, usbSnapshots, acquires, sendAttempts, releases;
bool usbAvailable = true, formatAvailable = true, writerAvailable = true, formatHeld;
char buffer[CSV_PAYLOAD_MAX];
UartDiagnosticsSnapshot gnss{0x0123, 0x4567, 0x89ab, 0xcdef, 1, 2};
UartDiagnosticsSnapshot usb{65534, 65535, 0, 1, 63, 62};
}

uint32_t platformMillis() { return now; }

bool uartDiagnosticsSnapshot(uint8_t instance, UartDiagnosticsSnapshot& out) {
  if (instance == 1) {
    ++gnssSnapshots;
    out = gnss;
    return true;
  }
  assert(instance == 3);
  ++usbSnapshots;
  if (!usbAvailable) return false;
  out = usb;
  return true;
}

void captureBufferHighWater(uint8_t& ir, uint8_t& pps, uint8_t& trace) {
  ir = 31;
  pps = 6;
  trace = 15;
}

void serialBufferHighWater(uint8_t& command, uint16_t& format) {
  command = 63;
  format = 384;
}

void referenceFrameHighWater(uint16_t& ubxRx, uint8_t& ubxTx, uint8_t& pmtkRx) {
  ubxRx = 321;
  ubxTx = 64;
  pmtkRx = 127;
}

uint8_t periodBufferHighWater() { return 7; }
uint8_t ppsDiagnosticBufferHighWater() { return 3; }
uint8_t referenceBufferHighWater() { return 2; }

char* tryAcquireFormatBuffer(FormatBufferOwner owner) {
  assert(owner == FormatBufferOwner::StatusTelemetry && !formatHeld);
  ++acquires;
  formatHeld = formatAvailable;
  return formatHeld ? buffer : nullptr;
}

bool trySendStatusFromOwnedBuffer(FormatBufferOwner owner, StatusCode code, char* payload) {
  assert(owner == FormatBufferOwner::StatusTelemetry && formatHeld);
  assert(code == StatusCode::ProgressUpdate && payload == buffer);
  assert(std::strlen(payload) < CSV_PAYLOAD_MAX);
  ++sendAttempts;
  if (writerAvailable) std::printf("STS,PROGRESS_UPDATE,%s\n", payload);
  return writerAvailable;
}

void releaseFormatBuffer(FormatBufferOwner owner) {
  assert(owner == FormatBufferOwner::StatusTelemetry && formatHeld);
  formatHeld = false;
  ++releases;
}

namespace {
constexpr uint32_t period = BUFFER_DIAGNOSTICS_PERIOD_MS;
static_assert(period == 10000UL, "Expected the production BUF report period");

void reportAt(uint32_t time) {
  now = time;
  bufferDiagnosticsReportAfterLoop();
}

void testReporter() {
  reportAt(period - 1);
  assert(gnssSnapshots == 0 && usbSnapshots == 0 && acquires == 0);
  reportAt(period);
  assert(gnssSnapshots == 1 && usbSnapshots == 1 && acquires == 1 && sendAttempts == 1 && releases == 1);

  // Failed reports leave no partial diagnostic and do not force retries.
  usbAvailable = false;
  reportAt(2 * period);
  usbAvailable = true;
  reportAt(2 * period + 1);
  assert(gnssSnapshots == 2 && usbSnapshots == 2 && acquires == 1);

  formatAvailable = false;
  reportAt(3 * period);
  formatAvailable = true;
  reportAt(3 * period + 1);
  assert(acquires == 2 && sendAttempts == 1 && releases == 1);

  writerAvailable = false;
  reportAt(4 * period);
  writerAvailable = true;
  reportAt(4 * period + 1);
  assert(acquires == 3 && sendAttempts == 2 && releases == 2);
  reportAt(5 * period);
  assert(acquires == 4 && sendAttempts == 3 && releases == 3);

  gnss = {65535, 65535, 65535, 65535, 63, 63};
  usb = gnss;
  reportAt(UINT32_MAX);
  reportAt(period - 2);
  assert(acquires == 5 && sendAttempts == 4 && releases == 4);
  reportAt(period - 1);
  assert(acquires == 6 && sendAttempts == 5 && releases == 5 && !formatHeld);

  Tunables::verbosity = 1;
  reportAt(2 * period - 1);
  Tunables::verbosity = 0;
  reportAt(3 * period - 1);
  assert(acquires == 6 && sendAttempts == 5 && releases == 5);
}
}
#endif

namespace {
void beginUbxPayload(GnssController& gps, uint16_t length, uint32_t time) {
  const uint8_t header[] = {0xb5, 0x62, 0x01, 0x07, uint8_t(length), uint8_t(length >> 8)};
  for (const auto byte : header) gps.ingest(byte, time);
}

void testFramePeaks() {
  const GnssSettings ubxSettings{1, 0, 600, 500, 0, 0, 0};
  GnssController ubx;
  assert(ubx.rxHighWater() == 0 && ubx.txHighWater() == 0);
  ubx.begin(ubxSettings, 0);
  uint8_t byte;
  unsigned sent = 0;
  while (ubx.takeTxByte(byte)) ++sent;
  assert(sent == 8);
  beginUbxPayload(ubx, 384, 1);
  for (unsigned index = 0; index < 384; ++index) ubx.ingest(0, 2);
  ubx.service(253); // Timeout before checksum, to abandon this partial frame.
  beginUbxPayload(ubx, 385, 254); // Oversize payload must be rejected without writing.
  ubx.ingest(0, 254);
  ubx.begin({0, 0, 600, 500, 0, 0, 0}, 255);
  assert(!ubx.hasTx());

  const GnssSettings pmtkSettings{5, 0, 600, 500, 0, 0, 0};
  AdafruitGps pmtk;
  assert(pmtk.rxHighWater() == 0);
  pmtk.begin(pmtkSettings, 0);
  pmtk.ingest('$', 2);
  for (unsigned index = 0; index < 128; ++index) pmtk.ingest('A', 2);
  pmtk.begin(pmtkSettings, 255);
#if ENABLE_BUFFER_DIAGNOSTICS
  assert(ubx.rxHighWater() == 384 && ubx.txHighWater() == sent);
  assert(pmtk.rxHighWater() == 127);
#else
  assert(ubx.rxHighWater() == 0 && ubx.txHighWater() == 0 && pmtk.rxHighWater() == 0);
#endif
}
}

int main() {
  testFramePeaks();
#if ENABLE_BUFFER_DIAGNOSTICS
  testReporter();
#else
  // Do not define any formatter, clock or UART callbacks in this build.
  bufferDiagnosticsReportAfterLoop();
#endif
}
