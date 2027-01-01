#include "TunableRegistry.h"

#include "PendulumCommands.h"
#include "PendulumProtocol.h"
#include "SerialParser.h"

#include "StringCase.h"

namespace {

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

bool setFixedCoordinate(const char* v, int32_t& target) {
  if (!v || !*v) { sendStatus(StatusCode::InvalidValue, "signed centimetres required"); return false; }
  const bool negative = *v == '-';
  const char* digits = v + (negative ? 1 : 0);
  if (!*digits) { sendStatus(StatusCode::InvalidValue, "signed centimetres required"); return false; }
  for (const char* p = digits; *p; ++p) {
    if (*p < '0' || *p > '9') { sendStatus(StatusCode::InvalidValue, "signed centimetres required"); return false; }
  }
  unsigned long magnitude = 0;
  if (!parseUnsignedLong(digits, magnitude) || magnitude > 700000000UL) {
    sendStatus(StatusCode::InvalidValue, "range -700000000..700000000"); return false;
  }
  target = negative ? -(int32_t)magnitude : (int32_t)magnitude;
  return true;
}

// Keep CLI help, parsing and the EEPROM field map on the same registry row.
constexpr char settingsGuide[] = "see firmware settings guide";
#define TUNABLE(NAME, HELP, FIELD, MIN, MAX, RULE) \
  { NAME, HELP, uint8_t(offsetof(TunableConfig, FIELD)), sizeof(Tunables::FIELD), \
    &Tunables::FIELD, MAX, MIN, TunableDescriptor::SetRule::RULE }
const TunableDescriptor REGISTRY[] = {
  TUNABLE("opticalBlockedHigh", settingsGuide, opticalBlockedHigh, 0, 1, Ordinary),
  // Preserve the settings wire position and EEPROM slot without a mutable target.
  { "receiverProfile", "read-only (compiled target)", offsetof(TunableConfig, receiverProfile),
    sizeof(TunableConfig::receiverProfile), nullptr, GNSS_TARGET_MAX_M8Q, 0, TunableDescriptor::SetRule::Receiver },
  TUNABLE("receiverTimingMode", settingsGuide, receiverTimingMode, 0, 2, Ordinary),
  TUNABLE("externalPpsQualified", settingsGuide, externalPpsQualified, 0, 1, Ordinary),
  TUNABLE("surveyMinSeconds", settingsGuide, surveyMinSeconds, 0, 86400, Ordinary),
  TUNABLE("positionAccuracyCm", settingsGuide, positionAccuracyCm, 0, 1000000, Ordinary),
  TUNABLE("fixedXcm", settingsGuide, fixedXcm, 0, 0, Coordinate),
  TUNABLE("fixedYcm", settingsGuide, fixedYcm, 0, 0, Coordinate),
  TUNABLE("fixedZcm", settingsGuide, fixedZcm, 0, 0, Coordinate),

  TUNABLE(PARAM_PPS_FAST_SHIFT, "range 1..15", ppsFastShift, 1, 15, Ordinary),
  TUNABLE(PARAM_PPS_SLOW_SHIFT, "range 1..15", ppsSlowShift, 1, 15, Ordinary),
  TUNABLE(PARAM_PPS_BLEND_LO_PPM, "range 0..20000", ppsBlendLoPpm, 0, 20000, Ordinary),
  TUNABLE(PARAM_PPS_BLEND_HI_PPM, "range 1..20000", ppsBlendHiPpm, 1, 20000, Ordinary),
  TUNABLE(PARAM_PPS_LOCK_R_PPM, "range 0..20000", ppsLockRppm, 0, 20000, Retune),
  TUNABLE(PARAM_PPS_LOCK_MAD_TICKS, "range 0..20000", ppsLockMadTicks, 0, 20000, Retune),
  TUNABLE(PARAM_PPS_LOCK_COUNT, "range 1..60", ppsLockCount, PPS_LOCK_COUNT_MIN, PPS_LOCK_COUNT_MAX, LockCount),
  TUNABLE(PARAM_PPS_UNLOCK_R_PPM, "range 0..20000", ppsUnlockRppm, 0, 20000, Retune),
  TUNABLE(PARAM_PPS_UNLOCK_MAD_TICKS, "range 0..20000", ppsUnlockMadTicks, 0, 20000, Retune),
  TUNABLE(PARAM_PPS_UNLOCK_COUNT, "range 1..60", ppsUnlockCount, 1, 60, Retune),
  TUNABLE(PARAM_PPS_HOLDOVER_MS, "range 1..65535", ppsHoldoverMs, 1, 65535, Retune),
  TUNABLE(PARAM_PPS_STALE_MS, "range 1..30000", ppsStaleMs, 1, 30000, Retune),
  TUNABLE(PARAM_PPS_ISR_STALE_MS, "range 1..30000", ppsIsrStaleMs, 1, 30000, Retune),
  TUNABLE(PARAM_PPS_CFG_REEMIT_DELAY_MS, "range 1..65535", ppsConfigReemitDelayMs, 1, 65535, Retune),
  TUNABLE(PARAM_PPS_ACQUIRE_MIN_MS, "range 1..65535", ppsAcquireMinMs, 1, 65535, Retune),
  TUNABLE(PARAM_PPS_METROLOGY_GRACE_MS, "read-only (retired)", ppsMetrologyGraceMs, 1, 86400000, Retired),
  // Session controls follow the frozen settings prefix.
  { "verbosity", "0 quiet, 1 normal, 2 full", 0, sizeof(Tunables::verbosity), &Tunables::verbosity,
    Tunables::VERBOSITY_FULL, 0, TunableDescriptor::SetRule::Ordinary },
};
#undef TUNABLE

} // namespace

int32_t TunableDescriptor::currentValue() const {
  if (rule == SetRule::Receiver) return Tunables::receiverProfile;
  // All permitted unsigned values fit int32_t. Coordinates are signed.
  if (rule == SetRule::Coordinate) return *static_cast<const int32_t*>(runtimeValue);
  if (valueSize == 1) return *static_cast<const uint8_t*>(runtimeValue);
  if (valueSize == 2) return *static_cast<const uint16_t*>(runtimeValue);
  return *static_cast<const uint32_t*>(runtimeValue);
}

bool TunableDescriptor::parseAndSet(const char* value, bool& tuningChanged) const {
  if (rule == SetRule::Coordinate) {
    return setFixedCoordinate(value, *static_cast<int32_t*>(runtimeValue));
  }
  if (rule == SetRule::Receiver) {
    sendStatus(StatusCode::InvalidValue, validationText);
    return false;
  }
  if (rule == SetRule::Retired) {
    sendStatus(StatusCode::InvalidValue, "inactive: metrology export retired");
    return false;
  }
  unsigned long parsed = 0;
  const bool numeric = parseUnsignedLong(value, parsed);
  if (!numeric || parsed < minimum || parsed > maximum) {
    const char* detail = validationText;
    if (rule == SetRule::LockCount) {
      detail = numeric ? "must be in range 1..60" : "expected unsigned integer";
    } else if (validationText == settingsGuide) {
      // These settings share a help pointer and the generic range reply.
      detail = "value out of range";
    }
    sendStatus(StatusCode::InvalidValue, detail);
    return false;
  }
  if (valueSize == 1) *static_cast<uint8_t*>(runtimeValue) = uint8_t(parsed);
  else if (valueSize == 2) *static_cast<uint16_t*>(runtimeValue) = uint16_t(parsed);
  else *static_cast<uint32_t*>(runtimeValue) = uint32_t(parsed);
  if (rule == SetRule::Retune || rule == SetRule::LockCount) tuningChanged = true;
  return true;
}

const TunableDescriptor* tunableRegistryBegin() {
  return &REGISTRY[0];
}

const TunableDescriptor* tunableRegistryEnd() {
  return &REGISTRY[0] + (sizeof(REGISTRY) / sizeof(REGISTRY[0]));
}

const TunableDescriptor* tunableSettingsEnd() {
  constexpr size_t sessionControls = 1; // verbosity
  return tunableRegistryEnd() - sessionControls;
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
