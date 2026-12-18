#pragma once
#include "Config.h"
#if GNSS_HAS_RECEIVER
// The raw row has already been emitted. Return true only if this independently
// accepted edge may resume a corroborated reference-reporting hold.
bool referenceObservePps(uint32_t seq, uint32_t tick, uint32_t now, bool accepted, bool published);
bool referenceTakeDisciplineLoss(uint32_t now);
void referencePpsDiscontinuity();
void referencePublishPpsUtc();
#endif
void referenceBegin();
void referenceService();
// Foreground-only receive pump for EEPROM waits and serial output. It never
// emits status, transmits, changes source admission or applies saved settings.
void referenceDrainRx();
bool referencePpsAllowed();
// Current evaluated admission mask. Read from foreground code only.
uint16_t referenceFailureMask();
bool referenceConsumeReset();
void referenceSettingsChanged(const TunableConfig& before,const TunableConfig& after);
void emitReferenceStatus();
