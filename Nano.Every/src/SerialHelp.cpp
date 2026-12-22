#include "SerialHelp.h"

#include <Arduino.h>
#include <avr/pgmspace.h>

#include "ProgmemCompat.h"
#include "SerialParser.h"
#include "StringCase.h"
#include "TunableRegistry.h"

namespace {
void writeHelp(const char* arg1, char* line) {
  if (arg1 && equalsIgnoreCaseAscii(arg1, "tunables")) {
    for (const TunableDescriptor* it = tunableRegistryBegin(); it != tunableRegistryEnd(); ++it) {
      const int n = snprintf_P(line, CSV_LINE_MAX, PSTR("%s = %ld; %s\r\n"),
                               it->cliName, (long)it->currentValue(), it->validationText);
      if (!queueCommandLine(line, n)) return;
    }
    return;
  }
  if (arg1 && *arg1) {
    static const char names[] PROGMEM = "help\0get\0set\0reset\0repair\0emit\0reference\0";
    const char* name = names;
    while (pgm_read_byte(name) && strcasecmp_P(arg1, name)) name += strlen_P(name) + 1;
    if (!pgm_read_byte(name)) {
      const int n = snprintf_P(line, CSV_LINE_MAX, PSTR("No such command: %s\r\n"), arg1);
      if (!queueCommandLine(line, n)) return;
    }
  }
  // Usage remains available for every command target, including case variants.
  // One flash string avoids per-command metadata and additional SRAM copies.
  static const char usage[] PROGMEM =
      "help [command|tunables]\nget <param>\nset <param> <value>\nreset defaults\n"
      "repair eeprom\nemit meta|startup\nreference status|restart\r\n";
  copyFlashToRam(line, usage, sizeof(usage));
  queueCommandLine(line, sizeof(usage) - 1U);
}
} // namespace

void handleHelp(const char* arg1) {
  char* line = tryAcquireFormatBuffer(FormatBufferOwner::SerialParser);
  if (!line) return;
  writeHelp(arg1, line);
  releaseFormatBuffer(FormatBufferOwner::SerialParser);
}
