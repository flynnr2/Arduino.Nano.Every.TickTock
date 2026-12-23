// Production formatters with only transport and format-buffer ownership replaced.
#include <cassert>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>
#include "EEPROMConfig.h"
#include "SerialParser.h"
#include "ProgmemCompat.h"

static char sharedFormatBuf[CSV_LINE_MAX];
static uint8_t sharedFormatBufOwner = 0;
static std::vector<std::string> lines;
static std::vector<EmissionReliability> reliabilities;
static EepromLoadDiag loadDiag;
uint8_t validPpsCheckpoints() { return loadDiag.writeProtected ? 0 : 3; }
uint32_t ppsCheckpointHz() { return loadDiag.writeProtected ? 0 : 16000005; }

const EepromLoadDiag& getEepromLoadDiag() { return loadDiag; }

char* tryAcquireFormatBuffer(FormatBufferOwner owner) {
  assert(sharedFormatBufOwner == 0);
  sharedFormatBufOwner = static_cast<uint8_t>(owner);
  return sharedFormatBuf;
}
char* tryAcquireFormatBufferInternal(FormatBufferOwner owner, EmissionReliability) {
  return tryAcquireFormatBuffer(owner);
}
void releaseFormatBuffer(FormatBufferOwner owner) {
  assert(sharedFormatBufOwner == static_cast<uint8_t>(owner));
  sharedFormatBufOwner = 0;
}
bool queueCSVLine(const char* line, int size, EmissionReliability reliability) {
  assert(sharedFormatBufOwner != 0);
  assert(size > 0 && size < int(CSV_LINE_MAX));
  assert(line[size - 1] == '\n' && line[size] == '\0');
  lines.emplace_back(line, size);
  reliabilities.push_back(reliability);
  return true;
}

#include "capture_wire_under_test.inc"

int main() {
  emitSchemaHeader();
  emitStatusSampleConfig();
  assert(reliabilities.size() == 3);
  assert(reliabilities[0] == EmissionReliability::Required);
  assert(reliabilities[1] == EmissionReliability::BestEffort);
  assert(reliabilities[2] == EmissionReliability::Required);
  loadDiag = {'A', EepromSlotCode::Ok, EepromSlotCode::Crc, 7, UINT32_MAX, true, 6, true, false};
  emitEepromLoadStatus();
  loadDiag = {'D', EepromSlotCode::Mag, EepromSlotCode::Ncm, 7, UINT32_MAX, false, 0, false, true};
  emitEepromLoadStatus();
  printCsvHeader();
  for (size_t i = 3; i < reliabilities.size(); ++i) {
    assert(reliabilities[i] == EmissionReliability::Required);
  }
  CanonicalSwingSample swing{};
  swing.seq = UINT32_MAX;
  swing.edge0_tcb0 = UINT32_MAX - 20;
  swing.edge1_tcb0 = UINT32_MAX - 10;
  swing.edge2_tcb0 = 0;
  swing.edge3_tcb0 = 10;
  swing.edge4_tcb0 = 20;
  swing.drop_ir = UINT32_MAX;
  swing.drop_pps = UINT32_MAX;
  swing.drop_swing = UINT32_MAX;
  assert(sendCanonicalPeriodSample(swing));
  CanonicalPpsSample pps{};
  pps.seq = UINT32_MAX;
  pps.edge_tcb0 = UINT32_MAX - 100;
  pps.gps_status = HOLDOVER;
  pps.holdover_age_ms = UINT32_MAX;
  pps.cap16 = UINT16_MAX;
  pps.latency16 = UINT16_MAX;
  pps.now32 = UINT32_MAX;
  pps.drop_pps = UINT32_MAX;
  assert(sendCanonicalPpsSample(pps));
#if ENABLE_TCB_LATENCY_DIAG && ENABLE_TCB_LATENCY_TRACE_ALL
  assert(lines.back() == "CPS,4294967295,4294967195,3,4294967295,65535,65535,4294967295,4294967295\n");
#else
  assert(lines.back() == "CPS,4294967295,4294967195,3,4294967295,4294967295\n");
#endif
  assert(sharedFormatBufOwner == 0);
  for (const auto& line : lines) std::cout << line;
}
