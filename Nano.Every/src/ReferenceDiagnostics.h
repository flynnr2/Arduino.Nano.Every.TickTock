#pragma once

#include <stdint.h>

// Wire values for ref_fail and REF_EVT's prev/fail fields (version 1).
namespace ReferenceFailure {
constexpr uint16_t SelectorUnstable = 0x0001;
constexpr uint16_t UartUnavailable = 0x0002;
constexpr uint16_t ReceiverNotReady = 0x0004;
constexpr uint16_t NavUnseen = 0x0008;
constexpr uint16_t NavInvalid = 0x0010;
constexpr uint16_t NavProgression = 0x0020;
constexpr uint16_t NavStale = 0x0040;
constexpr uint16_t ExternalUnqualified = 0x0080;
constexpr uint16_t TimePulseUnseen = 0x0100;
constexpr uint16_t TimePulseInvalid = 0x0200;
constexpr uint16_t TimePulseProgression = 0x0400;
constexpr uint16_t TimePulseStale = 0x0800;
constexpr uint16_t SurveyUnseen = 0x1000;
constexpr uint16_t SurveyInvalid = 0x2000;
constexpr uint16_t SurveyStale = 0x4000;
constexpr uint16_t ReportingGrace = 0x8000;

inline uint8_t navigation(bool seen,bool valid,bool advanced,uint32_t age) {
  if(!seen)return NavUnseen;
  return (valid?0:NavInvalid) | (advanced?0:NavProgression) | (age>2500?NavStale:0);
}
}

enum class RmcParseOutcome : uint8_t {
  None = 0,
  MalformedFrame = 1,
  MalformedFields = 2,
  InactiveStatus = 3,
  InvalidEpoch = 4,
  FirstAccepted = 5,
  Consecutive = 6,
  ForwardGap = 7,
  Duplicate = 8,
  Backward = 9,
  SameSecondDifferentFraction = 10,
  FractionalTimestamp = 11,
};

// Observed parser evidence, not proof that the receiver omitted a sentence.
namespace RmcRxEvidence {
constexpr uint8_t AcceptedTimeGap=0x01, RejectedFrame=0x02, RejectedRmc=0x04;
// The 0x08 bit retains the integer-second repeat meaning. Parse outcome
// Duplicate in REF_EVT v2 requires equality at normalized fractional precision.
constexpr uint8_t Duplicate=0x08, Backward=0x10, IncompleteFrame=0x20, UnframedBytes=0x40;
}

struct ReferenceObservations {
  enum Flag : uint8_t { NavKnown=1, StepKnown=2, StepNegative=4 };
  uint32_t navAge=0;
  // A signed step can exceed int32_t across the supported RMC date range.
  uint32_t stepMagnitude=0, rmcInvalid=0;
  uint8_t flags=0, rmcStatus=0, rxEvidence=0;
  RmcParseOutcome rmcParse=RmcParseOutcome::None;
};
