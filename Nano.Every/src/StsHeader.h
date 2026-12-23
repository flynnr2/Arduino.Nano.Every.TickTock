#pragma once

#include "EEPROMConfig.h"
#include "BufferDiagnosticsConfig.h"

#ifndef BUILD_DIRTY
#define BUILD_DIRTY -1
#endif

namespace StsHeader {

inline const char* dirtyField() {
  if (BUILD_DIRTY == 0) return "0";
  if (BUILD_DIRTY == 1) return "1";
  return "unknown";
}

// Effective feature mask carried by the always-on compact build identity.
// Bits 0, 1, 2, 7, 8, 9, 13 and 15 are reserved and always zero in new builds.
// The build manifest retains the complete command.
constexpr uint16_t identityFlags() {
  return (ENABLE_TCB_LATENCY_DIAG ? 1U << 3 : 0U)
      | ((ENABLE_TCB_LATENCY_DIAG && ENABLE_TCB_LATENCY_TRACE_ALL) ? 1U << 4 : 0U)
      | (GNSS_HAS_RECEIVER ? 1U << 5 : 0U)
      | (USE_EXTCLK_MAIN ? 1U << 6 : 0U)
      | (ENABLE_RESTART_BREADCRUMBS ? 1U << 10 : 0U)
      | (ENABLE_CLOCK_DIAG_STS ? 1U << 11 : 0U)
      | (ENABLE_PERIODIC_SERIAL_DIAG_STS ? 1U << 12 : 0U)
      | (USE_ARDUINO_TIMEBASE ? 1U << 14 : 0U);
}

inline uint8_t ppsUtcField() {
  return GNSS_HAS_RECEIVER ? 1U : 0U;
}

inline uint8_t stackCanaryField() {
  return ENABLE_STACK_CANARY_STS ? 1U : 0U;
}

} // namespace StsHeader
