#pragma once

#include "Config.h"
#include "PendulumCapture.h"
#include "StatusTelemetry.h"

#include <Arduino.h>

void pendulumSetup();
void pendulumLoop();
uint8_t ppsReferenceStatus();
bool ppsHealthValid();
uint32_t ppsCheckpointHz();
void resetRuntimeStateAfterTunablesChange();
void resetPpsRuntimeAfterSettingsChange();
void emitMetadataNow();
void emitStartupNow();
void noteSerialCommandActivity();
void noteExplicitStartupReplayRequest();
