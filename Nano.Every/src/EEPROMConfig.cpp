#include "Config.h"

#include <EEPROM.h>
#include "EEPROMConfig.h"
#include "TunableRegistry.h"
#include "TimingReference.h"

#if defined(__AVR_ATmega4809__)
#include <avr/io.h>
#endif

namespace {

constexpr uint16_t EEPROM_RECORD_MAGIC = 0x5045U; // "EP" little-endian
constexpr uint16_t EEPROM_LAYOUT_ID = 0x0102U;    // explicit payload field order fingerprint
constexpr uint8_t EEPROM_COMMITTED_MARKER = 0xA5U;
constexpr uint8_t EEPROM_UNCOMMITTED_MARKER = 0x00U;

constexpr uint8_t HEADER_OFF_MAGIC = 0;
constexpr uint8_t HEADER_OFF_SCHEMA = 2;
constexpr uint8_t HEADER_OFF_PAYLOAD_LEN = 3;
constexpr uint8_t HEADER_OFF_LAYOUT_ID = 4;
constexpr uint8_t HEADER_OFF_SEQ = 6;
constexpr uint8_t HEADER_OFF_PAYLOAD_CRC = 10;
constexpr uint8_t HEADER_OFF_COMMITTED = 12;
constexpr uint8_t HEADER_OFF_RESERVED0 = 13;
constexpr uint8_t HEADER_OFF_RESERVED1 = 14;
constexpr uint8_t HEADER_OFF_RESERVED2 = 15;
constexpr uint8_t EEPROM_HEADER_SIZE = 16;

constexpr uint8_t LEGACY_PAYLOAD_SIZE = 30;
constexpr uint8_t EEPROM_PAYLOAD_SIZE = 54;

static_assert(sizeof(TunableConfig) <= 255U, "Config offsets must fit in a byte");
static_assert(EEPROM_HEADER_SIZE <= EEPROM_SLOT_SIZE, "EEPROM header must fit slot");
static_assert(EEPROM_PAYLOAD_SIZE <= EEPROM_SLOT_SIZE, "EEPROM payload must fit slot");
static_assert((uint16_t)EEPROM_HEADER_SIZE + (uint16_t)EEPROM_PAYLOAD_SIZE <= EEPROM_SLOT_SIZE,
              "EEPROM record must fit slot");

static uint32_t currentSeq = 0;
static EepromLoadDiag gLoadDiag = {'D', EepromSlotCode::Ncm, EepromSlotCode::Ncm,
                                    EEPROM_CONFIG_VERSION_CURRENT, 0U, false};

struct DecodedRecord {
  TunableConfig cfg;
  uint32_t seq;
  EepromSlotCode code;
  bool valid;
  uint8_t schema;
};

static __attribute__((noinline)) void writeU16LE(uint8_t* out, uint16_t value) {
  out[0] = (uint8_t)(value & 0xFFU);
  out[1] = (uint8_t)((value >> 8) & 0xFFU);
}

static __attribute__((noinline)) void writeU32LE(uint8_t* out, uint32_t value) {
  out[0] = (uint8_t)(value & 0xFFU);
  out[1] = (uint8_t)((value >> 8) & 0xFFU);
  out[2] = (uint8_t)((value >> 16) & 0xFFU);
  out[3] = (uint8_t)((value >> 24) & 0xFFU);
}

static __attribute__((noinline)) uint16_t readU16LE(const uint8_t* in) {
  return (uint16_t)in[0] | ((uint16_t)in[1] << 8);
}

static __attribute__((noinline)) uint32_t readU32LE(const uint8_t* in) {
  return (uint32_t)in[0]
       | ((uint32_t)in[1] << 8)
       | ((uint32_t)in[2] << 16)
       | ((uint32_t)in[3] << 24);
}

// Explicit on-device field order. Offsets locate individual integer fields
// in RAM, so padding, seq and crc16 never enter the payload. Sharing this map
// between the two directions keeps the AVR codec small enough for all targets.
struct PayloadField {
  uint8_t offset;
  uint8_t width;
};

#define FIELD(name) {offsetof(TunableConfig, name), sizeof(TunableConfig::name)}
constexpr PayloadField payloadFields[] = {
  FIELD(ppsFastShift), FIELD(ppsSlowShift),
  FIELD(ppsBlendLoPpm), FIELD(ppsBlendHiPpm),
  FIELD(ppsLockRppm), FIELD(ppsLockMadTicks),
  FIELD(ppsUnlockRppm), FIELD(ppsUnlockMadTicks),
  FIELD(ppsLockCount), FIELD(ppsUnlockCount),
  FIELD(ppsHoldoverMs), FIELD(ppsStaleMs), FIELD(ppsIsrStaleMs),
  FIELD(ppsConfigReemitDelayMs), FIELD(ppsAcquireMinMs), FIELD(ppsMetrologyGraceMs),
  // Schema 7 appends the optical and receiver fields to the v6 prefix.
  FIELD(opticalBlockedHigh), FIELD(receiverProfile), FIELD(receiverTimingMode),
  FIELD(externalPpsQualified), FIELD(surveyMinSeconds), FIELD(positionAccuracyCm),
  FIELD(fixedXcm), FIELD(fixedYcm), FIELD(fixedZcm)
};
#undef FIELD

constexpr size_t payloadSize(size_t count) {
  return count ? payloadFields[count - 1].width + payloadSize(count - 1) : 0;
}
static_assert(payloadSize(16) == LEGACY_PAYLOAD_SIZE, "v6 payload size");
static_assert(payloadSize(sizeof payloadFields / sizeof payloadFields[0]) == EEPROM_PAYLOAD_SIZE,
              "v7 payload size");

// Reversing a big-endian integer works in either direction.
static void copyLittleEndianField(uint8_t* dst, const uint8_t* src, uint8_t width) {
#if __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
  for (uint8_t i = 0; i < width; ++i) dst[i] = src[width - 1 - i];
#else
  memcpy(dst, src, width);
#endif
}

static void encodePayload(const TunableConfig& cfg, uint8_t* payload) {
  for (const auto& field : payloadFields) {
    const uint8_t* value = reinterpret_cast<const uint8_t*>(&cfg) + field.offset;
    copyLittleEndianField(payload, value, field.width);
    payload += field.width;
  }
}

static void decodePayload(const uint8_t* payload, TunableConfig& cfg, bool legacy) {
  cfg = {};
  cfg.opticalBlockedHigh = 1;
  cfg.positionAccuracyCm = 500;
  cfg.surveyMinSeconds = 600;
  const uint8_t* end = payload + (legacy ? LEGACY_PAYLOAD_SIZE : EEPROM_PAYLOAD_SIZE);
  for (const auto& field : payloadFields) {
    if (payload == end) break;
    uint8_t* value = reinterpret_cast<uint8_t*>(&cfg) + field.offset;
    copyLittleEndianField(value, payload, field.width);
    payload += field.width;
  }
}

} // namespace

bool validateConfig(const TunableConfig& cfg) {
  if (cfg.opticalBlockedHigh > 1 || cfg.receiverProfile > GNSS_TARGET_MAX_M8Q ||
      cfg.receiverTimingMode > 2 || cfg.externalPpsQualified > 1) return false;
  if (!cfg.surveyMinSeconds || cfg.surveyMinSeconds > 86400 || !cfg.positionAccuracyCm || cfg.positionAccuracyCm > 1000000) return false;
  if (cfg.fixedXcm < -700000000L || cfg.fixedXcm > 700000000L || cfg.fixedYcm < -700000000L || cfg.fixedYcm > 700000000L || cfg.fixedZcm < -700000000L || cfg.fixedZcm > 700000000L) return false;
  // Navigation-only and unconfigured profiles cannot claim surveyed timing.
  if (cfg.receiverTimingMode && !gnssSupportsSurveyAndFixed(cfg.receiverProfile)) return false;
  if (cfg.receiverTimingMode == 2 && !cfg.fixedXcm && !cfg.fixedYcm && !cfg.fixedZcm) return false;

  if (cfg.ppsFastShift < PPS_SHIFT_MIN || cfg.ppsFastShift > PPS_SHIFT_MAX) return false;
  if (cfg.ppsSlowShift < PPS_SHIFT_MIN || cfg.ppsSlowShift > PPS_SHIFT_MAX) return false;
  if (cfg.ppsSlowShift < cfg.ppsFastShift) return false;

  if (cfg.ppsBlendHiPpm <= cfg.ppsBlendLoPpm) return false;
  if (cfg.ppsBlendHiPpm > 20000U || cfg.ppsBlendLoPpm > 20000U) return false;

  if (cfg.ppsLockRppm > 20000U || cfg.ppsUnlockRppm > 20000U) return false;
  if (cfg.ppsUnlockRppm < cfg.ppsLockRppm) return false;

  if (cfg.ppsLockMadTicks > 20000U || cfg.ppsUnlockMadTicks > 20000U) return false;
  if (cfg.ppsUnlockMadTicks < cfg.ppsLockMadTicks) return false;

  if (cfg.ppsLockCount < PPS_LOCK_COUNT_MIN || cfg.ppsLockCount > PPS_LOCK_COUNT_MAX) return false;
  if (cfg.ppsUnlockCount < 1U || cfg.ppsUnlockCount > PPS_LOCK_COUNT_MAX) return false;

  if (cfg.ppsHoldoverMs == 0U) return false;
  if (cfg.ppsStaleMs == 0U || cfg.ppsStaleMs > 30000U) return false;
  if (cfg.ppsIsrStaleMs == 0U || cfg.ppsIsrStaleMs > 30000U) return false;
  if (cfg.ppsConfigReemitDelayMs == 0U) return false;
  if (cfg.ppsAcquireMinMs == 0U) return false;
  if (cfg.ppsMetrologyGraceMs == 0U || cfg.ppsMetrologyGraceMs > 86400000UL) return false;

  return true;
}

namespace {

static bool isSeqNewer(uint32_t a, uint32_t b) {
  return (int32_t)(a - b) > 0;
}

static __attribute__((noinline)) void eepromWaitReady() {
  // Mapped EEPROM reads stall the CPU during NVM erase/write on ATmega4809.
  // Poll with interrupts left enabled, and keep the foreground RX ring moving
  // throughout a save, including between byte operations that need no wait.
  referenceDrainRx();
#if defined(__AVR_ATmega4809__) || defined(EEPROM_CONFIG_HOST_NVMCTRL)
  while (NVMCTRL.STATUS & (NVMCTRL_EEBUSY_bm | NVMCTRL_FBUSY_bm)) {
    referenceDrainRx();
  }
#endif
}

static uint8_t eepromReadByte(int addr) {
  eepromWaitReady();
  return EEPROM.read(addr);
}

static void eepromUpdateByte(int addr, uint8_t value) {
  // Arduino EEPROM.update also performs a mapped read before comparing.
  eepromWaitReady();
  EEPROM.update(addr, value);
}

static void eepromReadBytes(uint8_t addr, uint8_t* out, uint8_t len) {
  for (uint8_t i = 0; i < len; ++i) {
    out[i] = eepromReadByte((int)addr + (int)i);
  }
}

// Both journals publish only after the inactive record passes readback.
static bool setMarker(uint8_t address, uint8_t value) {
  eepromUpdateByte(address, value);
  return eepromReadByte(address) == value;
}

static bool writeVerified(uint8_t address, const uint8_t* bytes, uint8_t length) {
  for (uint8_t i = 0; i < length; ++i) {
    eepromUpdateByte(address + i, bytes[i]);
  }
  for (uint8_t i = 0; i < length; ++i) {
    if (eepromReadByte(address + i) != bytes[i]) return false;
  }
  return true;
}

static uint16_t recordCrc(uint8_t* header, const uint8_t* payload, uint8_t len) {
  // Protect the sequence and schema too, not just values. Commit is published last.
  uint8_t bytes[EEPROM_HEADER_SIZE + EEPROM_PAYLOAD_SIZE] = {};
  memcpy(bytes, header, 12); bytes[10]=bytes[11]=0;
  memcpy(bytes + EEPROM_HEADER_SIZE, payload, len);
  return computeCRC16(bytes, EEPROM_HEADER_SIZE + len);
}

static DecodedRecord readRecordAt(uint8_t addr) {
  DecodedRecord out = {};
  out.code = EepromSlotCode::Ncm;

  uint8_t header[EEPROM_HEADER_SIZE];
  uint8_t payload[EEPROM_PAYLOAD_SIZE];
  eepromReadBytes(addr, header, EEPROM_HEADER_SIZE);

  if (readU16LE(header + HEADER_OFF_MAGIC) != EEPROM_RECORD_MAGIC) {
    out.code = EepromSlotCode::Mag;
    return out;
  }
  if (header[HEADER_OFF_COMMITTED] != EEPROM_COMMITTED_MARKER) {
    out.code = EepromSlotCode::Ncm;
    return out;
  }

  const bool legacy = header[HEADER_OFF_SCHEMA] == EEPROM_CONFIG_VERSION_EXPLICIT_V1;
  out.schema = header[HEADER_OFF_SCHEMA];
  if (!legacy && out.schema != EEPROM_CONFIG_VERSION_CURRENT) {
    out.code = EepromSlotCode::Ver;
    return out;
  }
  if (header[HEADER_OFF_PAYLOAD_LEN] != (legacy ? LEGACY_PAYLOAD_SIZE : EEPROM_PAYLOAD_SIZE)) {
    out.code = EepromSlotCode::Len;
    return out;
  }
  if (readU16LE(header + HEADER_OFF_LAYOUT_ID) != (legacy ? 0x0101U : EEPROM_LAYOUT_ID)) {
    out.code = EepromSlotCode::Lay;
    return out;
  }

  const uint8_t payloadLen = legacy ? LEGACY_PAYLOAD_SIZE : EEPROM_PAYLOAD_SIZE;
  eepromReadBytes((uint8_t)(addr + EEPROM_HEADER_SIZE), payload, payloadLen);
  const uint16_t expectedCrc = readU16LE(header + HEADER_OFF_PAYLOAD_CRC);
  const uint16_t actualCrc = legacy ? computeCRC16(payload, payloadLen) : recordCrc(header, payload, payloadLen);
  if (actualCrc != expectedCrc) {
    out.code = EepromSlotCode::Crc;
    return out;
  }

  decodePayload(payload, out.cfg, legacy);
  if (!validateConfig(out.cfg)) {
    out.code = EepromSlotCode::Sem;
    return out;
  }

  out.seq = readU32LE(header + HEADER_OFF_SEQ);
  out.cfg.seq = out.seq;
  out.valid = true;
  out.code = legacy ? EepromSlotCode::Legacy : EepromSlotCode::Ok;
  return out;
}

} // namespace

uint16_t computeCRC16(const uint8_t* data, size_t len) {
  uint16_t crc = 0x0000;
  while (len--) {
    crc ^= (uint16_t)(*data++ << 8);
    for (uint8_t i = 0; i < 8; i++) {
      crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : (crc << 1);
    }
  }
  return crc;
}

namespace {
// Three 16-byte slots above both v7 records and the legacy migration area.
// V1 uses eight bytes: tag, sequence, signed Hz offset, CRC16, commit.
constexpr uint8_t checkpointBase = 208;
constexpr uint8_t checkpointStride = 16;
constexpr uint8_t checkpointCrc = 5;
constexpr uint8_t checkpointCommit = 7;
constexpr uint16_t checkpointTag = 0x3150; // P1, external 16 MHz clock
constexpr uint16_t maxOffsetHz = 20000;
constexpr bool checkpointSupported = USE_EXTCLK_MAIN && MAIN_CLOCK_HZ == 16000000UL;
static_assert(EEPROM_SLOT_NANO_B_ADDR + EEPROM_HEADER_SIZE + EEPROM_PAYLOAD_SIZE <= checkpointBase,
              "EEPROM settings overlap frequency journal");
static_assert(checkpointBase + PPS_CHECKPOINT_SLOTS * checkpointStride <= 256,
              "EEPROM frequency journal exceeds ATmega4809 capacity");

uint8_t checkpointSequence;
uint8_t validCheckpoints;
uint8_t nextCheckpointAddress = checkpointBase;

uint8_t followingCheckpoint(uint8_t address) {
  constexpr uint8_t last = checkpointBase + (PPS_CHECKPOINT_SLOTS - 1) * checkpointStride;
  return address == last ? checkpointBase : address + checkpointStride;
}
} // namespace

uint8_t validPpsCheckpoints() { return validCheckpoints; }

uint32_t loadPpsCheckpointHz() {
  validCheckpoints = 0;
  uint8_t firstMissing = 0;
  checkpointSequence = 0;
  nextCheckpointAddress = checkpointBase;
  if (!checkpointSupported || gLoadDiag.writeProtected) return 0;

  uint32_t newestHz = 0;
  for (uint8_t i = 0; i < PPS_CHECKPOINT_SLOTS; ++i) {
    const uint8_t address = checkpointBase + i * checkpointStride;
    uint8_t bytes[checkpointCommit + 1];
    eepromReadBytes(address, bytes, sizeof bytes);
    const int16_t offset = int16_t(readU16LE(bytes + 3));
    if (bytes[checkpointCommit] != EEPROM_COMMITTED_MARKER ||
        readU16LE(bytes) != checkpointTag ||
        readU16LE(bytes + checkpointCrc) != computeCRC16(bytes, checkpointCrc) ||
        offset < -int16_t(maxOffsetHz) || offset > int16_t(maxOffsetHz)) {
      if (!firstMissing) firstMissing = address;
      continue;
    }
    ++validCheckpoints;
    // Rank valid records across sequence rollover, including 255 -> 0.
    if (newestHz && int8_t(bytes[2] - checkpointSequence) <= 0) continue;
    newestHz = MAIN_CLOCK_HZ + offset;
    checkpointSequence = bytes[2];
    nextCheckpointAddress = followingCheckpoint(address);
  }
  // Restore redundancy before rotating over any valid record.
  if (firstMissing) nextCheckpointAddress = firstMissing;
  return newestHz;
}

bool savePpsCheckpointHz(uint32_t hz) {
  if (!checkpointSupported || gLoadDiag.writeProtected ||
      hz < MAIN_CLOCK_HZ - maxOffsetHz || hz > MAIN_CLOCK_HZ + maxOffsetHz) return false;
  uint8_t bytes[checkpointCommit];
  writeU16LE(bytes, checkpointTag);
  bytes[2] = checkpointSequence + 1;
  writeU16LE(bytes + 3, uint16_t(hz - MAIN_CLOCK_HZ));
  writeU16LE(bytes + checkpointCrc, computeCRC16(bytes, checkpointCrc));

  const uint8_t marker = nextCheckpointAddress + checkpointCommit;
  const bool committed = setMarker(marker, EEPROM_UNCOMMITTED_MARKER) &&
                         writeVerified(nextCheckpointAddress, bytes, sizeof bytes) &&
                         setMarker(marker, EEPROM_COMMITTED_MARKER);
  // A failed write may have invalidated a previously good slot.
  loadPpsCheckpointHz();
  return committed;
}

const EepromLoadDiag& getEepromLoadDiag() {
  TunableConfig ignored;
  loadConfig(ignored);
  return gLoadDiag;
}

uint32_t configSequence() { return currentSeq; }

TunableConfig getCurrentConfig() {
  TunableConfig cfg = {};
  for (const TunableDescriptor* it = tunableRegistryBegin(); it != tunableSettingsEnd(); ++it) {
    if (!it->runtimeValue) continue;
    memcpy((uint8_t*)&cfg + it->configOffset, it->runtimeValue, it->valueSize);
  }
  cfg.receiverProfile = Tunables::receiverProfile;
  cfg.seq = currentSeq;
  return cfg;
}

void applyConfig(const TunableConfig &cfg) {
  for (const TunableDescriptor* it = tunableRegistryBegin(); it != tunableSettingsEnd(); ++it) {
    if (!it->runtimeValue) continue;
    memcpy(it->runtimeValue, (const uint8_t*)&cfg + it->configOffset, it->valueSize);
  }

  // A prior build may have saved survey or fixed mode for a timing receiver.
  if (!gnssSupportsSurveyAndFixed(Tunables::receiverProfile)) Tunables::receiverTimingMode = 0;
  Tunables::normalizePpsTunables();
}

bool loadConfig(TunableConfig &out) {
  DecodedRecord a = readRecordAt(EEPROM_SLOT_NANO_A_ADDR);
  DecodedRecord b = readRecordAt(EEPROM_SLOT_NANO_B_ADDR);

  // Slot 64 overlaps v7 slot A; protect an unknown committed record there
  // even when a valid v7 record exists at 128.
  const uint8_t oldBVersion = eepromReadByte(64 + HEADER_OFF_SCHEMA);
  const bool oldBFuture = eepromReadByte(64 + HEADER_OFF_MAGIC) == (EEPROM_RECORD_MAGIC & 0xFFU)
      && eepromReadByte(64 + HEADER_OFF_MAGIC + 1) == (EEPROM_RECORD_MAGIC >> 8)
      && eepromReadByte(64 + HEADER_OFF_COMMITTED) == EEPROM_COMMITTED_MARKER
      && oldBVersion != EEPROM_CONFIG_VERSION_EXPLICIT_V1
      && oldBVersion != EEPROM_CONFIG_VERSION_CURRENT;
  gLoadDiag.writeProtected = a.code == EepromSlotCode::Ver || b.code == EepromSlotCode::Ver || oldBFuture;
  const bool hasCurrent = (a.valid && a.schema == EEPROM_CONFIG_VERSION_CURRENT) || (b.valid && b.schema == EEPROM_CONFIG_VERSION_CURRENT);
  if (hasCurrent) {
    if (a.schema != EEPROM_CONFIG_VERSION_CURRENT) a.valid = false;
    if (b.schema != EEPROM_CONFIG_VERSION_CURRENT) b.valid = false;
  } else if (!gLoadDiag.writeProtected) {
    b = readRecordAt(64); // v6 slot B; never write here during migration.
    // A committed future record in the legacy second slot overlaps the new
    // first slot. Protect it just as we protect future records at 0 and 128.
    if (b.code == EepromSlotCode::Ver) gLoadDiag.writeProtected = true;
    if (b.schema != EEPROM_CONFIG_VERSION_EXPLICIT_V1) b.valid = false;
  }
  gLoadDiag.loadedSchema = hasCurrent ? EEPROM_CONFIG_VERSION_CURRENT : EEPROM_CONFIG_VERSION_EXPLICIT_V1;
  gLoadDiag.migrationPending = !hasCurrent && (a.valid || b.valid);
  gLoadDiag.source = 'D';
  gLoadDiag.slotA = a.code;
  gLoadDiag.slotB = b.code;
  gLoadDiag.schema = EEPROM_CONFIG_VERSION_CURRENT;
  gLoadDiag.sequence = 0U;
  gLoadDiag.hasSequence = false;

  if (a.valid || b.valid) {
    const bool useB = b.valid && (!a.valid || isSeqNewer(b.seq, a.seq));
    const DecodedRecord& active = useB ? b : a;
    out = active.cfg;
    currentSeq = active.seq;
    gLoadDiag.source = useB ? 'B' : 'A';
    gLoadDiag.sequence = currentSeq;
    gLoadDiag.hasSequence = true;
    return true;
  }

  currentSeq = 0U;
  gLoadDiag.loadedSchema = 0;
  gLoadDiag.migrationPending = false;
  return false;
}

static bool saveRecord(TunableConfig cfg, bool force) {
  TunableConfig saved;
  const bool hasSaved = loadConfig(saved);
  if (gLoadDiag.writeProtected && !force) return false;
  uint8_t payload[EEPROM_PAYLOAD_SIZE];
  encodePayload(cfg, payload);
  if (!validateConfig(cfg)) {
    return false;
  }

  if (hasSaved && !force && !gLoadDiag.migrationPending) {
    uint8_t oldPayload[EEPROM_PAYLOAD_SIZE]; encodePayload(saved, oldPayload);
    if (memcmp(payload, oldPayload, EEPROM_PAYLOAD_SIZE) == 0) return true;
  }
  // Only loadConfig ranks records. A legacy sequence is outside its CRC
  // and must never displace the sole valid current record. Migration always
  // writes at 128, clear of both v6 slots at 0 and 64.
  const uint8_t addr = gLoadDiag.migrationPending || gLoadDiag.source == 'A'
                       ? EEPROM_SLOT_NANO_B_ADDR : EEPROM_SLOT_NANO_A_ADDR;
  const uint32_t nextSeq = currentSeq + 1U;

  uint8_t header[EEPROM_HEADER_SIZE] = {};
  writeU16LE(header + HEADER_OFF_MAGIC, EEPROM_RECORD_MAGIC);
  header[HEADER_OFF_SCHEMA] = EEPROM_CONFIG_VERSION_CURRENT;
  header[HEADER_OFF_PAYLOAD_LEN] = EEPROM_PAYLOAD_SIZE;
  writeU16LE(header + HEADER_OFF_LAYOUT_ID, EEPROM_LAYOUT_ID);
  writeU32LE(header + HEADER_OFF_SEQ, nextSeq);
  writeU16LE(header + HEADER_OFF_PAYLOAD_CRC, recordCrc(header, payload, EEPROM_PAYLOAD_SIZE));
  header[HEADER_OFF_COMMITTED] = EEPROM_UNCOMMITTED_MARKER;
  header[HEADER_OFF_RESERVED0] = 0U;
  header[HEADER_OFF_RESERVED1] = 0U;
  header[HEADER_OFF_RESERVED2] = 0U;

  // Invalidate FIRST, before changing even a sequence/header byte. The other
  // valid slot remains untouched if power fails or this slot cannot be written.
  const uint8_t marker = addr + HEADER_OFF_COMMITTED;
  if (!setMarker(marker, EEPROM_UNCOMMITTED_MARKER) ||
      !writeVerified(addr, header, EEPROM_HEADER_SIZE) ||
      !writeVerified(addr + EEPROM_HEADER_SIZE, payload, EEPROM_PAYLOAD_SIZE) ||
      !setMarker(marker, EEPROM_COMMITTED_MARKER)) return false;
  currentSeq = nextSeq;
  return true;
}

bool saveConfig(TunableConfig cfg) { return saveRecord(cfg, false); }

bool migrateEepromConfig() {
  TunableConfig cfg;
  if (!loadConfig(cfg)) return false;
  return !gLoadDiag.migrationPending || saveRecord(cfg, false);
}

bool factoryResetConfig(const TunableConfig& defaults) {
  // Explicit reset permits replacing an unsupported schema. Commit defaults to
  // the inactive record first. A failed second write leaves durable defaults.
  if (!saveRecord(defaults, true)) return false;
  (void)saveRecord(defaults, true);
  return true;
}

bool repairEeprom() {
  TunableConfig saved;
  if (!loadConfig(saved) || gLoadDiag.writeProtected) return false;
  if (gLoadDiag.slotA == EepromSlotCode::Ok && gLoadDiag.slotB == EepromSlotCode::Ok) return true;
  return saveRecord(saved, true);
}
