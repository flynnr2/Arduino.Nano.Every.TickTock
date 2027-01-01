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

namespace {
constexpr int checkpointBase = 208;
constexpr int checkpointStride = 16;
constexpr int checkpointSlots = 3;
constexpr int checkpointSequence = 2;
constexpr int checkpointDelta = 3;
constexpr int checkpointCrc = 5;
constexpr int checkpointCommit = 7;
constexpr uint32_t nominalHz = MAIN_CLOCK_HZ;

void testCheckpointSaveCuts(int target, uint32_t oldHz, uint32_t newHz) {
 uint8_t before[sizeof EEPROM.bytes];
 memcpy(before, EEPROM.bytes, sizeof before);
 EEPROM.updates = 0;
 EEPROM.cut = 10000;
 assert(savePpsCheckpointHz(newHz));
 const int completeSave = EEPROM.updates;
 assert(completeSave > 0);

 // Interrupt every update, including invalidation and the final commit.
 for (int cut = 0; cut < completeSave; ++cut) {
   memcpy(EEPROM.bytes, before, sizeof before);
   assert(loadPpsCheckpointHz() == oldHz);
   EEPROM.updates = 0;
   EEPROM.cut = cut;
   assert(!savePpsCheckpointHz(newHz));
   assert(!NVMCTRL.STATUS && EEPROM.pendingAddress == -1);
   assert(loadPpsCheckpointHz() == oldHz);
   assert(memcmp(EEPROM.bytes, before, target) == 0);
   const int end = target + checkpointStride;
   assert(memcmp(EEPROM.bytes + end, before + end, sizeof before - end) == 0);

   EEPROM.cut = -1;
   assert(savePpsCheckpointHz(newHz));
   assert(loadPpsCheckpointHz() == newHz);
 }
}

void testPreviousSettingsImage() {
 // Synthetic schema 7 record from the pre-checkpoint 49989c7 encoder.
 const uint8_t record[] = {
   0x45, 0x50, 0x07, 0x36, 0x02, 0x01, 0x01, 0x00, 0x00, 0x00,
   0x5d, 0xab, 0xa5, 0x00, 0x00, 0x00, 0x04, 0x0a, 0x11, 0x00,
   0x7e, 0x00, 0xc9, 0x00, 0xf5, 0x01, 0x4d, 0x01, 0xe8, 0x03,
   0x0e, 0x07, 0x18, 0x79, 0x3f, 0x08, 0x81, 0x08, 0xf2, 0x03,
   0x0e, 0x76, 0xe8, 0xe5, 0x04, 0x00, 0x00, 0x01, 0x02, 0x01,
   0xdc, 0x05, 0x00, 0x00, 0x33, 0x00, 0x00, 0x00, 0xd0, 0xbe,
   0x54, 0xff, 0xa0, 0xd0, 0x09, 0x00, 0xeb, 0x32, 0xa4, 0xf8,
 };
 EEPROM.reset();
 memcpy(EEPROM.bytes, record, sizeof record);
 TunableConfig cfg;
 assert(loadConfig(cfg) && cfg.seq == 1 && !loadPpsCheckpointHz());
 assert(cfg.ppsFastShift == 4 && cfg.ppsSlowShift == 10);
 assert(cfg.ppsBlendLoPpm == 17 && cfg.ppsBlendHiPpm == 126);
 assert(cfg.ppsLockRppm == 201 && cfg.ppsLockMadTicks == 501);
 assert(cfg.ppsUnlockRppm == 333 && cfg.ppsUnlockMadTicks == 1000);
 assert(cfg.ppsLockCount == 14 && cfg.ppsUnlockCount == 7);
 assert(cfg.ppsHoldoverMs == 31000 && cfg.ppsStaleMs == 2111 && cfg.ppsIsrStaleMs == 2177);
 assert(cfg.ppsConfigReemitDelayMs == 1010 && cfg.ppsAcquireMinMs == 30222);
 assert(cfg.ppsMetrologyGraceMs == 321000 && cfg.opticalBlockedHigh == 0);
 assert(cfg.receiverProfile == 1 && cfg.receiverTimingMode == 2 && cfg.externalPpsQualified == 1);
 assert(cfg.surveyMinSeconds == 1500 && cfg.positionAccuracyCm == 51);
 assert(cfg.fixedXcm == -11223344 && cfg.fixedYcm == 643232 && cfg.fixedZcm == -123456789);
 assert(savePpsCheckpointHz(nominalHz + 5));
 assert(!memcmp(EEPROM.bytes, record, sizeof record));
 EEPROM.reset();
 assert(saveConfig(cfg) && !memcmp(EEPROM.bytes, record, sizeof record));
}

void testVerbosity() {
 char name[]="VeRbOsItY";
 handleGetCommand(name);
 assert(status==StatusCode::Ok && message=="get,verbosity,2");
 const auto before=getCurrentConfig();
 const auto reads=EEPROM.reads;
 const auto reports=tunableReports;
 for (const char* level : {"0","1","2","0"}) {
   resetCalls.clear();
   set(name,level);
   assert(status==StatusCode::Ok && message==std::string("set,verbosity,")+level);
   assert(resetCalls==std::vector<std::string>{"ack"});
   handleGetCommand(name);
   assert(status==StatusCode::Ok && message==std::string("get,verbosity,")+level);
 }
 for (const char* invalid : {"", "3", "-1", "+1", "1.5", "full", "4294967296"}) {
   set(name,invalid);
   assert(status==StatusCode::InvalidValue && Tunables::verbosity==0);
 }
 applyConfig(before);
 assert(Tunables::verbosity==0 && configSequence()==before.seq);
 assert(EEPROM.reads==reads && tunableReports==reports);
}

void testReceiverReflash(const TunableConfig& defaults) {
 // Simulate a reflash from each saved receiver (including disabled), without
 // writing to EEPROM at startup or dropping unrelated settings.
 for (uint8_t profile=0;profile<=GNSS_TARGET_MAX_M8Q;++profile) {
   for (uint8_t mode=0;mode<=(gnssSupportsSurveyAndFixed(profile)?2:0);++mode) {
     EEPROM.reset();
     auto saved=defaults;
     saved.receiverProfile=profile;
     saved.receiverTimingMode=mode;
     saved.fixedXcm=400000000;
     saved.ppsFastShift=4;
     assert(saveConfig(saved));
     const auto writes=EEPROM.updates;
     TunableConfig loaded;
     assert(loadConfig(loaded));
     applyConfig(loaded);
     const auto active=getCurrentConfig();
     assert(active.receiverProfile==GNSS_TARGET);
     assert(active.receiverTimingMode==(gnssSupportsSurveyAndFixed(GNSS_TARGET)?mode:0));
     assert(active.fixedXcm==saved.fixedXcm && active.ppsFastShift==4);
     assert(validateConfig(active) && EEPROM.updates==writes);
   }
 }
 Tunables::restoreDefaults();
}

void testCheckpointRedundancy() {
 EEPROM.reset();
 assert(loadPpsCheckpointHz() == 0 && validPpsCheckpoints() == 0);
 for (int i = 1; i <= checkpointSlots; ++i) {
   assert(savePpsCheckpointHz(nominalHz));
   assert(validPpsCheckpoints() == i);
   assert(loadPpsCheckpointHz() == nominalHz && validPpsCheckpoints() == i);
 }

 // Lose the middle record. The next rotating address would normally be A.
 EEPROM.bytes[checkpointBase + checkpointStride + checkpointCrc] ^= 1;
 assert(loadPpsCheckpointHz() == nominalHz && validPpsCheckpoints() == 2);
 const auto firstSequence = EEPROM.bytes[checkpointBase + checkpointSequence];
 assert(savePpsCheckpointHz(nominalHz));
 assert(EEPROM.bytes[checkpointBase + checkpointSequence] == firstSequence);
 assert(validPpsCheckpoints() == 3);
 assert(loadPpsCheckpointHz() == nominalHz && validPpsCheckpoints() == 3);

 // A failed overwrite can reduce redundancy during a run, before any reboot.
 EEPROM.updates = 0;
 EEPROM.cut = 1;
 assert(!savePpsCheckpointHz(nominalHz + 4));
 assert(validPpsCheckpoints() == 2);
 EEPROM.cut = -1;
 assert(savePpsCheckpointHz(nominalHz) && validPpsCheckpoints() == 3);
}

void testPpsCheckpoints(const TunableConfig& cfg) {
 EEPROM.reset();
 TunableConfig loaded;
 assert(!loadConfig(loaded));
 assert(loadPpsCheckpointHz() == 0);
 EEPROM.cut = 10000;
 assert(!savePpsCheckpointHz(0));
 assert(!savePpsCheckpointHz(nominalHz - 20001));
 assert(!savePpsCheckpointHz(nominalHz + 20001));
 assert(EEPROM.updates == 0);
 EEPROM.cut = -1;

 testCheckpointSaveCuts(checkpointBase, 0, nominalHz - 20000);
 assert(savePpsCheckpointHz(nominalHz + 20000));
 assert(loadPpsCheckpointHz() == nominalHz + 20000);
 assert(savePpsCheckpointHz(nominalHz));
 assert(loadPpsCheckpointHz() == nominalHz);
 testCheckpointSaveCuts(checkpointBase, nominalHz, nominalHz + 1);

 // A bad sequence, payload, CRC or commit must leave the older record usable.
 for (int offset : {checkpointSequence, checkpointDelta, checkpointCrc, checkpointCommit}) {
   EEPROM.bytes[checkpointBase + offset] ^= 0x40;
   assert(loadPpsCheckpointHz() == nominalHz);
   EEPROM.bytes[checkpointBase + offset] ^= 0x40;
   assert(loadPpsCheckpointHz() == nominalHz + 1);
 }

 // A matching CRC cannot make an out-of-range frequency valid.
 uint8_t* newest = EEPROM.bytes + checkpointBase;
 uint8_t original[checkpointStride];
 memcpy(original, newest, sizeof original);
 newest[checkpointDelta] = 20001 & 0xff;
 newest[checkpointDelta + 1] = 20001 >> 8;
 const uint16_t crc = computeCRC16(newest, checkpointCrc);
 newest[checkpointCrc] = crc & 0xff;
 newest[checkpointCrc + 1] = crc >> 8;
 assert(loadPpsCheckpointHz() == nominalHz);
 memcpy(newest, original, sizeof original);
 assert(loadPpsCheckpointHz() == nominalHz + 1);

 // Exercise all three addresses through sequence rollover, with multiple saves
 // between reloads so both in-memory and recovered journal positions are used.
 uint8_t sequence = newest[checkpointSequence];
 for (int i = 0; i < 260; ++i) {
   const uint32_t hz = nominalHz + 2 + i;
   assert(savePpsCheckpointHz(hz));
   const int slot = (i + 1) % checkpointSlots;
   assert(EEPROM.bytes[checkpointBase + slot * checkpointStride + checkpointSequence] == ++sequence);
   if (i % 4 == 3) assert(loadPpsCheckpointHz() == hz);
 }

 uint8_t checkpoints[checkpointStride * checkpointSlots];
 memcpy(checkpoints, EEPROM.bytes + checkpointBase, sizeof checkpoints);
 assert(saveConfig(cfg) && repairEeprom());
 assert(memcmp(checkpoints, EEPROM.bytes + checkpointBase, sizeof checkpoints) == 0);
 assert(loadConfig(loaded) && loaded.ppsFastShift == cfg.ppsFastShift);
 assert(getEepromLoadDiag().loadedSchema == EEPROM_CONFIG_VERSION_CURRENT);
 uint8_t settings[checkpointBase];
 memcpy(settings, EEPROM.bytes, sizeof settings);
 assert(savePpsCheckpointHz(nominalHz - 123));
 assert(loadPpsCheckpointHz() == nominalHz - 123);
 assert(memcmp(EEPROM.bytes, settings, sizeof settings) == 0);

 for (int i = 0; i < checkpointSlots; ++i) {
   EEPROM.bytes[checkpointBase + i * checkpointStride + checkpointCommit] = 0;
 }
 assert(loadPpsCheckpointHz() == 0);
 assert(loadConfig(loaded) && loaded.ppsFastShift == cfg.ppsFastShift);
}
}

int main() {
 static_assert(!opticalEdgeRising(true,0) && opticalEdgeRising(true,1), "blocked HIGH");
 static_assert(opticalEdgeRising(false,0) && !opticalEdgeRising(false,1), "blocked LOW");
 EEPROM.reset(); Tunables::restoreDefaults();
 TunableConfig cfg=getCurrentConfig(), loaded;
 assert(validateConfig(cfg) && cfg.receiverProfile==GNSS_TARGET);
 testVerbosity();
 testReceiverReflash(cfg);
 testPreviousSettingsImage();
 testCheckpointRedundancy();
 testPpsCheckpoints(cfg);
 EEPROM.reset();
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
 TunableConfig maxM8q=mapped;
 maxM8q.receiverProfile=GNSS_TARGET_MAX_M8Q;
 maxM8q.receiverTimingMode=0;
 assert(validateConfig(maxM8q));
 for (uint8_t mode : {1, 2}) {
   maxM8q.receiverTimingMode=mode;
   assert(!validateConfig(maxM8q));
 }
 applyConfig(mapped);
 assert(Tunables::fixedXcm==-12345678 && Tunables::fixedYcm==23456789 && Tunables::fixedZcm==-34567890);
 const auto roundtrip=getCurrentConfig();
 #define CHECK_FIELD(f) assert(roundtrip.f==mapped.f)
 CHECK_FIELD(opticalBlockedHigh);
 assert(roundtrip.receiverProfile==GNSS_TARGET);
 assert(roundtrip.receiverTimingMode==(gnssSupportsSurveyAndFixed(GNSS_TARGET)?2:0));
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
   {"receiverProfile","7"},{"ppsFastShift","-1"},{"ppsFastShift","+3"},{"ppsFastShift"," 3"},
   {"ppsFastShift","999999999999999999999999999999"}}) {
   const auto before=getCurrentConfig();
   set(pair.first,pair.second);
   assert(status==StatusCode::InvalidValue);
   const auto after=getCurrentConfig();
   assert(after.ppsFastShift==before.ppsFastShift && after.ppsSlowShift==before.ppsSlowShift);
   assert(validateConfig(after));
 }
 // The profile is readable, but no serial command can override the build.
 char name[]="receiverProfile";
 handleGetCommand(name);
 assert(status==StatusCode::Ok && message=="get,receiverProfile,"+std::to_string(GNSS_TARGET));
 const auto profileSeq=getEepromLoadDiag().sequence;
 for (unsigned profile=0;profile<=GNSS_TARGET_MAX_M8Q;++profile) {
   const char value[] = {char('0'+profile),0};
   set("receiverProfile",value);
   assert(status==StatusCode::InvalidValue && Tunables::receiverProfile==GNSS_TARGET);
   assert(getEepromLoadDiag().sequence==profileSeq);
 }
 if (!gnssSupportsSurveyAndFixed(GNSS_TARGET)) {
   set("fixedXcm","400000000");
   assert(status==StatusCode::Ok);
   const auto navigationSeq=getEepromLoadDiag().sequence;
   for (const char* bad : {"1", "2"}) {
     set("receiverTimingMode",bad);
     assert(status==StatusCode::InvalidValue && Tunables::receiverTimingMode==0);
     assert(loadConfig(loaded) && loaded.receiverTimingMode==0 && loaded.seq==navigationSeq);
   }
 }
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
 assert(loadPpsCheckpointHz() == 0 && savePpsCheckpointHz(nominalHz - 123));
 EEPROM.bytes[2]=99;
 uint8_t future[256]; memcpy(future,EEPROM.bytes,256);
 assert(!saveConfig(cfg) && !repairEeprom());
 assert(memcmp(future,EEPROM.bytes,256)==0 && getEepromLoadDiag().writeProtected);
 assert(loadPpsCheckpointHz() == 0);
 assert(!savePpsCheckpointHz(nominalHz) && memcmp(future,EEPROM.bytes,256)==0);
 assert(factoryResetConfig(cfg)); assert(loadConfig(loaded));
 assert(!getEepromLoadDiag().writeProtected);
 // A committed future schema at the legacy second address must also block
 // saves: the new first slot overlaps bytes 64..69 of that record.
 EEPROM.reset();
 EEPROM.bytes[64]=0x45; EEPROM.bytes[65]=0x50; EEPROM.bytes[66]=99; EEPROM.bytes[76]=0xA5;
 memcpy(future,EEPROM.bytes,256);
 assert(!saveConfig(cfg) && !repairEeprom() && getEepromLoadDiag().writeProtected);
 assert(memcmp(future,EEPROM.bytes,256)==0);
 assert(!savePpsCheckpointHz(nominalHz) && memcmp(future,EEPROM.bytes,256)==0);
 assert(factoryResetConfig(cfg) && loadConfig(loaded));
 assert(!getEepromLoadDiag().writeProtected);
 // Protection also applies when a good current record exists at address 128.
 EEPROM.reset(); assert(saveConfig(cfg)); assert(repairEeprom());
 memset(EEPROM.bytes, 0xFF, 128);
 EEPROM.bytes[64]=0x45; EEPROM.bytes[65]=0x50; EEPROM.bytes[66]=99; EEPROM.bytes[76]=0xA5;
 memcpy(future,EEPROM.bytes,256);
 assert(loadConfig(loaded) && getEepromLoadDiag().writeProtected);
 assert(!saveConfig(cfg) && memcmp(future,EEPROM.bytes,256)==0);
 assert(!savePpsCheckpointHz(nominalHz) && memcmp(future,EEPROM.bytes,256)==0);
 // v6 migration preserves both original slots until the new journal commits.
 EEPROM.reset(); assert(saveConfig(cfg));
 EEPROM.bytes[2]=6; EEPROM.bytes[3]=30; EEPROM.bytes[4]=1; EEPROM.bytes[5]=1;
 auto oldCrc=computeCRC16(EEPROM.bytes+16,30);
 EEPROM.bytes[10]=oldCrc; EEPROM.bytes[11]=oldCrc>>8;
 memcpy(EEPROM.bytes+64,EEPROM.bytes,46);
 // The second legacy record is newer; migration must continue its sequence.
 EEPROM.bytes[64+6]=99; EEPROM.bytes[64+7]=0; EEPROM.bytes[64+8]=0; EEPROM.bytes[64+9]=0;
 assert(loadConfig(loaded) && getEepromLoadDiag().migrationPending);
 assert(loadPpsCheckpointHz() == 0);
 uint8_t legacySettings[checkpointBase]; memcpy(legacySettings,EEPROM.bytes,sizeof legacySettings);
 assert(savePpsCheckpointHz(nominalHz - 123));
 assert(memcmp(EEPROM.bytes,legacySettings,sizeof legacySettings)==0);
 uint8_t legacy[256]; memcpy(legacy,EEPROM.bytes,256);
 for (int cut=0;cut<80;++cut) {
   memcpy(EEPROM.bytes,legacy,256); EEPROM.updates=0; EEPROM.cut=cut;
   assert(loadConfig(loaded) && loaded.opticalBlockedHigh==1 && loaded.receiverProfile==0);
   const bool migrated=migrateEepromConfig();
   assert(memcmp(EEPROM.bytes,legacy,128)==0);
   assert(memcmp(EEPROM.bytes+checkpointBase,legacy+checkpointBase,
                 sizeof legacy-checkpointBase)==0);
   assert(loadPpsCheckpointHz() == nominalHz - 123);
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
 assert(Tunables::verbosity==0);
 assert(loaded.receiverProfile==GNSS_TARGET && getCurrentConfig().receiverProfile==GNSS_TARGET);
 assert(tunableReports==oldTunables+1);
 assert(ppsConfigReports==oldPps);
 assert(sampleConfigReports==oldCfg+1 && schemaReports==oldSchemas+1);
 assert(loaded.opticalBlockedHigh==1 && loaded.ppsFastShift==PPS_FAST_SHIFT_DEFAULT);

}
