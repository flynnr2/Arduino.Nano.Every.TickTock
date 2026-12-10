#include "Config.h"

#include <Arduino.h>
#include <util/atomic.h>
#include <string.h>
#include <stdlib.h>

#include "StringCase.h"
#include "PendulumCommands.h"
#include "PendulumProtocol.h"
#include "ProgmemCompat.h"
#include "SerialParser.h"
#include "PendulumCore.h"
#include "TunableCommands.h"
#include "SerialHelp.h"
#include "TimingReference.h"
#include "PlatformTime.h"

constexpr size_t CMD_BUFFER_SIZE = 64;      // serial command buffer length
// Buffer for accumulating one incoming command line.
static char cmdBuf[CMD_BUFFER_SIZE];
static uint8_t cmdIdx = 0;
#if ENABLE_BUFFER_DIAGNOSTICS
static uint8_t commandPeak;
static uint16_t formatPeak;
#endif
static bool cmdOverflowed = false;
// Central non-ISR formatting scratch buffer ownership:
// - SerialParser main loop formatter: owner id 1 (SerialParser)
// - Boot/status telemetry formatter: owner id 2 (StatusTelemetry)
// - PendulumCore telemetry formatter: owner id 3 (PendulumCore)
// These contexts run on the main loop and may interleave, so ownership is
// arbitrated with tryAcquireFormatBuffer()/releaseFormatBuffer().
static char sharedFormatBuf[CSV_LINE_MAX];
static volatile uint8_t sharedFormatBufOwner = 0;
static volatile uint32_t s_formatAcquireFailures = 0;
static volatile uint32_t s_requiredFormatAcquireFailures = 0;
static volatile uint32_t s_queueRejectsInvalidArgs = 0;
static volatile uint32_t s_txReentryDrops = 0;
static volatile uint32_t s_requiredDrops = 0;
static volatile uint32_t s_partialWrites = 0;
static volatile uint32_t s_partialWriteCompleted = 0;
static volatile uint32_t s_partialWriteFenced = 0;

namespace {

bool appendCommaU32(char* out, size_t outLen, size_t& pos, uint32_t value) {
  if (!out || pos >= outLen) return false;
  // CSV integer fields fit in 32 bits; avoid costly AVR 64-bit division.
  char digits[10];
  char* const end = digits + sizeof(digits);
  char* start = end;
  do {
    *--start = static_cast<char>('0' + value % 10U);
    value /= 10U;
  } while (value != 0U);
  const size_t n = end - start;
  if (outLen - pos <= n + 1U) return false;

  out[pos++] = ',';
  memcpy(out + pos, start, n);
  pos += n;
  out[pos] = '\0';
  return true;
}

bool finishCanonicalSample(char* line, size_t pos) {
  if (pos + 1U >= CSV_LINE_MAX) return false;
  line[pos++] = '\n';
  line[pos] = '\0';
  return queueCSVLine(line, static_cast<int>(pos));
}

template <size_t TagSize, size_t IdSize, size_t FieldSize>
void printSchemaDeclaration(char* line, const char (&tag)[TagSize],
                            const char (&id)[IdSize], const char (&fields)[FieldSize]) {
  constexpr size_t tagPos = sizeof(TAG_SCH);
  constexpr size_t idPos = tagPos + TagSize;
  constexpr size_t fieldsPos = idPos + IdSize;
  constexpr size_t len = fieldsPos + FieldSize;
  static_assert(len < CSV_LINE_MAX, "SCH declaration must fit the format buffer");

  memcpy(line, TAG_SCH, tagPos - 1U);
  line[tagPos - 1U] = ',';
  memcpy(line + tagPos, tag, TagSize - 1U);
  line[idPos - 1U] = ',';
  memcpy(line + idPos, id, IdSize - 1U);
  line[fieldsPos - 1U] = ',';
  copyFlashToRam(line + fieldsPos, fields, FieldSize - 1U);
  line[len - 1U] = '\n';
  line[len] = '\0';
  queueCSVLine(line, static_cast<int>(len), EmissionReliability::Required);
}

constexpr uint32_t TX_TAIL_BUDGET_US_BEST_EFFORT = 250U;
constexpr uint32_t TX_TAIL_BUDGET_US_REQUIRED = 1500U;
constexpr uint32_t TX_FENCE_BUDGET_US_BEST_EFFORT = 150U;
constexpr uint32_t TX_FENCE_BUDGET_US_REQUIRED = 400U;

inline uint32_t txTailBudgetUs(EmissionReliability reliability) {
  return (reliability == EmissionReliability::Required)
             ? TX_TAIL_BUDGET_US_REQUIRED
             : TX_TAIL_BUDGET_US_BEST_EFFORT;
}

inline uint32_t txFenceBudgetUs(EmissionReliability reliability) {
  return (reliability == EmissionReliability::Required)
             ? TX_FENCE_BUDGET_US_REQUIRED
             : TX_FENCE_BUDGET_US_BEST_EFFORT;
}

size_t boundedTailWrite(const uint8_t* buf, size_t len, EmissionReliability reliability) {
  if (!buf || len == 0U) return 0U;

  size_t written = 0U;
  bool shortWrite = false;
  // Use the capture clock: core micros() freezes when TCB3 is disabled.
  uint32_t progressUs = platformMicros();
  const uint32_t budgetUs = txTailBudgetUs(reliability);
  while (written < len) {
    // Only pump receiver bytes: full referenceService() can emit telemetry and
    // reenter the formatter whose buffer this synchronous writer may own.
    referenceDrainRx();
    const int canWrite = DATA_SERIAL.availableForWrite();
    if (canWrite > 0) {
      size_t remaining = len - written;
      if ((size_t)canWrite < remaining) remaining = (size_t)canWrite;
      // The core's buffer write blocks if asked for more than the free ring
      // space, even with interrupts enabled. Never enter that blocking path.
      const size_t tailWritten = DATA_SERIAL.write(buf + written, remaining);
      if (tailWritten < remaining) shortWrite = true;
      if (tailWritten > 0U) {
        written += tailWritten;
        // This is a no-progress timeout, not a whole-line wire-time budget:
        // required schemas/rows must survive normal UART pacing past 63 bytes.
        progressUs = platformMicros();
        continue;
      }
    }
    if ((uint32_t)(platformMicros() - progressUs) >= budgetUs) break;
  }

  if (shortWrite || written < len) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
      s_partialWrites++;
      if (written >= len) s_partialWriteCompleted++;
    }
  }
  return written;
}

bool emitNewlineFence(EmissionReliability reliability) {
  const uint8_t nl = '\n';
  const uint32_t startUs = platformMicros();
  const uint32_t budgetUs = txFenceBudgetUs(reliability);
  do {
    referenceDrainRx();
    if (DATA_SERIAL.availableForWrite() > 0 && DATA_SERIAL.write(&nl, 1U) == 1U) return true;
    if ((uint32_t)(platformMicros() - startUs) >= budgetUs) break;
  } while (true);
  return false;
}

char* tryAcquireFormatBufferInternal(FormatBufferOwner owner, EmissionReliability reliability) {
  if (owner == static_cast<FormatBufferOwner>(0)) return nullptr;

  char* buf = nullptr;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    if (sharedFormatBufOwner == 0U) {
      sharedFormatBufOwner = static_cast<uint8_t>(owner);
      buf = sharedFormatBuf;
    } else {
      s_formatAcquireFailures++;
      if (reliability == EmissionReliability::Required) {
        s_requiredFormatAcquireFailures++;
      }
    }
  }
  if (buf) {
    memset(buf, 0, sizeof(sharedFormatBuf));
  }
  return buf;
}
} // namespace

char* tryAcquireFormatBuffer(FormatBufferOwner owner) {
  return tryAcquireFormatBufferInternal(owner, EmissionReliability::BestEffort);
}

void releaseFormatBuffer(FormatBufferOwner owner) {
  const uint8_t expected = static_cast<uint8_t>(owner);
#if ENABLE_BUFFER_DIAGNOSTICS
  if (sharedFormatBufOwner == expected) {
    const uint16_t used = strnlen(sharedFormatBuf, sizeof sharedFormatBuf - 1U) + 1U;
    if (used > formatPeak) formatPeak = used;
  }
#endif
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    if (sharedFormatBufOwner == expected) {
      sharedFormatBufOwner = 0U;
    }
  }
}

void serialBufferHighWater(uint8_t& commandChars, uint16_t& formatBytes) {
#if ENABLE_BUFFER_DIAGNOSTICS
  commandChars = commandPeak;
  formatBytes = formatPeak;
#else
  commandChars = 0; formatBytes = 0;
#endif
}

void processSerialCommands() {
  auto resetCommandState = []() {
    cmdIdx = 0;
    cmdOverflowed = false;
  };

  // Keep a command flood from monopolising the foreground. Partial lines and
  // overflow resynchronisation retain their state until the next invocation.
  uint8_t bytesRemaining = 32U;
  bool completedCommand = false;
  while (bytesRemaining && !completedCommand && CMD_SERIAL.available()) {
    --bytesRemaining;
    char c = CMD_SERIAL.read();
    if (c == '\r') continue;
    if (c == '\n') {
      completedCommand = true;
      if (cmdOverflowed) {
        sendStatus(StatusCode::InvalidValue, "command too long");
        resetCommandState();
        continue;
      }
      cmdBuf[cmdIdx] = '\0';
      char *save;
      char *token = strtok_r(cmdBuf, " ", &save);
      if (token) {
        noteSerialCommandActivity();
        bool stopProcessingCommand = false;
        auto rejectExtraArgs = [&](const char* statusDetail) {
          if (strtok_r(NULL, " ", &save)) {
            sendStatus(StatusCode::InvalidParam, statusDetail);
            return true;
          }
          return false;
        };
        if (equalsIgnoreCaseAscii(token, CMD_HELP) || strcmp(token, "?") == 0) {
          char* arg1 = strtok_r(NULL, " ", &save);
          if (arg1 && rejectExtraArgs("help takes at most one argument")) {
            stopProcessingCommand = true;
          }
          if (!stopProcessingCommand) {
            handleHelp(arg1);
          }
        } else if (equalsIgnoreCaseAscii(token, CMD_GET)) {
          char *name = strtok_r(NULL, " ", &save);
          if (!name) {
            handleGetCommand(name);
            stopProcessingCommand = true;
          }
          if (!stopProcessingCommand &&
              rejectExtraArgs("get requires exactly one parameter")) {
            stopProcessingCommand = true;
          }
          if (!stopProcessingCommand) {
            handleGetCommand(name);
          }
        } else if (equalsIgnoreCaseAscii(token, CMD_SET)) {
#if CLI_ALLOW_MUTATIONS
          char *name = strtok_r(NULL, " ", &save);
          char *val  = strtok_r(NULL, " ", &save);
          if (name && val &&
              rejectExtraArgs("set requires exactly <param> <value>")) {
            stopProcessingCommand = true;
          }
          if (!stopProcessingCommand) {
            handleSetCommand(name, val);
          }
#else
          sendStatus(StatusCode::InvalidParam, "set disabled by build policy");
#endif
        } else if (equalsIgnoreCaseAscii(token, "reference")) {
          char* action=strtok_r(NULL," ",&save);
          if (!action || (!equalsIgnoreCaseAscii(action,"status") && !equalsIgnoreCaseAscii(action,"restart"))) {
            sendStatus(StatusCode::InvalidParam,"reference requires status or restart");
          } else if (!rejectExtraArgs("reference takes one action")) {
            if(equalsIgnoreCaseAscii(action,"status")) emitReferenceStatus();
            else {
#if CLI_ALLOW_MUTATIONS
              referenceBegin();
              sendStatus(StatusCode::Ok,"reference,restart");
#else
              sendStatus(StatusCode::InvalidParam,"reference restart disabled by build policy");
#endif
            }
          }
        } else if (equalsIgnoreCaseAscii(token, "repair")) {
#if CLI_ALLOW_MUTATIONS
          char *action = strtok_r(NULL, " ", &save);
          if (!rejectExtraArgs("repair requires exactly eeprom")) {
            handleRepairCommand(action);
          }
#else
          sendStatus(StatusCode::InvalidParam, "repair disabled by build policy");
#endif
        } else if (equalsIgnoreCaseAscii(token, CMD_RESET)) {
#if CLI_ALLOW_MUTATIONS
          char *action = strtok_r(NULL, " ", &save);
          if (action &&
              rejectExtraArgs("reset requires exactly one action")) {
            stopProcessingCommand = true;
          }
          if (!stopProcessingCommand) {
            handleResetCommand(action);
          }
#else
          sendStatus(StatusCode::InvalidParam, "reset disabled by build policy");
#endif
        } else if (equalsIgnoreCaseAscii(token, CMD_EMIT)) {
          char *sub = strtok_r(NULL, " ", &save);
          if (!sub) {
            sendStatus(StatusCode::InvalidParam, "emit requires subcommand");
          } else if (!equalsIgnoreCaseAscii(sub, CMD_EMIT_META) &&
                     !equalsIgnoreCaseAscii(sub, CMD_EMIT_STARTUP)) {
            sendStatus(StatusCode::UnknownCommand, sub);
          } else {
            char *extra = strtok_r(NULL, " ", &save);
            if (extra) {
              sendStatus(StatusCode::InvalidParam, "emit <meta|startup> takes no arguments");
            } else {
              sendStatus(StatusCode::Ok,
                         equalsIgnoreCaseAscii(sub, CMD_EMIT_META) ? STS_EMIT_META : STS_EMIT_STARTUP);
              if (equalsIgnoreCaseAscii(sub, CMD_EMIT_META)) {
                emitMetadataNow();
              } else {
                noteExplicitStartupReplayRequest();
                emitStartupNow();
              }
            }
          }
        } else {
          sendStatus(StatusCode::UnknownCommand, token);
        }
      }
      resetCommandState();
    } else if (cmdIdx < sizeof(cmdBuf)-1) {
      cmdBuf[cmdIdx++] = c;
#if ENABLE_BUFFER_DIAGNOSTICS
      if (cmdIdx > commandPeak) commandPeak = cmdIdx;
#endif
    } else {
      cmdOverflowed = true;
    }
  }
}

namespace {

#if LED_ACTIVITY_ENABLE
  volatile uint8_t* s_ledOut = nullptr;
  uint8_t s_ledMask = 0;

  void initActivityLed() {
    if (s_ledOut) return;
    pinMode(LED_BUILTIN, OUTPUT);
    const uint8_t port = digitalPinToPort(LED_BUILTIN);
    s_ledMask = digitalPinToBitMask(LED_BUILTIN);
    s_ledOut = portOutputRegister(port);
  }

  inline void toggleActivityLed() {
    if (!s_ledOut) initActivityLed();
    if (s_ledOut) {
      *s_ledOut ^= s_ledMask;
    }
  }
#endif

} // namespace

// CONTRACT: Foreground-only API.
// queueCSVLine() must be called from main-loop/task context, never from an ISR.
// If ISR emission is needed, queue data in ISR and flush from foreground code.
bool queueCSVLine(const char* buf, int len, EmissionReliability reliability) {
  if (len <= 0 || !buf || len >= (int)CSV_LINE_MAX) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
      s_queueRejectsInvalidArgs++;
      if (reliability == EmissionReliability::Required) {
        s_requiredDrops++;
      }
    }
    return false; // fail-closed: never emit truncated protocol lines
  }

#if defined(__AVR__) && defined(SREG) && defined(SREG_I)
  // Runtime hardening: on AVR, ISRs run with global interrupts disabled.
  // Reject calls when the I-bit is clear to prevent ISR/main reentry races.
  if ((SREG & _BV(SREG_I)) == 0U) {
    if (reliability == EmissionReliability::Required) {
      ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { s_requiredDrops++; }
    }
    return false;
  }
#endif

  // Atomic guard protects against accidental ISR/foreground or nested-entry races.
  static volatile uint8_t txGuard = 0U;
  bool guardAcquired = false;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    if (txGuard != 0U) {
      s_txReentryDrops++;
    } else {
      txGuard = 1U;
      guardAcquired = true;
    }
  }
  if (!guardAcquired) {
    if (reliability == EmissionReliability::Required) {
      ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { s_requiredDrops++; }
    }
    return false;
  }

  const int payloadLen = len;
  bool needsNewline = true;
  if (payloadLen > 0 && buf[payloadLen - 1] == '\n') {
    needsNewline = false;
  }

  const size_t payloadWriteLen = (size_t)payloadLen;
  size_t payloadWritten = boundedTailWrite((const uint8_t*)buf, payloadWriteLen, reliability);
  size_t writeLen = payloadWriteLen + (needsNewline ? 1U : 0U);
  size_t written = payloadWritten;

  if (payloadWritten == payloadWriteLen && needsNewline) {
    written += boundedTailWrite((const uint8_t*)"\n", 1U, reliability);
  }
  if (written != writeLen) {
    emitNewlineFence(reliability);
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { s_partialWriteFenced++; }
  }

#if LED_ACTIVITY_ENABLE
  static_assert(LED_ACTIVITY_DIV > 0, "LED_ACTIVITY_DIV must be greater than 0");
  static_assert((LED_ACTIVITY_DIV & (LED_ACTIVITY_DIV - 1)) == 0,
                "LED_ACTIVITY_DIV must be a power of two");

  if (written == writeLen) {
    static uint8_t ledActivityCounter = 0;
    if (((++ledActivityCounter) & (LED_ACTIVITY_DIV - 1U)) == 0U) {
      toggleActivityLed();
    }
  }
#endif

  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    txGuard = 0U;
  }
  if (written != writeLen && reliability == EmissionReliability::Required) {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { s_requiredDrops++; }
  }
  return written == writeLen;
}

uint32_t serialFormatAcquireFailures() {
  uint32_t value = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    value = s_formatAcquireFailures;
  }
  return value;
}

uint32_t serialRequiredFormatAcquireFailures() {
  uint32_t value = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    value = s_requiredFormatAcquireFailures;
  }
  return value;
}

uint32_t serialQueueRejectsInvalidArgs() {
  uint32_t value = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    value = s_queueRejectsInvalidArgs;
  }
  return value;
}

uint32_t serialTxReentryDrops() {
  uint32_t value = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    value = s_txReentryDrops;
  }
  return value;
}
uint32_t serialRequiredDrops() {
  uint32_t value = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    value = s_requiredDrops;
  }
  return value;
}

uint32_t serialPartialWrites() {
  uint32_t value = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    value = s_partialWrites;
  }
  return value;
}

uint32_t serialPartialWriteCompletions() {
  uint32_t value = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    value = s_partialWriteCompleted;
  }
  return value;
}

uint32_t serialPartialWriteFences() {
  uint32_t value = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    value = s_partialWriteFenced;
  }
  return value;
}
static bool sendStatusFromOwnedBufferImpl(FormatBufferOwner owner, StatusCode code, char* textBuf, EmissionReliability reliability) {
  if (!textBuf) return false;
  if (textBuf != sharedFormatBuf) return false;
  const uint8_t expectedOwner = static_cast<uint8_t>(owner);
  if (expectedOwner == 0U || sharedFormatBufOwner != expectedOwner) return false;

  const char* codeStr = statusCodeToStr(code);
  const size_t textLen = strnlen(textBuf, CSV_PAYLOAD_MAX);
  if (textLen >= CSV_PAYLOAD_MAX) return false;

  constexpr size_t tagLen = sizeof(TAG_STS) - 1U;
  const size_t codeLen = strlen(codeStr);
  const size_t prefixLen = tagLen + codeLen + 2U;
  if (prefixLen >= CSV_STS_WRAP_MAX || prefixLen + textLen + 1U >= CSV_LINE_MAX) return false;

  memmove(textBuf + prefixLen, textBuf, textLen);
  memcpy(textBuf, TAG_STS, tagLen);
  textBuf[tagLen] = ',';
  memcpy(textBuf + tagLen + 1U, codeStr, codeLen);
  textBuf[prefixLen - 1U] = ',';
  const size_t len = prefixLen + (textLen == 0U ? 0U : textLen + 1U);
  textBuf[len - 1U] = '\n';
  textBuf[len] = '\0';
  return queueCSVLine(textBuf, static_cast<int>(len), reliability);
}

void sendStatusFromOwnedBuffer(FormatBufferOwner owner, StatusCode code, char* textBuf, EmissionReliability reliability) {
  (void)sendStatusFromOwnedBufferImpl(owner, code, textBuf, reliability);
}

bool trySendStatusFromOwnedBuffer(FormatBufferOwner owner, StatusCode code, char* textBuf) {
  return sendStatusFromOwnedBufferImpl(owner, code, textBuf, EmissionReliability::BestEffort);
}

void sendStatus(StatusCode code, const char* text, EmissionReliability reliability) {
  if (!text) text = "";
  char* lineBuf = tryAcquireFormatBufferInternal(FormatBufferOwner::SerialParser, reliability);
  if (!lineBuf) return;

  const size_t textLen = strnlen(text, CSV_PAYLOAD_MAX);
  if (textLen >= CSV_PAYLOAD_MAX) {
    releaseFormatBuffer(FormatBufferOwner::SerialParser);
    return;
  }
  memcpy(lineBuf, text, textLen);
  lineBuf[textLen] = '\0';
  sendStatusFromOwnedBuffer(FormatBufferOwner::SerialParser, code, lineBuf, reliability);
  releaseFormatBuffer(FormatBufferOwner::SerialParser);
}

void printCsvHeader() {
  char* lineBuf = nullptr;
  for (uint8_t attempt = 0; attempt < 3U && !lineBuf; ++attempt) {
    lineBuf = tryAcquireFormatBufferInternal(FormatBufferOwner::SerialParser,
                                             EmissionReliability::Required);
  }
  if (!lineBuf) return;

  printSchemaDeclaration(lineBuf, TAG_CSW, CANONICAL_SWING_SCHEMA_ID, CANONICAL_SWING_SCHEMA);
  printSchemaDeclaration(lineBuf, TAG_CPS, CANONICAL_PPS_SCHEMA_ID, CANONICAL_PPS_SCHEMA);
  releaseFormatBuffer(FormatBufferOwner::SerialParser);
}

bool sendCanonicalPeriodSample(const CanonicalSwingSample& s) {
  char* lineBuf = tryAcquireFormatBuffer(FormatBufferOwner::SerialParser);
  if (!lineBuf) return false;
  size_t pos = sizeof(TAG_CSW) - 1U;
  memcpy(lineBuf, TAG_CSW, pos);
  const bool sent = appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.seq) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.edge0_tcb0) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.edge1_tcb0) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.edge2_tcb0) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.edge3_tcb0) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.edge4_tcb0) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.drop_ir) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.drop_pps) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.drop_swing) &&
                    finishCanonicalSample(lineBuf, pos);
  releaseFormatBuffer(FormatBufferOwner::SerialParser);
  return sent;
}

bool sendCanonicalPpsSample(const CanonicalPpsSample& s) {
  char* lineBuf = tryAcquireFormatBuffer(FormatBufferOwner::SerialParser);
  if (!lineBuf) return false;
  size_t pos = sizeof(TAG_CPS) - 1U;
  memcpy(lineBuf, TAG_CPS, pos);
  const bool sent = appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.seq) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.edge_tcb0) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.gps_status) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.holdover_age_ms) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.cap16) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.latency16) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.now32) &&
                    appendCommaU32(lineBuf, CSV_LINE_MAX, pos, s.drop_pps) &&
                    finishCanonicalSample(lineBuf, pos);
  releaseFormatBuffer(FormatBufferOwner::SerialParser);
  return sent;
}
