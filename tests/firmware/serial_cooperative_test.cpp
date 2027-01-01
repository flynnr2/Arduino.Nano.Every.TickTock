#include <cassert>
#include <algorithm>
#include <deque>
#include <string>
#include <vector>
#include <iostream>
#include <util/atomic.h>
#include "SerialParser.h"
#include "StringCase.h"
#include "PendulumCommands.h"
#include "ProgmemCompat.h"
#include "DiagnosticEventQueue.h"
#include "TunableRegistry.h"

FakeSerial Serial;
static uint64_t wallUs = 0, nextTxUs = 0, nextRxUs = 1042;
static std::deque<uint8_t> tx;
static std::string accepted, wire, commands;
static size_t commandPos = 0;
static unsigned rxQueued = 0, rxDropped = 0, rxDrained = 0, rxPumpCalls = 0;
static unsigned writeCalls = 0;
static unsigned coreMicrosCalls = 0;
static size_t shortLimit = 63;
static int rejectAfter = -1;
static bool rejectMarker = false, rejectNewline = false;
static bool stalled = false, pumpEnabled = true, attemptReentry = false;
static std::vector<std::string> actions;

static void advance(unsigned us) {
  wallUs += us;
  while (!tx.empty() && nextTxUs <= wallUs) {
    wire += char(tx.front());
    tx.pop_front();
    nextTxUs += 87; // 115200 baud, 8N1 rounded up.
  }
  while (nextRxUs <= wallUs) {
    if (rxQueued < 63) ++rxQueued;
    else ++rxDropped;
    nextRxUs += 1042; // 9600 baud, 8N1 rounded up.
  }
}
uint32_t micros() { ++coreMicrosCalls; return 0; } // Disabled production TCB3.
uint32_t platformMicros() { advance(10); return uint32_t(wallUs); }
int FakeSerial::available() { return int(commands.size() - commandPos); }
int FakeSerial::read() { assert(commandPos < commands.size()); return commands[commandPos++]; }
int FakeSerial::availableForWrite() { return stalled ? 0 : int(63 - tx.size()); }
size_t FakeSerial::write(const uint8_t* buf, size_t len) {
  ++writeCalls;
  assert(len <= size_t(availableForWrite())); // Never enter a blocking core write.
  size_t n = 0;
  while (n < std::min(len, shortLimit)) {
    const uint8_t byte = buf[n];
    const bool payloadByte = byte != 0xff && byte != '\n';
    if ((byte == 0xff && rejectMarker) || (byte == '\n' && rejectNewline) ||
        (payloadByte && rejectAfter >= 0 && accepted.size() + n >= size_t(rejectAfter))) break;
    ++n;
  }
  if (tx.empty()) nextTxUs = wallUs + 87;
  for (size_t i = 0; i < n; ++i) tx.push_back(buf[i]);
  accepted.append(reinterpret_cast<const char*>(buf), n);
  return n;
}
void referenceDrainRx() {
  ++rxPumpCalls;
  advance(2);
  if (pumpEnabled) {
    unsigned n = std::min(32U, rxQueued);
    rxQueued -= n;
    rxDrained += n;
  }
  if (attemptReentry) {
    attemptReentry = false;
    assert(!queueCSVLine("nested", 6, EmissionReliability::Required));
  }
}
void noteSerialCommandActivity() { actions.push_back("activity"); }
void handleGetCommand(const char* arg) { actions.push_back(std::string("get:") + (arg ? arg : "")); }
void handleSetCommand(const char* name, const char* val) {
  actions.push_back(std::string("set:") + (name ? name : "") + ":" + (val ? val : ""));
}
void handleResetCommand(const char* arg) { actions.push_back(std::string("reset:") + (arg ? arg : "")); }
void handleRepairCommand(const char* arg) { actions.push_back(std::string("repair:") + (arg ? arg : "")); }
void referenceBegin() { actions.push_back("reference:restart"); }
void emitReferenceStatus() { actions.push_back("reference:status"); }
void emitMetadataNow() { actions.push_back("meta"); }
void noteExplicitStartupReplayRequest() { actions.push_back("startup-request"); }
void emitStartupNow() { actions.push_back("startup"); }

#include "serial_under_test.inc"

static void resetTransport() {
  tx.clear(); accepted.clear(); wire.clear();
  wallUs = 0; nextTxUs = 0; nextRxUs = 1042;
  rxQueued = rxDropped = rxDrained = rxPumpCalls = writeCalls = 0;
  shortLimit = 63; rejectAfter = -1; stalled = false; pumpEnabled = true;
  attemptReentry = rejectMarker = rejectNewline = false;
}
static void commandInput(const std::string& text) {
  commands = text; commandPos = 0; actions.clear(); accepted.clear();
}
static void runCommands() {
  while (Serial.available()) {
    size_t before = commandPos;
    processSerialCommands();
    assert(commandPos > before && commandPos - before <= 32);
  }
}

int main() {
  // A bounded history preserves original snapshots through failed sends,
  // reports overflow, and resumes FIFO order across ring wrap.
  DiagnosticEventQueue<uint32_t, 3> events;
  assert(!events.front());
  assert(events.push(10) && events.push(11) && events.push(12));
  assert(!events.push(13) && events.lost() == 1 && *events.front() == 10);
  events.pop();
  assert(events.push(14));
  for (uint32_t expectedEvent : {11U, 12U, 14U}) {
    assert(*events.front() == expectedEvent);
    events.pop();
  }
  events.pop();
  assert(!events.front() && events.lost() == 1);

  // Only successful full-frame UART acceptance permits a producer to pop its
  // snapshot. Wrong ownership, zero capacity and partial writes remain false.
  resetTransport();
  char* status = tryAcquireFormatBuffer(FormatBufferOwner::PendulumCore);
  assert(status);
  strcpy(status, "PPS_EVT,v=1,seq=1");
  assert(!trySendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry, StatusCode::ProgressUpdate, status));
  stalled = true;
  assert(!trySendStatusFromOwnedBuffer(FormatBufferOwner::PendulumCore, StatusCode::ProgressUpdate, status));
  assert(wallUs < 1000);
  stalled = false;
  strcpy(status, "PPS_EVT,v=1,seq=1");
  assert(trySendStatusFromOwnedBuffer(FormatBufferOwner::PendulumCore, StatusCode::ProgressUpdate, status));
  assert(accepted == "STS,PROGRESS_UPDATE,PPS_EVT,v=1,seq=1\n");
  resetTransport(); rejectAfter = 7;
  strcpy(status, "REF_EVT,v=1,seq=2");
  assert(!trySendStatusFromOwnedBuffer(FormatBufferOwner::PendulumCore, StatusCode::ProgressUpdate, status));
  assert(accepted == "STS,PRO\xff\n");
  rejectAfter = -1;
  strcpy(status, "REF_EVT,v=1,seq=2");
  assert(trySendStatusFromOwnedBuffer(FormatBufferOwner::PendulumCore, StatusCode::ProgressUpdate, status));
  assert(accepted == "STS,PRO\xff\nSTS,PROGRESS_UPDATE,REF_EVT,v=1,seq=2\n");
  releaseFormatBuffer(FormatBufferOwner::PendulumCore);

  // An empty STS has no comma after its status code. At the payload limit,
  // accept a complete row with the longest code and reject a longer payload.
  resetTransport();
  sendStatus(StatusCode::Ok, nullptr, EmissionReliability::Required);
  assert(accepted == "STS,OK\n");
  const std::string maxPayload(CSV_PAYLOAD_MAX - 1U, 'x');
  sendStatus(StatusCode::UnknownCommand, maxPayload.c_str(), EmissionReliability::Required);
  const std::string statusFrames = "STS,OK\nSTS,UNKNOWN_COMMAND," + maxPayload + "\n";
  assert(accepted == statusFrames);
  sendStatus(StatusCode::UnknownCommand, (maxPayload + "x").c_str(), EmissionReliability::Required);
  assert(accepted == statusFrames);

  // A synchronous >1KB burst exceeds the 63-byte GNSS ring's wire-time
  // capacity. All required bytes survive while the narrow pump drains RX.
  resetTransport();
  rxQueued = 50;
  const std::string row = "STS,OK," + std::string(340, 'x');
  std::string expected;
  uint32_t partialBefore = serialPartialWrites();
  for (unsigned i = 0; i < 4; ++i) {
    assert(queueCSVLine(row.data(), row.size(), EmissionReliability::Required));
    expected += row + "\n";
  }
  assert(wallUs > 100000 && accepted == expected);
  assert(rxDropped == 0 && rxDrained > 100 && rxPumpCalls > 100);
  assert(serialPartialWrites() == partialBefore);
  advance(10000);
  assert(wire == expected); // Exact bytes, including one newline per line.

  // The model catches starvation even when the driver ultimately writes
  // every output byte successfully.
  resetTransport(); pumpEnabled = false;
  for (unsigned i = 0; i < 4; ++i) assert(queueCSVLine(row.data(), row.size(), EmissionReliability::Required));
  assert(rxDropped > 0);

  // Schemas and widest canonical rows exceed one UART ring. Preserve their
  // complete wire contract under normal pacing (also for best effort).
  resetTransport();
  printCsvHeader();
  expected = std::string("SCH,CSW,") + CANONICAL_SWING_SCHEMA_ID + "," + CANONICAL_SWING_SCHEMA + "\n" +
             "SCH,CPS," + EMITTED_PPS_SCHEMA_ID + "," + EMITTED_PPS_SCHEMA + "\n";
  CanonicalSwingSample swing{};
  swing.seq = swing.edge0_tcb0 = swing.edge1_tcb0 = swing.edge2_tcb0 = swing.edge3_tcb0 =
      swing.edge4_tcb0 = swing.drop_ir = swing.drop_pps = swing.drop_swing = UINT32_MAX;
  assert(sendCanonicalPeriodSample(swing));
  expected += "CSW,4294967295,4294967295,4294967295,4294967295,4294967295,4294967295,4294967295,4294967295,4294967295\n";
  CanonicalPpsSample pps{};
  pps.seq = pps.edge_tcb0 = pps.holdover_age_ms = pps.now32 = pps.drop_pps = UINT32_MAX;
  pps.gps_status = HOLDOVER; pps.cap16 = pps.latency16 = UINT16_MAX;
  assert(sendCanonicalPpsSample(pps));
  expected += "CPS,4294967295,4294967295," + std::to_string(unsigned(HOLDOVER)) + ",4294967295,";
#if CPS_HAS_CAPTURE_DIAGNOSTICS
  expected += "65535,65535,4294967295,";
#endif
  expected += "4294967295\n";
  assert(accepted == expected && rxDropped == 0);

  // Genuine short driver writes complete, and failed tails are fenced before
  // retry so a recovered canonical record starts on a fresh line.
  resetTransport(); shortLimit = 3;
  partialBefore = serialPartialWrites();
  uint32_t completedBefore = serialPartialWriteCompletions();
  assert(queueCSVLine("abcdefghij", 10, EmissionReliability::Required));
  assert(accepted == "abcdefghij\n");
  assert(serialPartialWrites() == partialBefore + 1);
  assert(serialPartialWriteCompletions() == completedBefore + 1);
  resetTransport(); rejectAfter = 5;
  uint32_t fencedBefore = serialPartialWriteFences(), dropsBefore = serialRequiredDrops();
  assert(!queueCSVLine("abcdefghij", 10, EmissionReliability::Required));
  assert(accepted == "abcde\xff\n" && wallUs < 3000);
  assert(serialPartialWriteFences() == fencedBefore + 1 && serialRequiredDrops() == dropsBefore + 1);
  rejectAfter = -1;
  assert(queueCSVLine("CPS,1", 5, EmissionReliability::Required));
  assert(accepted == "abcde\xff\nCPS,1\n");

  // The prefix would parse as a CSW with a smaller last counter if followed
  // by a bare newline. Hold every writer until the marker and newline land.
  const std::string csw =
      "CSW,4294967295,4294967295,4294967295,4294967295,4294967295,4294967295,4294967295,4294967295,4294967295";
  resetTransport(); rejectAfter = csw.size() - 4; rejectMarker = true;
  fencedBefore = serialPartialWriteFences();
  assert(!sendCanonicalPeriodSample(swing));
  const std::string prefix = csw.substr(0, rejectAfter);
  assert(accepted == prefix && serialPartialWriteFences() == fencedBefore);
  rejectAfter = -1;
  assert(!queueCSVLine("CPS,1", 5, EmissionReliability::Required));
  assert(accepted == prefix && serialPartialWriteFences() == fencedBefore);
  rejectMarker = false;
  rejectNewline = true;
  handleHelp(nullptr);
  assert(accepted == prefix + "\xff" && serialPartialWriteFences() == fencedBefore);
  assert(!sendCanonicalPeriodSample(swing));
  assert(accepted == prefix + "\xff" && serialPartialWriteFences() == fencedBefore);
  rejectNewline = false;
  assert(sendCanonicalPeriodSample(swing));
  assert(accepted == prefix + "\xff\n" + csw + "\n");
  assert(serialPartialWriteFences() == fencedBefore + 1);
  advance(10000);
  assert(wire == accepted);

  // Even a complete payload needs the original LF to count as delivered.
  resetTransport(); rejectNewline = true;
  assert(!sendCanonicalPeriodSample(swing));
  assert(accepted == csw + "\xff");
  rejectNewline = false;
  assert(sendCanonicalPeriodSample(swing));
  assert(accepted == csw + "\xff\n" + csw + "\n");

  resetTransport(); rejectNewline = true;
  assert(!queueCSVLine("CPS,1", 5, EmissionReliability::Required));
  assert(accepted == "CPS,1\xff");
  rejectNewline = false;
  assert(queueCSVLine("CPS,1", 5, EmissionReliability::Required));
  assert(accepted == "CPS,1\xff\nCPS,1\n");

  // Zero capacity never calls even the initial payload or fence write. Timeout
  // arithmetic also remains bounded across capture-clock microsecond wrap,
  // while the disabled Arduino timebase stays frozen.
  resetTransport(); stalled = true; wallUs = UINT32_MAX - 200;
  nextRxUs = wallUs + 1042;
  uint64_t start = wallUs;
  fencedBefore = serialPartialWriteFences();
  assert(!queueCSVLine("CPS,1", 5, EmissionReliability::Required));
  assert(writeCalls == 0 && wallUs - start >= 1500 && wallUs - start < 1600);
  assert(serialPartialWriteFences() == fencedBefore);
  stalled = false;
  assert(queueCSVLine("CPS,1", 5, EmissionReliability::Required));

  resetTransport(); attemptReentry = true;
  uint32_t reentryBefore = serialTxReentryDrops();
  assert(queueCSVLine("outer", 5, EmissionReliability::Required));
  assert(accepted == "outer\n" && serialTxReentryDrops() == reentryBefore + 1);

  // Run the production help formatter and registry long enough that an
  // unserviced receiver would overflow during the response.
  resetTransport(); rxQueued = 50;
  Tunables::fixedXcm = -700000000L;
  commandInput("help TuNaBlEs\n");
  runCommands();
  assert(accepted.find("opticalBlockedHigh = 1; see firmware settings guide\r\n") == 0);
  assert(accepted.find("fixedXcm = -700000000; see firmware settings guide\r\n") != std::string::npos);
  assert(accepted.find("ppsMetrologyGraceMs = 120000; read-only (retired)\r\n") != std::string::npos);
  assert(accepted.find("verbosity = 2; 0 quiet, 1 normal, 2 full\r\n") != std::string::npos);
  assert(size_t(std::count(accepted.begin(), accepted.end(), '\n')) == tunableRegistryCount());
  assert(wallUs > 60000 && rxDropped == 0 && rxDrained > 100);
  advance(10000);
  assert(wire == accepted);

  // One completed line per invocation, plus 32-byte cap for partial, CR-only,
  // or overflowing input. Parser state survives the foreground boundary.
  resetTransport(); commandInput("get a\nget b\n");
  processSerialCommands();
  assert(commandPos == 6 && actions == std::vector<std::string>({"activity", "get:a"}));
  runCommands(); assert(actions.back() == "get:b");
  commandInput("get " + std::string(55, 'a') + "\r\n");
  processSerialCommands(); assert(commandPos == 32 && actions.empty());
  runCommands(); assert(actions.back() == "get:" + std::string(55, 'a'));
  commandInput(std::string(80, '\r') + "help\n");
  runCommands();
  const std::string usage =
      "help [command|tunables]\nget <param>\nset <param> <value>\nreset defaults\n"
      "repair eeprom\nemit meta|startup\nreference status|restart\r\n";
  assert(actions == std::vector<std::string>({"activity"}));
  assert(accepted == usage);
  commandInput("? MISSING\n");
  runCommands();
  assert(accepted == "No such command: MISSING\r\n" + usage);
  commandInput("help ReFeReNcE\n");
  runCommands();
  assert(accepted == usage);
  commandInput(std::string(90, 'x') + "\nget recovered\n");
  runCommands(); assert(accepted.find("command too long") != std::string::npos);
  assert(actions == std::vector<std::string>({"activity", "get:recovered"}));
  commandInput("get a extra\nset a b extra\nreference status extra\nemit startup extra\nhelp one two\n");
  runCommands();
  assert(actions == std::vector<std::string>(5, "activity"));
  commandInput("get verbosity\nset verbosity 0\nset verbosity 0 extra\n");
  runCommands();
#if CLI_ALLOW_MUTATIONS
  assert(actions == std::vector<std::string>({"activity", "get:verbosity", "activity",
                                               "set:verbosity:0", "activity"}));
  assert(accepted.find("set requires exactly <param> <value>") != std::string::npos);
  commandInput("reset defaults extra\nrepair eeprom extra\nreference restart extra\n");
  runCommands();
  assert(actions == std::vector<std::string>(3, "activity"));
  commandInput("reset defaults\nrepair eeprom\nreference restart\n");
  runCommands();
  assert(actions == std::vector<std::string>({"activity", "reset:defaults", "activity",
                                               "repair:eeprom", "activity", "reference:restart"}));
#else
  assert(actions == std::vector<std::string>({"activity", "get:verbosity", "activity", "activity"}));
  assert(accepted.find("set disabled by build policy") != std::string::npos);
#endif
  commandInput("reference\nemit\nemit MeTa\n");
  runCommands();
  assert(actions == std::vector<std::string>({"activity", "activity", "activity", "meta"}));
  assert(accepted.find("reference requires status or restart") != std::string::npos);
  assert(accepted.find("emit requires subcommand") != std::string::npos);
  commandInput("get a\r\n\nreference status\nset a b\nemit startup\n");
  runCommands();
  assert(std::find(actions.begin(), actions.end(), "get:a") != actions.end());
  assert(std::find(actions.begin(), actions.end(), "reference:status") != actions.end());
  assert((std::find(actions.begin(), actions.end(), "set:a:b") != actions.end()) == bool(CLI_ALLOW_MUTATIONS));
  assert(actions.back() == "startup");
  assert(coreMicrosCalls == 0);
  std::cout << "cooperative serial transport and command budgets passed\n";
}
