#pragma once
#include <cassert>
#include <stdint.h>
#include <string.h>

// Exercise the same busy-mask branch as the ATmega4809 without AVR headers.
#define EEPROM_CONFIG_HOST_NVMCTRL 1
#define NVMCTRL_EEBUSY_bm 0x02
#define NVMCTRL_FBUSY_bm 0x01
struct FakeNvmControl { volatile uint8_t STATUS = 0; };
extern FakeNvmControl fakeNvmControl;
#define NVMCTRL fakeNvmControl

struct FakeEeprom {
 uint8_t bytes[256];
 int updates = 0, cut = -1, stuck = -1;
 unsigned drains = 0, busyDrains = 0, busyStarts = 0, reads = 0;
 unsigned lastReadDrain = 0;
 int busyCycles = 0, pendingAddress = -1;
 uint8_t pendingValue = 0;
 void reset() {
   memset(bytes, 0xff, sizeof bytes); updates = 0; cut = stuck = -1;
   drains = busyDrains = busyStarts = reads = lastReadDrain = 0;
   busyCycles = 0; pendingAddress = -1; NVMCTRL.STATUS = 0;
 }
 void startBusy(uint8_t flags, int cycles = 4) {
   assert(!NVMCTRL.STATUS && cycles > 0);
   NVMCTRL.STATUS = flags; busyCycles = cycles; ++busyStarts;
 }
 void drainRx() {
   ++drains;
   if (NVMCTRL.STATUS & (NVMCTRL_EEBUSY_bm | NVMCTRL_FBUSY_bm)) {
     ++busyDrains;
     assert(busyCycles > 0);
     if (--busyCycles == 0) {
       if (pendingAddress >= 0) bytes[pendingAddress] = pendingValue;
       pendingAddress = -1;
       NVMCTRL.STATUS = 0;
     }
   }
 }
 uint8_t read(int address) {
   assert(address >= 0 && address < 256);
   assert(!(NVMCTRL.STATUS & (NVMCTRL_EEBUSY_bm | NVMCTRL_FBUSY_bm)));
   // Every mapped read, including update's compare, needs foreground service.
   assert(drains > lastReadDrain);
   lastReadDrain = drains; ++reads;
   return bytes[address];
 }
 void update(int address, uint8_t value) {
   const uint8_t old = read(address); // Match Arduino's read-before-compare.
   if (cut >= 0 && updates++ >= cut) return;
   if (address != stuck && old != value) {
     startBusy(NVMCTRL_EEBUSY_bm);
     pendingAddress = address; pendingValue = value;
   }
 }
};
extern FakeEeprom EEPROM;
