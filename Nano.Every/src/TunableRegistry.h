#pragma once

#include "Config.h"

#include <Arduino.h>
#include <stddef.h>

struct TunableDescriptor {
  enum class SetRule : uint8_t { Ordinary, Retune, LockCount, Receiver, Coordinate, Retired };

  const char* cliName;
  const char* validationText;
  uint8_t configOffset;
  uint8_t valueSize;
  void* runtimeValue;
  uint32_t maximum;
  uint8_t minimum;
  SetRule rule;

  int32_t currentValue() const;
  bool parseAndSet(const char* value, bool& tuningChanged) const;
};

const TunableDescriptor* tunableRegistryBegin();
// Only the prefix ending at tunableSettingsEnd() belongs to EEPROM and settings v1.
const TunableDescriptor* tunableSettingsEnd();
const TunableDescriptor* tunableRegistryEnd();
size_t tunableRegistryCount();
const TunableDescriptor* findTunableDescriptor(const char* cliName);
