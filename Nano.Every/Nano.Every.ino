// --------------------------------------------------------------
// Nano Every GPS-Disciplined Pendulum Beat Timer with Tick/Tock Analysis
// Optimized for Arduino Nano Every (ATmega4809) with minimal onboard computation
// Performs capture + PPS disciplining + output packaging on-board; deeper analytics can be offloaded downstream
// --------------------------------------------------------------

// Firmware updates and board acceptance are tracked in Docs/Firmware_Updates.md.

#include "src/ClockSource.h"
#include "src/PendulumCore.h"
#include "src/PlatformTime.h"
#include "src/StackCanary.h"
#include "src/BufferDiagnostics.h"

void setup() {
  StackCanary::paintBeforeSetup();
  configureMainClockIfConfigured();
  disableArduinoTimebaseTCB3IfConfigured();
  pendulumSetup();
  digitalWrite(ledPin, HIGH);
  platformDelayMs(5);
  digitalWrite(ledPin, LOW);
}

void loop() {
  pendulumLoop();
  bufferDiagnosticsReportAfterLoop();
  StackCanary::reportAfterLoop();
}
