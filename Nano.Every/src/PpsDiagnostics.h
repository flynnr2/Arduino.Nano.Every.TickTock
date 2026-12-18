#pragma once

#include <stdint.h>

// Version 1 PPS_EVT and PPS_DIAG wire bits. These describe the existing
// freshness, interval health and source eligibility decisions.
enum PpsFailure : uint8_t {
  IsrEdgeStale = 0x01,
  ProcessingStale = 0x02,
  FilteredIntervalGap = 0x04,
  HardGlitchLimit = 0x08,
  RecoveryReseed = 0x10,
  AwaitingValidStreak = 0x20,
  ReferenceIneligible = 0x40,
};

// Observed edge rejections, separate from blocking health failures.
namespace PpsRejection {
constexpr uint8_t Early = 0x01, Late = 0x02;
}

constexpr uint8_t PPS_DIAGNOSTIC_NO_SAMPLE = 255U;

struct PpsDiagnosticRecord {
  uint32_t seq;
  uint32_t ms;
  uint32_t last_isr_ms;
  uint32_t last_processed_ms;
  uint32_t interval_ticks;
  uint16_t reference_failures;
  uint16_t ok_streak;
  uint8_t hard_glitches;
  uint8_t sample_class;
  uint8_t failure_mask;
  uint8_t state;
  bool has_processed;
  uint8_t previous_failure_mask;
  uint8_t previous_state;
  uint8_t rejections;
};
