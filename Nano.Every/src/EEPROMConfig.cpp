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

constexpr uint8_t PAYLOAD_OFF_FAST_SHIFT = 0;
constexpr uint8_t PAYLOAD_OFF_SLOW_SHIFT = 1;
constexpr uint8_t PAYLOAD_OFF_BLEND_LO = 2;
constexpr uint8_t PAYLOAD_OFF_BLEND_HI = 4;
constexpr uint8_t PAYLOAD_OFF_LOCK_RPPM = 6;
constexpr uint8_t PAYLOAD_OFF_LOCK_MAD = 8;
constexpr uint8_t PAYLOAD_OFF_UNLOCK_RPPM = 10;
constexpr uint8_t PAYLOAD_OFF_UNLOCK_MAD = 12;
constexpr uint8_t PAYLOAD_OFF_LOCK_COUNT = 14;
constexpr uint8_t PAYLOAD_OFF_UNLOCK_COUNT = 15;
constexpr uint8_t PAYLOAD_OFF_HOLDOVER_MS = 16;
constexpr uint8_t PAYLOAD_OFF_STALE_MS = 18;
constexpr uint8_t PAYLOAD_OFF_ISR_STALE_MS = 20;
constexpr uint8_t PAYLOAD_OFF_CFG_REEMIT_MS = 22;
constexpr uint8_t PAYLOAD_OFF_ACQUIRE_MIN_MS = 24;
constexpr uint8_t PAYLOAD_OFF_METROLOGY_GRACE_MS = 26;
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

static void encodePayload(const TunableConfig& cfg, uint8_t* payloadOut) {
  writeU32LE(payloadOut + 50, (uint32_t)cfg.fixedZcm);
  writeU32LE(payloadOut + 46, (uint32_t)cfg.fixedYcm);
  writeU32LE(payloadOut + 42, (uint32_t)cfg.fixedXcm);
  writeU32LE(payloadOut + 38, (uint32_t)cfg.positionAccuracyCm);
  writeU32LE(payloadOut + 34, (uint32_t)cfg.surveyMinSeconds);
  payloadOut[33] = cfg.externalPpsQualified;
  payloadOut[32] = cfg.receiverTimingMode;
  payloadOut[31] = cfg.receiverProfile;
  payloadOut[30] = cfg.opticalBlockedHigh;
  payloadOut[PAYLOAD_OFF_FAST_SHIFT] = cfg.ppsFastShift;
  payloadOut[PAYLOAD_OFF_SLOW_SHIFT] = cfg.ppsSlowShift;
  writeU16LE(payloadOut + PAYLOAD_OFF_BLEND_LO, cfg.ppsBlendLoPpm);
  writeU16LE(payloadOut + PAYLOAD_OFF_BLEND_HI, cfg.ppsBlendHiPpm);
  writeU16LE(payloadOut + PAYLOAD_OFF_LOCK_RPPM, cfg.ppsLockRppm);
  writeU16LE(payloadOut + PAYLOAD_OFF_LOCK_MAD, cfg.ppsLockMadTicks);
  writeU16LE(payloadOut + PAYLOAD_OFF_UNLOCK_RPPM, cfg.ppsUnlockRppm);
  writeU16LE(payloadOut + PAYLOAD_OFF_UNLOCK_MAD, cfg.ppsUnlockMadTicks);
  payloadOut[PAYLOAD_OFF_LOCK_COUNT] = cfg.ppsLockCount;
  payloadOut[PAYLOAD_OFF_UNLOCK_COUNT] = cfg.ppsUnlockCount;
  writeU16LE(payloadOut + PAYLOAD_OFF_HOLDOVER_MS, cfg.ppsHoldoverMs);
  writeU16LE(payloadOut + PAYLOAD_OFF_STALE_MS, cfg.ppsStaleMs);
  writeU16LE(payloadOut + PAYLOAD_OFF_ISR_STALE_MS, cfg.ppsIsrStaleMs);
  writeU16LE(payloadOut + PAYLOAD_OFF_CFG_REEMIT_MS, cfg.ppsConfigReemitDelayMs);
  writeU16LE(payloadOut + PAYLOAD_OFF_ACQUIRE_MIN_MS, cfg.ppsAcquireMinMs);
  writeU32LE(payloadOut + PAYLOAD_OFF_METROLOGY_GRACE_MS, cfg.ppsMetrologyGraceMs);
}

static void decodePayload(const uint8_t* payload, TunableConfig& cfgOut, bool legacy) {
  cfgOut = {};
  cfgOut.fixedZcm = legacy ? 0 : (int32_t)readU32LE(payload + 50);
  cfgOut.fixedYcm = legacy ? 0 : (int32_t)readU32LE(payload + 46);
  cfgOut.fixedXcm = legacy ? 0 : (int32_t)readU32LE(payload + 42);
  cfgOut.positionAccuracyCm = legacy ? 500 : (uint32_t)readU32LE(payload + 38);
  cfgOut.surveyMinSeconds = legacy ? 600 : (uint32_t)readU32LE(payload + 34);
  cfgOut.externalPpsQualified = legacy ? 0 : payload[33];
  cfgOut.receiverTimingMode = legacy ? 0 : payload[32];
  cfgOut.receiverProfile = legacy ? 0 : payload[31];
  cfgOut.opticalBlockedHigh = legacy ? 1 : payload[30];
  cfgOut.ppsFastShift = payload[PAYLOAD_OFF_FAST_SHIFT];
  cfgOut.ppsSlowShift = payload[PAYLOAD_OFF_SLOW_SHIFT];
  cfgOut.ppsBlendLoPpm = readU16LE(payload + PAYLOAD_OFF_BLEND_LO);
  cfgOut.ppsBlendHiPpm = readU16LE(payload + PAYLOAD_OFF_BLEND_HI);
  cfgOut.ppsLockRppm = readU16LE(payload + PAYLOAD_OFF_LOCK_RPPM);
  cfgOut.ppsLockMadTicks = readU16LE(payload + PAYLOAD_OFF_LOCK_MAD);
  cfgOut.ppsUnlockRppm = readU16LE(payload + PAYLOAD_OFF_UNLOCK_RPPM);
  cfgOut.ppsUnlockMadTicks = readU16LE(payload + PAYLOAD_OFF_UNLOCK_MAD);
  cfgOut.ppsLockCount = payload[PAYLOAD_OFF_LOCK_COUNT];
  cfgOut.ppsUnlockCount = payload[PAYLOAD_OFF_UNLOCK_COUNT];
  cfgOut.ppsHoldoverMs = readU16LE(payload + PAYLOAD_OFF_HOLDOVER_MS);
  cfgOut.ppsStaleMs = readU16LE(payload + PAYLOAD_OFF_STALE_MS);
  cfgOut.ppsIsrStaleMs = readU16LE(payload + PAYLOAD_OFF_ISR_STALE_MS);
  cfgOut.ppsConfigReemitDelayMs = readU16LE(payload + PAYLOAD_OFF_CFG_REEMIT_MS);
  cfgOut.ppsAcquireMinMs = readU16LE(payload + PAYLOAD_OFF_ACQUIRE_MIN_MS);
  cfgOut.ppsMetrologyGraceMs = readU32LE(payload + PAYLOAD_OFF_METROLOGY_GRACE_MS);
}

} // namespace

bool validateConfig(const TunableConfig& cfg) {
  if (cfg.opticalBlockedHigh > 1 || cfg.receiverProfile > 5 || cfg.receiverTimingMode > 2 || cfg.externalPpsQualified > 1) return false;
  if (!cfg.surveyMinSeconds || cfg.surveyMinSeconds > 86400 || !cfg.positionAccuracyCm || cfg.positionAccuracyCm > 1000000) return false;
  if (cfg.fixedXcm < -700000000L || cfg.fixedXcm > 700000000L || cfg.fixedYcm < -700000000L || cfg.fixedYcm > 700000000L || cfg.fixedZcm < -700000000L || cfg.fixedZcm > 700000000L) return false;
  // Navigation-only and unconfigured profiles cannot claim surveyed timing.
  if ((cfg.receiverProfile == 0 || cfg.receiverProfile == 3 || cfg.receiverProfile == 5) && cfg.receiverTimingMode) return false;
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

static void eepromUpdateBytes(uint8_t addr, const uint8_t* src, uint8_t len) {
  for (uint8_t i = 0; i < len; ++i) {
    eepromUpdateByte((int)addr + (int)i, src[i]);
  }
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
  out.code = EepromSlotCode::Ok;
  return out;
}

static uint8_t pickSaveAddr(bool validA, uint32_t seqA, bool validB, uint32_t seqB) {
  if (validA && validB) {
    return isSeqNewer(seqA, seqB) ? EEPROM_SLOT_NANO_B_ADDR : EEPROM_SLOT_NANO_A_ADDR;
  }
  if (validA) return EEPROM_SLOT_NANO_B_ADDR;
  if (validB) return EEPROM_SLOT_NANO_A_ADDR;
  return EEPROM_SLOT_NANO_A_ADDR;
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

const EepromLoadDiag& getEepromLoadDiag() {
  TunableConfig ignored;
  loadConfig(ignored);
  return gLoadDiag;
}

TunableConfig getCurrentConfig() {
  TunableConfig cfg = {};
  for (const TunableDescriptor* it = tunableRegistryBegin(); it != tunableRegistryEnd(); ++it) {
    memcpy((uint8_t*)&cfg + it->configOffset, it->runtimeValue, it->valueSize);
  }
  cfg.seq = currentSeq;
  return cfg;
}

void applyConfig(const TunableConfig &cfg) {
  for (const TunableDescriptor* it = tunableRegistryBegin(); it != tunableRegistryEnd(); ++it) {
    memcpy(it->runtimeValue, (const uint8_t*)&cfg + it->configOffset, it->valueSize);
  }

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

  if (a.valid && !b.valid) {
    out = a.cfg;
    currentSeq = a.seq;
    gLoadDiag.source = 'A';
    gLoadDiag.sequence = a.seq;
    gLoadDiag.hasSequence = true;
    return true;
  }
  if (!a.valid && b.valid) {
    out = b.cfg;
    currentSeq = b.seq;
    gLoadDiag.source = 'B';
    gLoadDiag.sequence = b.seq;
    gLoadDiag.hasSequence = true;
    return true;
  }
  if (a.valid && b.valid) {
    if (isSeqNewer(b.seq, a.seq)) {
      out = b.cfg;
      currentSeq = b.seq;
      gLoadDiag.source = 'B';
      gLoadDiag.sequence = b.seq;
    } else {
      out = a.cfg;
      currentSeq = a.seq;
      gLoadDiag.source = 'A';
      gLoadDiag.sequence = a.seq;
    }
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

  const DecodedRecord a = readRecordAt(EEPROM_SLOT_NANO_A_ADDR);
  const DecodedRecord b = readRecordAt(EEPROM_SLOT_NANO_B_ADDR);
  if (hasSaved && !force && !gLoadDiag.migrationPending) {
    uint8_t oldPayload[EEPROM_PAYLOAD_SIZE]; encodePayload(saved, oldPayload);
    if (memcmp(payload, oldPayload, EEPROM_PAYLOAD_SIZE) == 0) return true;
  }
  const uint8_t addr = gLoadDiag.migrationPending ? 128 : pickSaveAddr(a.valid, a.seq, b.valid, b.seq);

  const uint32_t baseSeq = gLoadDiag.migrationPending ? currentSeq
                        : (a.valid && b.valid) ? (isSeqNewer(a.seq, b.seq) ? a.seq : b.seq)
                        : (a.valid ? a.seq : (b.valid ? b.seq : currentSeq));
  const uint32_t nextSeq = baseSeq + 1U;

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
  eepromUpdateByte((int)addr + HEADER_OFF_COMMITTED, EEPROM_UNCOMMITTED_MARKER);
  if (eepromReadByte((int)addr + HEADER_OFF_COMMITTED) != EEPROM_UNCOMMITTED_MARKER) return false;
  eepromUpdateBytes(addr, header, EEPROM_HEADER_SIZE);
  eepromUpdateBytes((uint8_t)(addr + EEPROM_HEADER_SIZE), payload, EEPROM_PAYLOAD_SIZE);
  // Verify every byte before publishing the new record.
  for (uint8_t i = 0; i < EEPROM_HEADER_SIZE; ++i) {
    if (eepromReadByte((int)addr + i) != header[i]) return false;
  }
  for (uint8_t i = 0; i < EEPROM_PAYLOAD_SIZE; ++i) {
    if (eepromReadByte((int)addr + EEPROM_HEADER_SIZE + i) != payload[i]) return false;
  }
  eepromUpdateByte((int)addr + (int)HEADER_OFF_COMMITTED, EEPROM_COMMITTED_MARKER);
  if (eepromReadByte((int)addr + HEADER_OFF_COMMITTED) != EEPROM_COMMITTED_MARKER) return false;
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
  const DecodedRecord a=readRecordAt(0), b=readRecordAt(128);
  if (a.valid && b.valid && a.schema==EEPROM_CONFIG_VERSION_CURRENT && b.schema==EEPROM_CONFIG_VERSION_CURRENT) return true;
  return saveRecord(saved, true);
}
