#pragma once

#include <Arduino.h>
#include "Config.h"
#include "PendulumProtocol.h"

// Select the Nano's emitted layout without changing the shared v1 contract.
#if CPS_HAS_CAPTURE_DIAGNOSTICS
static constexpr auto& EMITTED_PPS_SCHEMA_ID = CANONICAL_PPS_SCHEMA_ID;
static const auto& EMITTED_PPS_SCHEMA = CANONICAL_PPS_SCHEMA;
#else
static constexpr char EMITTED_PPS_SCHEMA_ID[] = "canonical_pps_v2";
static const char EMITTED_PPS_SCHEMA[] PROGMEM =
    "seq,edge_tcb0,gps_status,holdover_age_ms,drop_pps";
#endif

// STS/log sizing strategy:
// - Keep CSV_LINE_MAX modest for RAM and serial throughput.
// - Size STS message bodies against CSV_PAYLOAD_MAX so the current status and
//   progress records still fit once the STS prefix and line ending are added.
constexpr size_t   CSV_LINE_MAX       = 384;     // hard cap for a fully emitted CSV line (including STS wrapper)
constexpr size_t   CSV_STS_WRAP_MAX   = 32;      // reserved room for "STS,<code>," + terminator/newline
constexpr size_t   CSV_PAYLOAD_MAX    = CSV_LINE_MAX - CSV_STS_WRAP_MAX;
constexpr size_t   CSV_STS_STATUS_TOKEN_MAX = 15;  // longest statusCodeToStr(...) token (e.g. "UNKNOWN_COMMAND")
constexpr size_t   CSV_STS_WRAP_WORST_CASE =
    (sizeof(TAG_STS) - 1) +     // "STS"
    1 +                         // comma between tag and status code
    CSV_STS_STATUS_TOKEN_MAX +  // status code token
    1 +                         // comma before message text payload
    1 +                         // trailing '\n' from status framing
    1;                          // terminating '\0' in line buffer
static_assert(CSV_LINE_MAX >= sizeof(TAG_SCH) + sizeof(TAG_CSW) +
                  sizeof(CANONICAL_SWING_SCHEMA_ID) + sizeof(CANONICAL_SWING_SCHEMA) + 1U,
              "CSV_LINE_MAX must fit the period-record SCH declaration");
static_assert(CSV_LINE_MAX >= sizeof(TAG_SCH) + sizeof(TAG_CPS) +
                  sizeof(EMITTED_PPS_SCHEMA_ID) + sizeof(EMITTED_PPS_SCHEMA) + 1U,
              "CSV_LINE_MAX must fit the PPS SCH declaration");
static_assert(CSV_STS_WRAP_MAX >= CSV_STS_WRAP_WORST_CASE,
              "CSV_STS_WRAP_MAX is too small for worst-case STS wrapper length");
static_assert(CSV_PAYLOAD_MAX > 0, "CSV_PAYLOAD_MAX must leave room for STS wrapper");


#ifndef DATA_SERIAL
#define DATA_SERIAL Serial
#endif

#ifndef CMD_SERIAL
#define CMD_SERIAL Serial
#endif

void serialBufferHighWater(uint8_t& commandChars, uint16_t& formatBytes);

enum class FormatBufferOwner : uint8_t {
  SerialParser = 1,
  StatusTelemetry = 2,
  PendulumCore = 3,
};

enum class EmissionReliability : uint8_t {
  BestEffort = 0,
  Required = 1,
};

char* tryAcquireFormatBuffer(FormatBufferOwner owner);
void releaseFormatBuffer(FormatBufferOwner owner);
void sendStatusFromOwnedBuffer(FormatBufferOwner owner, StatusCode code, char* textBuf,
                               EmissionReliability reliability = EmissionReliability::BestEffort);
// Report full UART acceptance so diagnostic producers can retain and retry a
// snapshot. This is not a host acknowledgement. Framing modifies the buffer;
// callers must format it afresh before retrying.
bool trySendStatusFromOwnedBuffer(FormatBufferOwner owner, StatusCode code, char* textBuf);

void processSerialCommands();
// queueCSVLine() is foreground-only (main loop/task context) and is not ISR-safe.
// Reentry is only supported within foreground callers; ISR callers must defer work.
bool queueCSVLine(const char* buf, int len,
                  EmissionReliability reliability = EmissionReliability::BestEffort);
bool queueCommandLine(const char* buf, int len);
bool sendCanonicalPeriodSample(const CanonicalSwingSample& s);
bool sendCanonicalPpsSample(const CanonicalPpsSample& s);
void sendStatus(StatusCode code, const char* text,
                EmissionReliability reliability = EmissionReliability::BestEffort);
void printCsvHeader();
void handleHelp(const char* arg1);          // arg1 may be nullptr

// Lightweight serial/formatter diagnostics (atomic-safe uint32_t snapshots).
uint32_t serialFormatAcquireFailures();
uint32_t serialRequiredFormatAcquireFailures();
uint32_t serialQueueRejectsInvalidArgs();
uint32_t serialTxReentryDrops();
uint32_t serialRequiredDrops();
uint32_t serialPartialWrites();
uint32_t serialPartialWriteCompletions();
uint32_t serialPartialWriteFences();
