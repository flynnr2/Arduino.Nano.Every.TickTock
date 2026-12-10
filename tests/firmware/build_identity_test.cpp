// Execute real firmware formatters and replay orchestration; replace hardware only.
#include <cassert>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>
#include "SerialParser.h"
#include "StsHeader.h"

static char sharedFormatBuf[CSV_LINE_MAX];
static uint8_t sharedFormatBufOwner = 0;
static bool bufferAvailable = true;
static bool startup_output_ready = true;
static bool metadata_reemit_pending = false;
static std::vector<std::string> events;
static std::vector<std::string> lines;
static unsigned releases = 0;

char* tryAcquireFormatBuffer(FormatBufferOwner owner) {
  if (!bufferAvailable) return nullptr;
  assert(sharedFormatBufOwner == 0);
  sharedFormatBufOwner = static_cast<uint8_t>(owner);
  return sharedFormatBuf;
}
void releaseFormatBuffer(FormatBufferOwner owner) {
  assert(sharedFormatBufOwner == static_cast<uint8_t>(owner));
  sharedFormatBufOwner = 0;
  ++releases;
}
bool queueCSVLine(const char* line, int size, EmissionReliability reliability) {
  assert(reliability == EmissionReliability::Required);
  assert(sharedFormatBufOwner == static_cast<uint8_t>(FormatBufferOwner::StatusTelemetry));
  assert(size > 0 && size < static_cast<int>(CSV_LINE_MAX));
  assert(line[size - 1] == '\n' && line[size] == '\0');
  lines.emplace_back(line, size);
  events.emplace_back("identity");
  return true;
}
void emitSchemaHeader() { events.emplace_back("schema"); }
void emitStatusSampleConfig() { events.emplace_back("cfg"); }
void emitStatusBootDiagnostics() { events.emplace_back("diagnostics"); }
void emitResetCause() { events.emplace_back("reset"); }
void emitEepromLoadStatus() { events.emplace_back("eeprom"); }
void printCsvHeader() { events.emplace_back("sch"); }

#include "build_identity_under_test.inc"

int main() {
  emitStatusBootHeaders();
  assert((events == std::vector<std::string>{"identity", "schema", "cfg", "diagnostics"}));
  events.clear();
  emitStatusProtocolReplayRequired();
  assert((events == std::vector<std::string>{"identity", "schema", "cfg"}));
  events.clear();
  emitStartupNow();
  assert((events == std::vector<std::string>{"reset", "identity", "schema", "cfg",
                                           "diagnostics", "eeprom", "sch"}));
  assert(releases == 3 && sharedFormatBufOwner == 0 && lines.size() == 3);
  events.clear();
  emitMetadataNow();
  assert((events == std::vector<std::string>{"cfg", "sch"}));
  assert(lines.size() == 3 && releases == 3);
  events.clear();
  startup_output_ready = false;
  emitStartupNow();
  assert(metadata_reemit_pending && events.empty() && lines.size() == 3);
  bufferAvailable = false;
  emitBuildIdentity();
  assert(lines.size() == 3 && releases == 3 && sharedFormatBufOwner == 0);
  for (const auto& line : lines) std::cout << line;
}
