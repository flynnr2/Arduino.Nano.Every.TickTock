#pragma once

#include "Config.h"

#include <Arduino.h>

uint32_t configSequence();
constexpr uint8_t PPS_CHECKPOINT_SLOTS = 3;
// Refreshed at boot and after each write attempt.
uint8_t validPpsCheckpoints();
// Zero means no compatible checkpoint. Only use the result as a filter seed.
uint32_t loadPpsCheckpointHz();
bool savePpsCheckpointHz(uint32_t hz);
TunableConfig getCurrentConfig();
void applyConfig(const TunableConfig &cfg);
bool loadConfig(TunableConfig &out);
bool validateConfig(const TunableConfig& cfg);
bool saveConfig(TunableConfig cfg);
// Restore redundancy from a valid slot; never replace it with RAM/defaults.
bool repairEeprom();
bool factoryResetConfig(const TunableConfig& defaults);
bool migrateEepromConfig();
uint16_t computeCRC16(const uint8_t* data, size_t len);

constexpr uint8_t  EEPROM_SLOT_NANO_A_ADDR = 0;       // [0, 255] EEPROM base byte for 1st copy
constexpr uint8_t  EEPROM_SLOT_NANO_B_ADDR = 128;      // [0, 255] EEPROM base byte for 2nd copy; v6 used 64
constexpr uint16_t EEPROM_SLOT_SIZE        = (uint16_t)(EEPROM_SLOT_NANO_B_ADDR - EEPROM_SLOT_NANO_A_ADDR);

constexpr uint8_t  EEPROM_CONFIG_VERSION_EXPLICIT_V1 = 6;
constexpr uint8_t  EEPROM_CONFIG_VERSION_CURRENT     = 7;

enum class EepromSlotCode : uint8_t {
  Ok = 0,
  Mag,
  Ver,
  Len,
  Lay,
  Crc,
  Sem,
  Ncm,
  Legacy
};

struct EepromLoadDiag {
  char source;
  EepromSlotCode slotA;
  EepromSlotCode slotB;
  uint8_t schema;
  uint32_t sequence;
  bool hasSequence;
  uint8_t loadedSchema;
  bool migrationPending;
  bool writeProtected;
};

const EepromLoadDiag& getEepromLoadDiag();
