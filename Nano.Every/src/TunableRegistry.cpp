#include "TunableRegistry.h"

#include "PendulumCommands.h"
#include "PendulumProtocol.h"
#include "SerialParser.h"

#include <string.h>

#include "StringCase.h"

namespace {

void printInvalidValue(const char* name __attribute__((unused)), const char* detail);

bool parseUnsignedLong(const char* value, unsigned long& out) {
  if (!value || !*value) return false;
  uint32_t result = 0;
  for (const char* p = value; *p; ++p) {
    if (*p < '0' || *p > '9') return false;
    const uint8_t digit = (uint8_t)(*p - '0');
    if (result > 429496729UL || (result == 429496729UL && digit > 5U)) return false;
    result = result * 10UL + digit;
  }
  out = result;
  return true;
}

bool parseUnsignedLongInRange(const char* value, unsigned long minValue, unsigned long maxValue, unsigned long& out) {
  if (!parseUnsignedLong(value, out)) return false;
  return out >= minValue && out <= maxValue;
}

bool assignUint8InRange(const char* value,
                        const char* paramName,
                        unsigned long minValue,
                        unsigned long maxValue,
                        const char* errorDetail,
                        uint8_t& out) {
  unsigned long parsed = 0;
  if (!parseUnsignedLongInRange(value, minValue, maxValue, parsed)) {
    printInvalidValue(paramName, errorDetail);
    return false;
  }
  out = (uint8_t)parsed;
  return true;
}

bool assignUint16InRange(const char* value,
                         const char* paramName,
                         unsigned long minValue,
                         unsigned long maxValue,
                         const char* errorDetail,
                         uint16_t& out) {
  unsigned long parsed = 0;
  if (!parseUnsignedLongInRange(value, minValue, maxValue, parsed)) {
    printInvalidValue(paramName, errorDetail);
    return false;
  }
  out = (uint16_t)parsed;
  return true;
}

void printInvalidValue(const char* name __attribute__((unused)), const char* detail) {
  sendStatus(StatusCode::InvalidValue, detail);
}

#define DEFINE_PRINT_TUNABLE_UINT(NAME, FIELD) \
  void NAME(Print& out) { out.print((unsigned)Tunables::FIELD); }

DEFINE_PRINT_TUNABLE_UINT(printUIntPpsFastShift, ppsFastShift)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsSlowShift, ppsSlowShift)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsBlendLoPpm, ppsBlendLoPpm)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsBlendHiPpm, ppsBlendHiPpm)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsLockRppm, ppsLockRppm)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsLockMadTicks, ppsLockMadTicks)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsUnlockRppm, ppsUnlockRppm)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsUnlockMadTicks, ppsUnlockMadTicks)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsLockCount, ppsLockCount)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsUnlockCount, ppsUnlockCount)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsHoldoverMs, ppsHoldoverMs)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsStaleMs, ppsStaleMs)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsIsrStaleMs, ppsIsrStaleMs)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsConfigReemitDelayMs, ppsConfigReemitDelayMs)
DEFINE_PRINT_TUNABLE_UINT(printUIntPpsAcquireMinMs, ppsAcquireMinMs)
void printUIntPpsMetrologyGraceMs(Print& out) { out.print((unsigned long)Tunables::ppsMetrologyGraceMs); }

#undef DEFINE_PRINT_TUNABLE_UINT

bool assignUint16InRangeAndMarkChanged(const char* value,
                                       const char* paramName,
                                       unsigned long minValue,
                                       unsigned long maxValue,
                                       const char* errorDetail,
                                       uint16_t& out,
                                       bool& tuningChanged) {
  if (!assignUint16InRange(value, paramName, minValue, maxValue, errorDetail, out)) {
    return false;
  }
  tuningChanged = true;
  return true;
}

bool setPpsFastShift(const char* value, bool&) {
  return assignUint8InRange(value,
                            PARAM_PPS_FAST_SHIFT,
                            1UL,
                            15UL,
                            "range 1..15",
                            Tunables::ppsFastShift);
}

bool setPpsSlowShift(const char* value, bool&) {
  return assignUint8InRange(value,
                            PARAM_PPS_SLOW_SHIFT,
                            1UL,
                            15UL,
                            "range 1..15",
                            Tunables::ppsSlowShift);
}

bool setPpsBlendLoPpm(const char* value, bool&) {
  return assignUint16InRange(value,
                             PARAM_PPS_BLEND_LO_PPM,
                             0UL,
                             20000UL,
                             "range 0..20000",
                             Tunables::ppsBlendLoPpm);
}

bool setPpsBlendHiPpm(const char* value, bool&) {
  return assignUint16InRange(value,
                             PARAM_PPS_BLEND_HI_PPM,
                             1UL,
                             20000UL,
                             "range 1..20000",
                             Tunables::ppsBlendHiPpm);
}

bool setPpsLockRppm(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_LOCK_R_PPM,
                                           0UL,
                                           20000UL,
                                           "range 0..20000",
                                           Tunables::ppsLockRppm,
                                           tuningChanged);
}

bool setPpsLockMadTicks(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_LOCK_MAD_TICKS,
                                           0UL,
                                           20000UL,
                                           "range 0..20000",
                                           Tunables::ppsLockMadTicks,
                                           tuningChanged);
}

bool setPpsUnlockRppm(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_UNLOCK_R_PPM,
                                           0UL,
                                           20000UL,
                                           "range 0..20000",
                                           Tunables::ppsUnlockRppm,
                                           tuningChanged);
}

bool setPpsUnlockMadTicks(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_UNLOCK_MAD_TICKS,
                                           0UL,
                                           20000UL,
                                           "range 0..20000",
                                           Tunables::ppsUnlockMadTicks,
                                           tuningChanged);
}

bool setPpsLockCount(const char* value, bool& tuningChanged) {
  unsigned long parsed = 0;
  if (!parseUnsignedLong(value, parsed)) {
    printInvalidValue(PARAM_PPS_LOCK_COUNT, "expected unsigned integer");
    return false;
  }
  if (parsed < PPS_LOCK_COUNT_MIN || parsed > PPS_LOCK_COUNT_MAX) {
    printInvalidValue(PARAM_PPS_LOCK_COUNT, "must be in range 1..60");
    return false;
  }
  Tunables::ppsLockCount = (uint8_t)parsed;
  tuningChanged = true;
  return true;
}

bool setPpsUnlockCount(const char* value, bool& tuningChanged) {
  if (!assignUint8InRange(value,
                          PARAM_PPS_UNLOCK_COUNT,
                          1UL,
                          60UL,
                          "range 1..60",
                          Tunables::ppsUnlockCount)) {
    return false;
  }
                          tuningChanged = true;
  return true;
}

bool setPpsHoldoverMs(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_HOLDOVER_MS,
                                           1UL,
                                           65535UL,
                                           "range 1..65535",
                                           Tunables::ppsHoldoverMs,
                                           tuningChanged);
}

bool setPpsStaleMs(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_STALE_MS,
                                           1UL,
                                           30000UL,
                                           "range 1..30000",
                                           Tunables::ppsStaleMs,
                                           tuningChanged);
}

bool setPpsIsrStaleMs(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_ISR_STALE_MS,
                                           1UL,
                                           30000UL,
                                           "range 1..30000",
                                           Tunables::ppsIsrStaleMs,
                                           tuningChanged);
}

bool setPpsConfigReemitDelayMs(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_CFG_REEMIT_DELAY_MS,
                                           1UL,
                                           65535UL,
                                           "range 1..65535",
                                           Tunables::ppsConfigReemitDelayMs,
                                           tuningChanged);
}

bool setPpsAcquireMinMs(const char* value, bool& tuningChanged) {
  return assignUint16InRangeAndMarkChanged(value,
                                           PARAM_PPS_ACQUIRE_MIN_MS,
                                           1UL,
                                           65535UL,
                                           "range 1..65535",
                                           Tunables::ppsAcquireMinMs,
                                           tuningChanged);
}

bool setPpsMetrologyGraceMs(const char* value, bool& tuningChanged) {
  (void)value;
  (void)tuningChanged;
  printInvalidValue(PARAM_PPS_METROLOGY_GRACE_MS, "inactive: metrology export retired");
  return false;
}

bool setNewUnsigned(const char* value, const char* name, unsigned long hi, unsigned long& parsed) {
  if (!parseUnsignedLongInRange(value, 0, hi, parsed)) {
    printInvalidValue(name, "value out of range"); return false;
  }
  return true;
}
bool setNewByte(const char* value, const char* name, unsigned long hi, uint8_t& target) {
  unsigned long parsed = 0;
  if (!setNewUnsigned(value, name, hi, parsed)) return false;
  target = (uint8_t)parsed; return true;
}
bool setNewLong(const char* value, const char* name, unsigned long hi, uint32_t& target) {
  unsigned long parsed = 0;
  if (!setNewUnsigned(value, name, hi, parsed)) return false;
  target = (uint32_t)parsed; return true;
}
#define DEFINE_NEW_TUNABLE(FIELD, HI, SETTER) \
  void print_##FIELD(Print& out) { out.print((long)Tunables::FIELD); } \
  bool set_##FIELD(const char* v, bool&) { return SETTER(v, #FIELD, HI, Tunables::FIELD); }
DEFINE_NEW_TUNABLE(opticalBlockedHigh, 1UL, setNewByte)
DEFINE_NEW_TUNABLE(receiverProfile, 5UL, setNewByte)
DEFINE_NEW_TUNABLE(receiverTimingMode, 2UL, setNewByte)
DEFINE_NEW_TUNABLE(externalPpsQualified, 1UL, setNewByte)
DEFINE_NEW_TUNABLE(surveyMinSeconds, 86400UL, setNewLong)
DEFINE_NEW_TUNABLE(positionAccuracyCm, 1000000UL, setNewLong)
#undef DEFINE_NEW_TUNABLE
bool setFixedCoordinate(const char* v, const char* name, int32_t& target) {
  if (!v || !*v) { printInvalidValue(name, "signed centimetres required"); return false; }
  const bool negative = *v == '-';
  const char* digits = v + (negative ? 1 : 0);
  if (!*digits) { printInvalidValue(name, "signed centimetres required"); return false; }
  for (const char* p = digits; *p; ++p) {
    if (*p < '0' || *p > '9') { printInvalidValue(name, "signed centimetres required"); return false; }
  }
  unsigned long magnitude = 0;
  if (!parseUnsignedLong(digits, magnitude) || magnitude > 700000000UL) {
    printInvalidValue(name, "range -700000000..700000000"); return false;
  }
  target = negative ? -(int32_t)magnitude : (int32_t)magnitude;
  return true;
}
#define DEFINE_FIXED_COORDINATE(FIELD) \
  void print_##FIELD(Print& out) { out.print((long)Tunables::FIELD); } \
  bool set_##FIELD(const char* v, bool&) { return setFixedCoordinate(v, #FIELD, Tunables::FIELD); }
DEFINE_FIXED_COORDINATE(fixedXcm)
DEFINE_FIXED_COORDINATE(fixedYcm)
DEFINE_FIXED_COORDINATE(fixedZcm)
#undef DEFINE_FIXED_COORDINATE
const TunableDescriptor REGISTRY[] = {
  { "opticalBlockedHigh", "see firmware settings guide", print_opticalBlockedHigh, set_opticalBlockedHigh, (uint8_t)offsetof(TunableConfig, opticalBlockedHigh), sizeof(Tunables::opticalBlockedHigh), &Tunables::opticalBlockedHigh },
  { "receiverProfile", "see firmware settings guide", print_receiverProfile, set_receiverProfile, (uint8_t)offsetof(TunableConfig, receiverProfile), sizeof(Tunables::receiverProfile), &Tunables::receiverProfile },
  { "receiverTimingMode", "see firmware settings guide", print_receiverTimingMode, set_receiverTimingMode, (uint8_t)offsetof(TunableConfig, receiverTimingMode), sizeof(Tunables::receiverTimingMode), &Tunables::receiverTimingMode },
  { "externalPpsQualified", "see firmware settings guide", print_externalPpsQualified, set_externalPpsQualified, (uint8_t)offsetof(TunableConfig, externalPpsQualified), sizeof(Tunables::externalPpsQualified), &Tunables::externalPpsQualified },
  { "surveyMinSeconds", "see firmware settings guide", print_surveyMinSeconds, set_surveyMinSeconds, (uint8_t)offsetof(TunableConfig, surveyMinSeconds), sizeof(Tunables::surveyMinSeconds), &Tunables::surveyMinSeconds },
  { "positionAccuracyCm", "see firmware settings guide", print_positionAccuracyCm, set_positionAccuracyCm, (uint8_t)offsetof(TunableConfig, positionAccuracyCm), sizeof(Tunables::positionAccuracyCm), &Tunables::positionAccuracyCm },
  { "fixedXcm", "see firmware settings guide", print_fixedXcm, set_fixedXcm, (uint8_t)offsetof(TunableConfig, fixedXcm), sizeof(Tunables::fixedXcm), &Tunables::fixedXcm },
  { "fixedYcm", "see firmware settings guide", print_fixedYcm, set_fixedYcm, (uint8_t)offsetof(TunableConfig, fixedYcm), sizeof(Tunables::fixedYcm), &Tunables::fixedYcm },
  { "fixedZcm", "see firmware settings guide", print_fixedZcm, set_fixedZcm, (uint8_t)offsetof(TunableConfig, fixedZcm), sizeof(Tunables::fixedZcm), &Tunables::fixedZcm },

  { PARAM_PPS_FAST_SHIFT, "range 1..15", printUIntPpsFastShift, setPpsFastShift, (uint8_t)offsetof(TunableConfig, ppsFastShift), sizeof(Tunables::ppsFastShift), &Tunables::ppsFastShift },
  { PARAM_PPS_SLOW_SHIFT, "range 1..15", printUIntPpsSlowShift, setPpsSlowShift, (uint8_t)offsetof(TunableConfig, ppsSlowShift), sizeof(Tunables::ppsSlowShift), &Tunables::ppsSlowShift },
  { PARAM_PPS_BLEND_LO_PPM, "range 0..20000", printUIntPpsBlendLoPpm, setPpsBlendLoPpm, (uint8_t)offsetof(TunableConfig, ppsBlendLoPpm), sizeof(Tunables::ppsBlendLoPpm), &Tunables::ppsBlendLoPpm },
  { PARAM_PPS_BLEND_HI_PPM, "range 1..20000", printUIntPpsBlendHiPpm, setPpsBlendHiPpm, (uint8_t)offsetof(TunableConfig, ppsBlendHiPpm), sizeof(Tunables::ppsBlendHiPpm), &Tunables::ppsBlendHiPpm },
  { PARAM_PPS_LOCK_R_PPM, "range 0..20000", printUIntPpsLockRppm, setPpsLockRppm, (uint8_t)offsetof(TunableConfig, ppsLockRppm), sizeof(Tunables::ppsLockRppm), &Tunables::ppsLockRppm },
  { PARAM_PPS_LOCK_MAD_TICKS, "range 0..20000", printUIntPpsLockMadTicks, setPpsLockMadTicks, (uint8_t)offsetof(TunableConfig, ppsLockMadTicks), sizeof(Tunables::ppsLockMadTicks), &Tunables::ppsLockMadTicks },
  { PARAM_PPS_LOCK_COUNT, "range 1..60", printUIntPpsLockCount, setPpsLockCount, (uint8_t)offsetof(TunableConfig, ppsLockCount), sizeof(Tunables::ppsLockCount), &Tunables::ppsLockCount },
  { PARAM_PPS_UNLOCK_R_PPM, "range 0..20000", printUIntPpsUnlockRppm, setPpsUnlockRppm, (uint8_t)offsetof(TunableConfig, ppsUnlockRppm), sizeof(Tunables::ppsUnlockRppm), &Tunables::ppsUnlockRppm },
  { PARAM_PPS_UNLOCK_MAD_TICKS, "range 0..20000", printUIntPpsUnlockMadTicks, setPpsUnlockMadTicks, (uint8_t)offsetof(TunableConfig, ppsUnlockMadTicks), sizeof(Tunables::ppsUnlockMadTicks), &Tunables::ppsUnlockMadTicks },
  { PARAM_PPS_UNLOCK_COUNT, "range 1..60", printUIntPpsUnlockCount, setPpsUnlockCount, (uint8_t)offsetof(TunableConfig, ppsUnlockCount), sizeof(Tunables::ppsUnlockCount), &Tunables::ppsUnlockCount },
  { PARAM_PPS_HOLDOVER_MS, "range 1..65535", printUIntPpsHoldoverMs, setPpsHoldoverMs, (uint8_t)offsetof(TunableConfig, ppsHoldoverMs), sizeof(Tunables::ppsHoldoverMs), &Tunables::ppsHoldoverMs },
  { PARAM_PPS_STALE_MS, "range 1..30000", printUIntPpsStaleMs, setPpsStaleMs, (uint8_t)offsetof(TunableConfig, ppsStaleMs), sizeof(Tunables::ppsStaleMs), &Tunables::ppsStaleMs },
  { PARAM_PPS_ISR_STALE_MS, "range 1..30000", printUIntPpsIsrStaleMs, setPpsIsrStaleMs, (uint8_t)offsetof(TunableConfig, ppsIsrStaleMs), sizeof(Tunables::ppsIsrStaleMs), &Tunables::ppsIsrStaleMs },
  { PARAM_PPS_CFG_REEMIT_DELAY_MS, "range 1..65535", printUIntPpsConfigReemitDelayMs, setPpsConfigReemitDelayMs, (uint8_t)offsetof(TunableConfig, ppsConfigReemitDelayMs), sizeof(Tunables::ppsConfigReemitDelayMs), &Tunables::ppsConfigReemitDelayMs },
  { PARAM_PPS_ACQUIRE_MIN_MS, "range 1..65535", printUIntPpsAcquireMinMs, setPpsAcquireMinMs, (uint8_t)offsetof(TunableConfig, ppsAcquireMinMs), sizeof(Tunables::ppsAcquireMinMs), &Tunables::ppsAcquireMinMs },
  { PARAM_PPS_METROLOGY_GRACE_MS, "range 1..86400000", printUIntPpsMetrologyGraceMs, setPpsMetrologyGraceMs, (uint8_t)offsetof(TunableConfig, ppsMetrologyGraceMs), sizeof(Tunables::ppsMetrologyGraceMs), &Tunables::ppsMetrologyGraceMs },
};

} // namespace

const TunableDescriptor* tunableRegistryBegin() {
  return &REGISTRY[0];
}

const TunableDescriptor* tunableRegistryEnd() {
  return &REGISTRY[0] + (sizeof(REGISTRY) / sizeof(REGISTRY[0]));
}

size_t tunableRegistryCount() {
  return sizeof(REGISTRY) / sizeof(REGISTRY[0]);
}

const TunableDescriptor* findTunableDescriptor(const char* cliName) {
  if (!cliName) return nullptr;
  for (const TunableDescriptor* it = tunableRegistryBegin(); it != tunableRegistryEnd(); ++it) {
    if (equalsIgnoreCaseAscii(cliName, it->cliName)) return it;
  }
  return nullptr;
}
