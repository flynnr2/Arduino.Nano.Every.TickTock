#include <cassert>
#include <string>
#include <vector>
#include "EEPROM.h"
#include "EEPROMConfig.h"
#include "TunableCommands.h"
#include "TunableRegistry.h"
#include "SerialParser.h"
#include "OpticalPolarity.h"
FakeNvmControl fakeNvmControl;
FakeEeprom EEPROM;
void referenceDrainRx() { EEPROM.drainRx(); }
Print Serial;
static StatusCode status;
static std::string message;
static char buffer[CSV_PAYLOAD_MAX];
static std::vector<std::string> resetCalls;
static unsigned tunableReports = 0, sampleConfigReports = 0, ppsConfigReports = 0, schemaReports = 0;
char* tryAcquireFormatBuffer(FormatBufferOwner) { return buffer; }
void releaseFormatBuffer(FormatBufferOwner) {}
void sendStatus(StatusCode code, const char* text, EmissionReliability) { assert(!NVMCTRL.STATUS && EEPROM.pendingAddress == -1); status = code; message = text; resetCalls.push_back(code == StatusCode::Ok ? "ack" : "error"); }
void sendStatusFromOwnedBuffer(FormatBufferOwner, StatusCode code, char* text, EmissionReliability r) { sendStatus(code,text,r); }
void emitPpsTuningConfigSnapshot() { resetCalls.push_back("tune"); }
void resetRuntimeStateAfterTunablesChange() {}
void resetPpsRuntimeAfterSettingsChange() { resetCalls.push_back("pps_reset"); }
void captureResetOptical() { resetCalls.push_back("optical_reset"); }
void periodAssemblerReset() { resetCalls.push_back("swing_reset"); }
void referenceBegin() { resetCalls.push_back("reference_begin"); }
void referenceSettingsChanged(const TunableConfig&,const TunableConfig&) {}
void emitActiveSettings() { ++tunableReports; resetCalls.push_back("settings"); }
void emitStatusSampleConfig() { ++sampleConfigReports; resetCalls.push_back("cfg"); }
void emitStatusPpsConfig() { ++ppsConfigReports; resetCalls.push_back("pps_cfg"); }
void printCsvHeader() { ++schemaReports; resetCalls.push_back("sch"); }
static unsigned eepromReports = 0;
static EepromLoadDiag reportedEeprom;
void emitEepromLoadStatus() { ++eepromReports; reportedEeprom = getEepromLoadDiag(); }
static bool startup_output_ready = true, metadata_reemit_pending = false;
void emitResetCause() {}
void emitStatusBootHeaders() {}
#include "startup_replay_under_test.inc"
void set(const char* name, const char* value) {
 std::vector<char> n(name, name+strlen(name)+1), v(value, value+strlen(value)+1);
 handleSetCommand(n.data(), v.data());
}
int main() {
 static_assert(!opticalEdgeRising(true,0) && opticalEdgeRising(true,1), "blocked HIGH");
 static_assert(opticalEdgeRising(false,0) && !opticalEdgeRising(false,1), "blocked LOW");
 EEPROM.reset(); Tunables::restoreDefaults();
 TunableConfig cfg=getCurrentConfig(), loaded;
 assert(validateConfig(cfg));
 // Both Flash and EEPROM busy flags must defer every mapped read while RX
 // service continues. The fake commits writes only when that service completes.
 for (uint8_t busy : {NVMCTRL_FBUSY_bm, NVMCTRL_EEBUSY_bm,
                      NVMCTRL_FBUSY_bm | NVMCTRL_EEBUSY_bm}) {
   const auto beforeReads=EEPROM.reads, beforeBusyDrains=EEPROM.busyDrains;
   EEPROM.startBusy(busy);
   assert(!loadConfig(loaded));
   assert(EEPROM.reads>beforeReads && EEPROM.busyDrains==beforeBusyDrains+4);
   assert(!NVMCTRL.STATUS && EEPROM.pendingAddress==-1);
 }
 // Distinct values exercise every descriptor's runtime/config mapping in both directions.
 TunableConfig mapped=cfg;
 mapped.opticalBlockedHigh=0; mapped.receiverProfile=2; mapped.receiverTimingMode=2;
 mapped.externalPpsQualified=1; mapped.surveyMinSeconds=1234; mapped.positionAccuracyCm=987;
 mapped.fixedXcm=-12345678; mapped.fixedYcm=23456789; mapped.fixedZcm=-34567890;
 mapped.ppsFastShift=4; mapped.ppsSlowShift=7; mapped.ppsBlendLoPpm=20; mapped.ppsBlendHiPpm=500;
 mapped.ppsLockRppm=100; mapped.ppsLockMadTicks=200; mapped.ppsUnlockRppm=300; mapped.ppsUnlockMadTicks=400;
 mapped.ppsLockCount=5; mapped.ppsUnlockCount=6; mapped.ppsHoldoverMs=12345; mapped.ppsStaleMs=2345;
 mapped.ppsIsrStaleMs=3456; mapped.ppsConfigReemitDelayMs=4567; mapped.ppsAcquireMinMs=5678;
 mapped.ppsMetrologyGraceMs=7654321;
 assert(validateConfig(mapped));
 TunableConfig adafruit=mapped; adafruit.receiverProfile=5; adafruit.receiverTimingMode=0;
 assert(validateConfig(adafruit)); adafruit.receiverTimingMode=1; assert(!validateConfig(adafruit));
 applyConfig(mapped);
 assert(Tunables::fixedXcm==-12345678 && Tunables::fixedYcm==23456789 && Tunables::fixedZcm==-34567890);
 const auto roundtrip=getCurrentConfig();
 #define CHECK_FIELD(f) assert(roundtrip.f==mapped.f)
 CHECK_FIELD(opticalBlockedHigh); CHECK_FIELD(receiverProfile); CHECK_FIELD(receiverTimingMode);
 CHECK_FIELD(externalPpsQualified); CHECK_FIELD(surveyMinSeconds); CHECK_FIELD(positionAccuracyCm);
 CHECK_FIELD(fixedXcm); CHECK_FIELD(fixedYcm); CHECK_FIELD(fixedZcm);
 CHECK_FIELD(ppsFastShift); CHECK_FIELD(ppsSlowShift); CHECK_FIELD(ppsBlendLoPpm); CHECK_FIELD(ppsBlendHiPpm);
 CHECK_FIELD(ppsLockRppm); CHECK_FIELD(ppsLockMadTicks); CHECK_FIELD(ppsUnlockRppm); CHECK_FIELD(ppsUnlockMadTicks);
 CHECK_FIELD(ppsLockCount); CHECK_FIELD(ppsUnlockCount); CHECK_FIELD(ppsHoldoverMs); CHECK_FIELD(ppsStaleMs);
 CHECK_FIELD(ppsIsrStaleMs); CHECK_FIELD(ppsConfigReemitDelayMs); CHECK_FIELD(ppsAcquireMinMs); CHECK_FIELD(ppsMetrologyGraceMs);
 #undef CHECK_FIELD
 applyConfig(cfg);
 char action[] = "eeprom";
 handleRepairCommand(action); // Failed repair still reports current health.
 assert(status==StatusCode::InternalError && eepromReports==1);
 assert(reportedEeprom.source=='D');
 emitStartupNow();
 assert(eepromReports==2 && reportedEeprom.source=='D');
 startup_output_ready=false;
 emitStartupNow();
 assert(eepromReports==2 && metadata_reemit_pending);
 startup_output_ready=true;
 assert(!repairEeprom()); // No valid source: no writes, no invented defaults.
 assert(saveConfig(cfg));
 assert(!NVMCTRL.STATUS && EEPROM.pendingAddress==-1);
 assert(EEPROM.busyStarts>3 && EEPROM.busyDrains==4*EEPROM.busyStarts);
 // A no-op save is wear-free even before redundancy has been repaired.
 EEPROM.updates=0; EEPROM.cut=10000;
 assert(saveConfig(cfg) && EEPROM.updates==0);
 EEPROM.cut=-1;
 assert(repairEeprom());
 assert(getEepromLoadDiag().slotA==EepromSlotCode::Ok && getEepromLoadDiag().slotB==EepromSlotCode::Ok);
 const auto seq=getEepromLoadDiag().sequence;
 assert(repairEeprom() && getEepromLoadDiag().sequence==seq); // idempotent
 // Reproduce sem with a correct CRC and impossible shift, retaining good B.
 EEPROM.bytes[16]=0;
 uint8_t seal[70] = {}; memcpy(seal, EEPROM.bytes, 12); seal[10]=seal[11]=0; memcpy(seal+16, EEPROM.bytes+16,54);
 const auto crc=computeCRC16(seal,sizeof seal);
 EEPROM.bytes[10]=crc & 255; EEPROM.bytes[11]=crc >> 8;
 assert(getEepromLoadDiag().slotA==EepromSlotCode::Sem);
 uint8_t good[128]; memcpy(good,EEPROM.bytes+128,128);
 assert(repairEeprom());
 assert(memcmp(good,EEPROM.bytes+128,128)==0);
 handleRepairCommand(action);
 assert(status==StatusCode::Ok && message=="repair,eeprom" && eepromReports==3);
 assert(reportedEeprom.slotA==EepromSlotCode::Ok && reportedEeprom.slotB==EepromSlotCode::Ok);
 emitStartupNow();
 assert(eepromReports==4 && reportedEeprom.slotA==EepromSlotCode::Ok);
 assert(reportedEeprom.sequence==getEepromLoadDiag().sequence);
 assert(getEepromLoadDiag().slotA==EepromSlotCode::Ok);
 // Every interruption point preserves the newest complete record, including
 // cuts while rewriting an already committed older slot's sequence/header.
 uint8_t saved[256]; memcpy(saved,EEPROM.bytes,256);
 cfg.ppsFastShift=4;
 for (int cut=0;cut<80;++cut) {
   memcpy(EEPROM.bytes,saved,256); EEPROM.updates=0; EEPROM.cut=cut;
   const bool success=saveConfig(cfg);
   assert(loadConfig(loaded));
   assert(loaded.ppsFastShift==(success ? 4 : 3));
   assert(memcmp(EEPROM.bytes,saved,128)==0); // source A is untouched
 }
 EEPROM.cut=-1; memcpy(EEPROM.bytes,saved,256);
 // Stuck payload and committed-marker cells fail verification and preserve RAM.
 for (int stuck : {128+16,128+12}) {
   memcpy(EEPROM.bytes,saved,256); EEPROM.stuck=stuck;
   set("ppsFastShift","4");
   assert(status==StatusCode::InternalError);
   assert(Tunables::ppsFastShift==3);
   assert(loadConfig(loaded) && loaded.ppsFastShift==3);
 }
 EEPROM.stuck=-1;
 for (const auto& pair : std::vector<std::pair<const char*,const char*>>{
   {"ppsFastShift","0"},{"ppsSlowShift","2"},{"ppsUnlockCount","100"},
   {"ppsStaleMs","30001"},{"ppsHoldoverMs","0"},{"ppsCfgReemitDelayMs","0"},
   {"ppsBlendLoPpm","150"},{"ppsUnlockRppm","1"},{"ppsLockMadTicks","901"},
   {"receiverProfile","6"},{"ppsFastShift","-1"},{"ppsFastShift","+3"},{"ppsFastShift"," 3"},
   {"ppsFastShift","999999999999999999999999999999"}}) {
   const auto before=getCurrentConfig();
   set(pair.first,pair.second);
   assert(status==StatusCode::InvalidValue);
   const auto after=getCurrentConfig();
   assert(after.ppsFastShift==before.ppsFastShift && after.ppsSlowShift==before.ppsSlowShift);
   assert(validateConfig(after));
 }
 // Existing records remain readable across receiver-specific builds, but a new
 // incompatible receiver selection must not write EEPROM or change runtime.
 assert(Tunables::receiverProfile==0);
 const auto profileSeq=getEepromLoadDiag().sequence;
 for (unsigned profile=1;profile<=5;++profile) {
   if (profile==GNSS_TARGET) continue;
   const char value[] = {char('0'+profile),0};
   set("receiverProfile",value);
   assert(status==StatusCode::InvalidValue && Tunables::receiverProfile==0);
   assert(getEepromLoadDiag().sequence==profileSeq);
 }
 const char nativeProfile[] = {char('0'+GNSS_TARGET),0};
 set("receiverProfile",nativeProfile);
 assert(status==StatusCode::Ok && loadConfig(loaded) && loaded.receiverProfile==GNSS_TARGET);
 set("receiverProfile","0");
 assert(status==StatusCode::Ok && loadConfig(loaded) && loaded.receiverProfile==0);
 // Signed coordinates accept the full documented range and reject malformed
 // and overflowing inputs without changing either RAM or the journal.
 for (const char* name : {"fixedXcm", "fixedYcm", "fixedZcm"}) {
   set(name,"-700000000"); assert(status==StatusCode::Ok);
   set(name,"700000000"); assert(status==StatusCode::Ok);
   const auto before=getCurrentConfig();
   const auto oldSeq=getEepromLoadDiag().sequence;
   for (const char* bad : {"-700000001", "700000001", "4294967296", "-", "+1", " 1", "12x", "999999999999999999999"}) {
     set(name,bad); assert(status==StatusCode::InvalidValue);
     const auto after=getCurrentConfig();
     assert(after.fixedXcm==before.fixedXcm && after.fixedYcm==before.fixedYcm && after.fixedZcm==before.fixedZcm);
     assert(getEepromLoadDiag().sequence==oldSeq);
   }
 }
 const auto prevSettings=tunableReports;
 set("ppsFastShift","4"); assert(status==StatusCode::Ok);
 assert(tunableReports==prevSettings+1 && resetCalls.back()=="settings");
 assert(configSequence()==getEepromLoadDiag().sequence);
 assert(loadConfig(loaded) && loaded.ppsFastShift==4);
 set("ppsMetrologyGraceMs","120000");
 assert(status==StatusCode::InvalidValue && message.find("inactive")!=std::string::npos);
 // Same-value saves do not advance a healthy journal or consume writes.
 cfg=getCurrentConfig(); assert(saveConfig(cfg)); assert(repairEeprom());
 auto unchangedSeq=getEepromLoadDiag().sequence; EEPROM.updates=0; EEPROM.cut=10000;
 assert(saveConfig(cfg)); assert(EEPROM.updates==0 && getEepromLoadDiag().sequence==unchangedSeq);
 EEPROM.cut=-1;
 // Reset interruptions leave either the previous record or durable defaults.
 uint8_t beforeReset[256]; memcpy(beforeReset, EEPROM.bytes, 256);
 TunableConfig resetDefaults=cfg; resetDefaults.ppsFastShift=3;
 for (int cut=0;cut<160;++cut) {
   memcpy(EEPROM.bytes,beforeReset,256); EEPROM.updates=0; EEPROM.cut=cut;
   const bool reset=factoryResetConfig(resetDefaults);
   assert(loadConfig(loaded));
   assert(loaded.ppsFastShift==(reset ? 3 : cfg.ppsFastShift));
 }
 EEPROM.cut=-1; memcpy(EEPROM.bytes,beforeReset,256);
 // Future schemas are read-only until an explicit factory reset.
 EEPROM.bytes[2]=99;
 uint8_t future[256]; memcpy(future,EEPROM.bytes,256);
 assert(!saveConfig(cfg) && !repairEeprom());
 assert(memcmp(future,EEPROM.bytes,256)==0 && getEepromLoadDiag().writeProtected);
 assert(factoryResetConfig(cfg)); assert(loadConfig(loaded));
 assert(!getEepromLoadDiag().writeProtected);
 // A committed future schema at the legacy second address must also block
 // saves: the new first slot overlaps bytes 64..69 of that record.
 EEPROM.reset();
 EEPROM.bytes[64]=0x45; EEPROM.bytes[65]=0x50; EEPROM.bytes[66]=99; EEPROM.bytes[76]=0xA5;
 memcpy(future,EEPROM.bytes,256);
 assert(!saveConfig(cfg) && !repairEeprom() && getEepromLoadDiag().writeProtected);
 assert(memcmp(future,EEPROM.bytes,256)==0);
 assert(factoryResetConfig(cfg) && loadConfig(loaded));
 assert(!getEepromLoadDiag().writeProtected);
 // Protection also applies when a good current record exists at address 128.
 EEPROM.reset(); assert(saveConfig(cfg)); assert(repairEeprom());
 memset(EEPROM.bytes, 0xFF, 128);
 EEPROM.bytes[64]=0x45; EEPROM.bytes[65]=0x50; EEPROM.bytes[66]=99; EEPROM.bytes[76]=0xA5;
 memcpy(future,EEPROM.bytes,256);
 assert(loadConfig(loaded) && getEepromLoadDiag().writeProtected);
 assert(!saveConfig(cfg) && memcmp(future,EEPROM.bytes,256)==0);
 // v6 migration preserves both original slots until the new journal commits.
 EEPROM.reset(); assert(saveConfig(cfg));
 EEPROM.bytes[2]=6; EEPROM.bytes[3]=30; EEPROM.bytes[4]=1; EEPROM.bytes[5]=1;
 auto oldCrc=computeCRC16(EEPROM.bytes+16,30);
 EEPROM.bytes[10]=oldCrc; EEPROM.bytes[11]=oldCrc>>8;
 memcpy(EEPROM.bytes+64,EEPROM.bytes,46);
 // The second legacy record is newer; migration must continue its sequence.
 EEPROM.bytes[64+6]=99; EEPROM.bytes[64+7]=0; EEPROM.bytes[64+8]=0; EEPROM.bytes[64+9]=0;
 uint8_t legacy[256]; memcpy(legacy,EEPROM.bytes,256);
 for (int cut=0;cut<80;++cut) {
   memcpy(EEPROM.bytes,legacy,256); EEPROM.updates=0; EEPROM.cut=cut;
   assert(loadConfig(loaded) && loaded.opticalBlockedHigh==1 && loaded.receiverProfile==0);
   const bool migrated=migrateEepromConfig();
   assert(memcmp(EEPROM.bytes,legacy,128)==0);
   assert(loadConfig(loaded) && loaded.ppsFastShift==cfg.ppsFastShift);
   assert(getEepromLoadDiag().migrationPending==!migrated);
   assert(getEepromLoadDiag().sequence==(migrated ? 100U : 99U));
 }
 EEPROM.cut=-1;
 // A v6 sequence is outside the CRC. Even when it appears newer, save
 // and repair must write A and keep the authoritative v7 B byte-for-byte.
 EEPROM.bytes[6]=201;
 uint8_t mixed[256]; memcpy(mixed,EEPROM.bytes,256);
 assert(getEepromLoadDiag().slotA==EepromSlotCode::Legacy);
 for (bool repair : {false,true}) {
   for (int cut=0; cut<80; ++cut) {
     memcpy(EEPROM.bytes,mixed,256); EEPROM.updates=0; EEPROM.cut=cut;
     assert(loadConfig(loaded) && loaded.seq==100);
     loaded.opticalBlockedHigh=0;
     const bool success=repair ? repairEeprom() : saveConfig(loaded);
     assert(memcmp(EEPROM.bytes+128,mixed+128,128)==0);
     assert(loadConfig(loaded) && loaded.seq==(success ? 101U : 100U));
     assert(loaded.opticalBlockedHigh==(success && !repair ? 0 : 1));
     if (success) assert(getEepromLoadDiag().slotA==EepromSlotCode::Ok);
   }
 }
 EEPROM.cut=-1; memcpy(EEPROM.bytes,mixed,256);
 // Corrupt sequence bytes must fail integrity, not select stale settings.
 assert(migrateEepromConfig()); assert(repairEeprom());
 EEPROM.bytes[6]^=0x40; assert(getEepromLoadDiag().slotA==EepromSlotCode::Crc);
 // A failed command reset preserves RAM and produces no success replay.
 char defaults[]="defaults";
 const auto ramBeforeReset=getCurrentConfig();
 const unsigned oldTunables=tunableReports, oldCfg=sampleConfigReports;
 const unsigned oldPps=ppsConfigReports, oldSchemas=schemaReports;
 resetCalls.clear(); EEPROM.updates=0; EEPROM.cut=0;
 handleResetCommand(defaults);
 assert(status==StatusCode::InternalError && message=="EEPROM verification failed; settings unchanged");
 assert(getCurrentConfig().ppsFastShift==ramBeforeReset.ppsFastShift);
 assert(loadConfig(loaded) && loaded.ppsFastShift==ramBeforeReset.ppsFastShift);
 assert(resetCalls==std::vector<std::string>{"error"});
 assert(tunableReports==oldTunables && sampleConfigReports==oldCfg);
 assert(ppsConfigReports==oldPps && schemaReports==oldSchemas);
 // Successful reset keeps ACK, CFG/SCH and runtime/reference ordering.
 // Removed verbose and tuning reports must not be emitted.
 resetCalls.clear(); EEPROM.cut=-1;
 handleResetCommand(defaults);
 assert(status==StatusCode::Ok && message=="reset,defaults" && loadConfig(loaded));
 std::vector<std::string> expectedReset={"optical_reset", "swing_reset", "pps_reset", "reference_begin", "ack"};
 expectedReset.push_back("settings");
 expectedReset.push_back("cfg");
 expectedReset.push_back("sch");
 assert(resetCalls==expectedReset);
 assert(tunableReports==oldTunables+1);
 assert(ppsConfigReports==oldPps);
 assert(sampleConfigReports==oldCfg+1 && schemaReports==oldSchemas+1);
 assert(loaded.opticalBlockedHigh==1 && loaded.ppsFastShift==PPS_FAST_SHIFT_DEFAULT);

}
