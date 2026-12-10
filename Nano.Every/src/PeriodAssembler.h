#pragma once

#include <stdint.h>

#include "Config.h"

// One complete oscillation (two swings), from beam exit to the next exit
// in the same direction. Adjacent records share edge4/edge0.
struct PeriodRecord {
  uint32_t period_seq;
  uint32_t edge0_tcb0;
  uint32_t edge1_tcb0;
  uint32_t edge2_tcb0;
  uint32_t edge3_tcb0;
  uint32_t edge4_tcb0;
};

// Foreground-only API. Capture ISRs must never mutate the completed-period ring:
// TryPeekOldest copies a stable ring slot with interrupts enabled, and relies
// on ProcessEdges/RetireOldest running in this same non-reentrant foreground.
void periodAssemblerProcessEdges();
bool periodAssemblerTryPeekOldest(PeriodRecord* out);
bool periodAssemblerRetireOldest();
void periodAssemblerRecordEmitAttemptFailed();
uint32_t periodAssemblerEmitAttemptFailedCount();
uint32_t periodAssemblerTransportDropCount();
uint8_t periodBufferHighWater();

void periodAssemblerReset();
