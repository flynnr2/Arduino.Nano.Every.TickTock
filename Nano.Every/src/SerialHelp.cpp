#include "SerialHelp.h"

#include <Arduino.h>
#include <avr/pgmspace.h>

#include "SerialParser.h"
#include "StringCase.h"
#include "TunableRegistry.h"


// Command discovery and current tunable values use the compact help surface.
void handleHelp(const char* arg1) {
  if (arg1 && equalsIgnoreCaseAscii(arg1, "tunables")) {
    for (const TunableDescriptor* it=tunableRegistryBegin(); it!=tunableRegistryEnd(); ++it) {
      CMD_SERIAL.print(it->cliName);
      CMD_SERIAL.print(F(" = "));
      it->printCurrent(CMD_SERIAL);
      if (it->validationText && *it->validationText) {
        CMD_SERIAL.print(F("; "));
        CMD_SERIAL.print(it->validationText);
      }
      CMD_SERIAL.println();
    }
    return;
  }
  if (arg1 && *arg1) {
    static const char names[] PROGMEM = "help\0get\0set\0reset\0repair\0emit\0reference\0";
    const char* name=names;
    while (pgm_read_byte(name) && strcasecmp_P(arg1,name)) name+=strlen_P(name)+1;
    if (!pgm_read_byte(name)) {
      CMD_SERIAL.print(F("No such command: "));
      CMD_SERIAL.println(arg1);
    }
  }
  // Usage remains available for every command target, including case variants.
  // One flash string avoids per-command metadata and additional SRAM copies.
  CMD_SERIAL.println(F("help [command|tunables]\nget <param>\nset <param> <value>\nreset defaults\nrepair eeprom\nemit meta|startup\nreference status|restart"));
}
