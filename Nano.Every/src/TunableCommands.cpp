#include "TunableCommands.h"

#include "Config.h"
#include "EEPROMConfig.h"
#include "PendulumCommands.h"
#include "PendulumProtocol.h"
#include "PendulumCore.h"
#include "SerialParser.h"
#include "StatusTelemetry.h"
#include "StringCase.h"
#include "TunableRegistry.h"
#include "PendulumCapture.h"
#include "PeriodAssembler.h"
#include "TimingReference.h"

#include <Arduino.h>

namespace {


void printUnknownParameterError() {
  sendStatus(StatusCode::InvalidParam, "unknown parameter");
}

void emitInternalFormatError(const char* statusDetail) {
  sendStatus(StatusCode::InternalError, statusDetail);
}

void emitTunableCommandAck(const char* action,
                          const TunableDescriptor* descriptor = nullptr) {
  if (!action) return;

  char* line = tryAcquireFormatBuffer(FormatBufferOwner::SerialParser);
  if (!line) {
    emitInternalFormatError("tunable ack buffer unavailable");
    return;
  }
  const int n = descriptor
      ? snprintf(line, CSV_PAYLOAD_MAX, "%s,%s,%ld", action, descriptor->cliName,
                 (long)descriptor->currentValue())
      : snprintf(line, CSV_PAYLOAD_MAX, "%s,%s", action, CMD_RESET_DEFAULTS);
  if (n > 0 && n < (int)CSV_PAYLOAD_MAX) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::SerialParser, StatusCode::Ok, line);
  } else if (n >= (int)CSV_PAYLOAD_MAX) {
    emitInternalFormatError("tunable ack truncated");
  }
  releaseFormatBuffer(FormatBufferOwner::SerialParser);
}

} // namespace

void handleGetCommand(char* name) {
  if (!name) {
    sendStatus(StatusCode::InvalidParam, "get requires <param>");
    return;
  }

  const TunableDescriptor* descriptor = findTunableDescriptor(name);
  if (!descriptor) {
    printUnknownParameterError();
    return;
  }

  emitTunableCommandAck(STS_TUNABLES_GET, descriptor);
}

void handleSetCommand(char* name, char* val) {
  if (!name || !val) {
    sendStatus(StatusCode::InvalidParam, "set requires <param> and <value>");
    return;
  }

  const TunableDescriptor* descriptor = findTunableDescriptor(name);
  if (!descriptor) {
    printUnknownParameterError();
    return;
  }

  const TunableConfig before = getCurrentConfig();
  bool tuningChanged = false;
  if (!descriptor->parseAndSet(val, tuningChanged)) {
    return;
  }

  if (descriptor >= tunableSettingsEnd()) {
    emitTunableCommandAck(STS_TUNABLES_SET, descriptor);
    return;
  }

  const TunableConfig candidate = getCurrentConfig();
  if (!validateConfig(candidate)) {
    applyConfig(before);
    sendStatus(StatusCode::InvalidValue, "incompatible settings; check ranges and receiver timing mode");
    return;
  }
  if (!saveConfig(candidate)) {
    applyConfig(before);
    sendStatus(StatusCode::InternalError, "EEPROM verification failed; settings unchanged");
    return;
  }
  if (before.opticalBlockedHigh != candidate.opticalBlockedHigh) {
    captureResetOptical();
    periodAssemblerReset();
  }
  referenceSettingsChanged(before,candidate);
  emitTunableCommandAck(STS_TUNABLES_SET, descriptor);
  emitActiveSettings();
}

void handleResetCommand(char* action) {
  if (!action) {
    sendStatus(StatusCode::InvalidParam, "reset requires <action>");
    return;
  }

  if (!equalsIgnoreCaseAscii(action, CMD_RESET_DEFAULTS)) {
    sendStatus(StatusCode::InvalidParam, "reset supports only defaults");
    return;
  }

  const TunableConfig before = getCurrentConfig();
  Tunables::restoreDefaults();
  if (!factoryResetConfig(getCurrentConfig())) {
    applyConfig(before);
    sendStatus(StatusCode::InternalError, "EEPROM verification failed; settings unchanged");
    return;
  }
  captureResetOptical();
  periodAssemblerReset();
  resetPpsRuntimeAfterSettingsChange();
  referenceBegin();
  emitTunableCommandAck(STS_TUNABLES_RESET);
  emitActiveSettings();
  emitStatusSampleConfig();
  printCsvHeader();
}

void handleRepairCommand(char* action) {
  if (!action || !equalsIgnoreCaseAscii(action, "eeprom")) {
    sendStatus(StatusCode::InvalidParam, "repair requires eeprom");
    return;
  }
  if (!repairEeprom()) {
    sendStatus(StatusCode::InternalError, "EEPROM repair failed: no valid source or write verification failed");
    emitEepromLoadStatus();
    return;
  }
  sendStatus(StatusCode::Ok, "repair,eeprom");
  emitEepromLoadStatus();
}
