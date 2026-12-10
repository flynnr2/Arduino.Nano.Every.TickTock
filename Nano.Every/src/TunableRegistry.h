#pragma once

#include "Config.h"

#include <Arduino.h>
#include <stddef.h>

struct TunableDescriptor {
  constexpr TunableDescriptor(const char* name, const char* validation,
                              void (*print)(Print&), bool (*parse)(const char*, bool&),
                              uint8_t offset, uint8_t size, void* runtime)
      : cliName(name), validationText(validation),
        printCurrent(print), parseAndSet(parse), configOffset(offset), valueSize(size),
        runtimeValue(runtime) {}

  const char* cliName;
  const char* validationText;
  void (*printCurrent)(Print& out);
  bool (*parseAndSet)(const char* value, bool& tuningChanged);
  uint8_t configOffset;
  uint8_t valueSize;
  void* runtimeValue;
};

const TunableDescriptor* tunableRegistryBegin();
const TunableDescriptor* tunableRegistryEnd();
size_t tunableRegistryCount();
const TunableDescriptor* findTunableDescriptor(const char* cliName);
