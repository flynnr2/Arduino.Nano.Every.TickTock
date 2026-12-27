#include "Config.h"

#include <Arduino.h>
#include <stdio.h>
#include <string.h>

#include "PendulumCommands.h"
#include "PendulumProtocol.h"
#include "SerialParser.h"
#include "StatusTelemetry.h"
#include "StsHeader.h"
#include "TunableRegistry.h"
#include "TimingReference.h"
#include "PpsValidator.h"
#include "FreqDiscipliner.h"
#include "PendulumCore.h"
#include "ClockSource.h"
#include "EEPROMConfig.h"
#include "ResetCauseEarly.h"
#include "RestartBreadcrumbs.h"
#include "PeriodAssembler.h"


namespace {
uint16_t g_boot_sequence_for_telemetry = 0;
bool g_reset_cause_latched = false;
uint8_t g_latched_rstfr = 0;
uint8_t g_late_observed_rstfr = 0;
bool g_latched_rstfr_uses_early = false;
bool g_latched_rstfr_early_valid = false;
bool g_reset_cause_emitted_once_this_boot = false;
bool g_setup_entry_none_emitted_once_this_boot = false;

// Forensic boot sequence tracking:
// - Retained in .noinit to survive software/watchdog/external resets.
// - Reseeded only on fresh sessions (POR/BOR/UPDI), or if cookie is invalid.
uint16_t g_boot_seq_noinit __attribute__((section(".noinit")));
uint16_t g_boot_seq_cookie_noinit __attribute__((section(".noinit")));
constexpr uint16_t BOOT_SEQ_COOKIE = 0xB007;

// StatusTelemetry formatting concurrency contract:
// - Non-ISR boot/status emitters invoked from setup/main loop.
// - May overlap with SerialParser (owner 1) and PendulumCore (owner 3) formatting attempts.
// - This module uses owner id 2 (FormatBufferOwner::StatusTelemetry).
char* prepareStatusLineBuf() {
  return tryAcquireFormatBuffer(FormatBufferOwner::StatusTelemetry);
}

void releaseStatusLineBuf() {
  releaseFormatBuffer(FormatBufferOwner::StatusTelemetry);
}

// Both config rows share a field list, with independently bounded payloads.
int __attribute__((noinline)) formatSampleConfig(char* out, size_t capacity) {
  return snprintf(out, capacity,
                  "%s=%u,%s=%lu,%s=%s,%s=%s,%s=%s,%s=%s,fw=%s"
#if GNSS_HAS_RECEIVER
                  ",pps_utc=rmc_v1,pps_utc_min_ms=%u,pps_utc_max_ms=%u"
#endif
                  ,
                  CFG_KEY_PROTOCOL_VERSION, (unsigned int)PROTOCOL_VERSION,
                  CFG_KEY_NOMINAL_HZ, (unsigned long)MAIN_CLOCK_HZ,
                  CFG_KEY_CANONICAL_SWING_TAG, TAG_CSW,
                  CFG_KEY_CANONICAL_SWING_SCHEMA, CANONICAL_SWING_SCHEMA_ID,
                  CFG_KEY_CANONICAL_PPS_TAG, TAG_CPS,
                  CFG_KEY_CANONICAL_PPS_SCHEMA, EMITTED_PPS_SCHEMA_ID,
                  FW_VERSION
#if GNSS_HAS_RECEIVER
                  , (unsigned int)PPS_UTC_MIN_MS,
                  (unsigned int)PPS_UTC_MAX_MS
#endif
                  );
}

void emitBuildIdentity() {
  char* line = prepareStatusLineBuf();
  if (!line) return;
  const int n = snprintf(line, CSV_PAYLOAD_MAX,
                         "build_id,git=%s,dirty=%s,flags=%04x,pps_utc=%u,stack_canary=%u,gnss_target=" GNSS_TARGET_NAME
#if ENABLE_GNSS_DIAGNOSTICS && GNSS_HAS_RECEIVER
                         ",gnss_diag=1,buf=%u"
#else
                         ",gnss_diag=0,buf=%u"
#endif
#if ENABLE_RMC_STATS
                         ",rmc_stats=1"
#endif
                         , GIT_SHA, StsHeader::dirtyField(),
                         (unsigned int)StsHeader::identityFlags(),
                         (unsigned int)StsHeader::ppsUtcField(),
                         (unsigned int)StsHeader::stackCanaryField(),
                         (unsigned int)ENABLE_BUFFER_DIAGNOSTICS);
  if (n > 0 && n < (int)CSV_PAYLOAD_MAX) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry,
                             StatusCode::ProgressUpdate, line,
                             EmissionReliability::Required);
  }
  releaseStatusLineBuf();
}

void emitSchemaHeader() {
  char* line = prepareStatusLineBuf();
  if (!line) return;
  const int n = snprintf(line,
                         CSV_PAYLOAD_MAX,
                         "%s,sts=%u,eeprom=%u,%s=%s,%s=%s",
                         STS_FAMILY_SCHEMA,
                         (unsigned int)STS_SCHEMA_VERSION,
                         (unsigned int)EEPROM_CONFIG_VERSION_CURRENT,
                         CFG_KEY_CANONICAL_SWING_SCHEMA,
                         CANONICAL_SWING_SCHEMA_ID,
                         CFG_KEY_CANONICAL_PPS_SCHEMA,
                         EMITTED_PPS_SCHEMA_ID);
  if (n > 0) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry,
                              StatusCode::ProgressUpdate,
                              line,
                              EmissionReliability::Required);
  }
  releaseStatusLineBuf();
}

const char* eepromSlotCodeToStr(EepromSlotCode code) {
  switch (code) {
    case EepromSlotCode::Ok: return "ok";
    case EepromSlotCode::Mag: return "mag";
    case EepromSlotCode::Ver: return "ver";
    case EepromSlotCode::Len: return "len";
    case EepromSlotCode::Lay: return "lay";
    case EepromSlotCode::Crc: return "crc";
    case EepromSlotCode::Sem: return "sem";
    case EepromSlotCode::Legacy: return "v6";
    case EepromSlotCode::Ncm: return "ncm";
    default: return "ncm";
  }
}

} // namespace

void latchResetCauseOnceAtBoot() {
  if (g_reset_cause_latched) return;
  resetCauseEarlyInitNoopReference();
  g_late_observed_rstfr = RSTCTRL.RSTFR;
  g_latched_rstfr_early_valid = resetCauseEarlyValid();
  g_latched_rstfr_uses_early = g_latched_rstfr_early_valid;
  g_latched_rstfr = g_latched_rstfr_uses_early ? resetCauseEarlyRaw()
                                                : g_late_observed_rstfr;
  // Early hook already clears RSTFR in .init3. Keep late clear as fallback only.
  if (!g_latched_rstfr_uses_early) {
    RSTCTRL.RSTFR = g_late_observed_rstfr;
  }
  g_reset_cause_latched = true;
  g_reset_cause_emitted_once_this_boot = false;
  g_setup_entry_none_emitted_once_this_boot = false;
}

uint8_t getLatchedResetCause() {
  return g_latched_rstfr;
}

uint8_t getLateObservedResetCause() {
  return g_late_observed_rstfr;
}

bool latchedResetCauseUsesEarlyCapture() {
  return g_latched_rstfr_uses_early;
}

bool latchedResetCauseEarlyValid() {
  return g_latched_rstfr_early_valid;
}

bool latchedResetCauseMismatch() {
  return g_latched_rstfr_early_valid &&
         (g_latched_rstfr != g_late_observed_rstfr);
}

void setBootSequenceForTelemetry(uint16_t bootSeq) {
  g_boot_sequence_for_telemetry = bootSeq;
}

uint16_t getBootSequenceForTelemetry() {
  return g_boot_sequence_for_telemetry;
}

void formatLatchedResetFlags(char* out, size_t outLen) {
  formatResetFlagsFromRaw(getLatchedResetCause(), out, outLen);
}

void formatResetFlagsFromRaw(uint8_t rstfr, char* out, size_t outLen) {
  if (!out || outLen == 0) return;
  size_t pos = 0;

  auto appendFlag = [&](const char* flag) {
    if (pos >= outLen - 1) return;
    if (pos != 0 && pos < outLen - 1) out[pos++] = '|';
    for (size_t i = 0; flag[i] != '\0' && pos < outLen - 1; ++i) {
      out[pos++] = flag[i];
    }
    out[pos] = '\0';
  };

  out[0] = '\0';
  if (rstfr & RSTCTRL_PORF_bm) appendFlag("PORF");
  if (rstfr & RSTCTRL_BORF_bm) appendFlag("BORF");
  if (rstfr & RSTCTRL_EXTRF_bm) appendFlag("EXTRF");
  if (rstfr & RSTCTRL_WDRF_bm) appendFlag("WDRF");
  if (rstfr & RSTCTRL_SWRF_bm) appendFlag("SWRF");
  if (rstfr & RSTCTRL_UPDIRF_bm) appendFlag("UPDIRF");
  if (pos == 0) appendFlag("NONE");
}

bool shouldResetBootSeqFromLatchedCause() {
  const uint8_t rstfr = getLatchedResetCause();
  return (rstfr & (RSTCTRL_PORF_bm | RSTCTRL_BORF_bm | RSTCTRL_UPDIRF_bm)) != 0;
}

uint16_t advanceBootSequenceForBoot() {
  const bool fresh_session = shouldResetBootSeqFromLatchedCause();
  if (fresh_session || g_boot_seq_cookie_noinit != BOOT_SEQ_COOKIE) {
    g_boot_seq_noinit = 0;
  }
  g_boot_seq_cookie_noinit = BOOT_SEQ_COOKIE;

  if (g_boot_seq_noinit == 0xFFFFu) g_boot_seq_noinit = 0;
  g_boot_seq_noinit = (uint16_t)(g_boot_seq_noinit + 1u);
  setBootSequenceForTelemetry(g_boot_seq_noinit);
  return g_boot_seq_noinit;
}

void emitStatusSampleConfig() {
  char* line = prepareStatusLineBuf();
  if (!line) return;

  constexpr size_t stsFamilyLen = sizeof(STS_FAMILY_CFG);
  memcpy(line, STS_FAMILY_CFG, stsFamilyLen - 1U);
  line[stsFamilyLen - 1U] = ',';
  if (formatSampleConfig(line + stsFamilyLen, CSV_PAYLOAD_MAX - stsFamilyLen) > 0) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry, StatusCode::ProgressUpdate, line);
  }

  // STS framing modifies the buffer, so format the standalone row afresh.
  constexpr size_t cfgPrefixLen = sizeof(TAG_CFG);
  static_assert(cfgPrefixLen + CSV_PAYLOAD_MAX < CSV_LINE_MAX, "CFG row must fit the format buffer");
  memcpy(line, TAG_CFG, cfgPrefixLen - 1U);
  line[cfgPrefixLen - 1U] = ',';
  const int formatted = formatSampleConfig(line + cfgPrefixLen, CSV_PAYLOAD_MAX);
  if (formatted > 0) {
    const size_t payloadLen = formatted < static_cast<int>(CSV_PAYLOAD_MAX)
                                  ? static_cast<size_t>(formatted) : CSV_PAYLOAD_MAX - 1U;
    const size_t len = cfgPrefixLen + payloadLen + 1U;
    line[len - 1U] = '\n';
    line[len] = '\0';
    queueCSVLine(line, static_cast<int>(len), EmissionReliability::Required);
  }
  releaseStatusLineBuf();
}

#if ENABLE_CLOCK_DIAG_STS
void emitStatusClockDiagnostics() {
  const uint8_t rstfr = getLatchedResetCause();
  const uint8_t osccfg = FUSE.OSCCFG;
  const uint8_t mclkctrla = CLKCTRL.MCLKCTRLA;
  const uint8_t mclkctrlb = CLKCTRL.MCLKCTRLB;
  const uint8_t mclkstatus = CLKCTRL.MCLKSTATUS;
  const uint8_t osc20mcaliba = CLKCTRL.OSC20MCALIBA;
  const uint8_t osc20mcalibb = CLKCTRL.OSC20MCALIBB;

  const int8_t osc16err3v = (int8_t)SIGROW.OSC16ERR3V;
  const int8_t osc16err5v = (int8_t)SIGROW.OSC16ERR5V;
  const int8_t osc20err3v = (int8_t)SIGROW.OSC20ERR3V;
  const int8_t osc20err5v = (int8_t)SIGROW.OSC20ERR5V;

  const uint8_t devid0 = SIGROW.DEVICEID0;
  const uint8_t devid1 = SIGROW.DEVICEID1;
  const uint8_t devid2 = SIGROW.DEVICEID2;

  // Stack-sensitive telemetry section: reuse shared formatter buffer (main-loop only).
  char* line = prepareStatusLineBuf();
  if (!line) return;
  int n = snprintf(line,
                   CSV_PAYLOAD_MAX,
                   "clkdiag_core,f_cpu=%lu,rstfr=0x%02X,osccfg=0x%02X,mclkctrla=0x%02X,mclkctrlb=0x%02X,mclkstatus=0x%02X,osc20mcaliba=0x%02X,osc20mcalibb=0x%02X",
                   (unsigned long)F_CPU,
                   (unsigned int)rstfr,
                   (unsigned int)osccfg,
                   (unsigned int)mclkctrla,
                   (unsigned int)mclkctrlb,
                   (unsigned int)mclkstatus,
                   (unsigned int)osc20mcaliba,
                   (unsigned int)osc20mcalibb);
  if (n > 0) sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry, StatusCode::ProgressUpdate, line);

  n = snprintf(line,
               CSV_PAYLOAD_MAX,
               "clkdiag_err,osc16err3v=%d,osc16err5v=%d,osc20err3v=%d,osc20err5v=%d",
               (int)osc16err3v,
               (int)osc16err5v,
               (int)osc20err3v,
               (int)osc20err5v);
  if (n > 0) sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry, StatusCode::ProgressUpdate, line);

  n = snprintf(line,
               CSV_PAYLOAD_MAX,
               "clkdiag_id,deviceid=0x%02X%02X%02X",
               (unsigned int)devid2,
               (unsigned int)devid1,
               (unsigned int)devid0);
  if (n > 0) sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry, StatusCode::ProgressUpdate, line);

#if ENABLE_EXTCLK_HANDOFF_DIAG_STS
  const ExtClockHandoffDiagnostics handoff_diag = getExtClockHandoffDiagnostics();
  n = snprintf(line,
               CSV_PAYLOAD_MAX,
               "clkdiag_extclk,pre_delay=%u,sosc_clear=%u,sosc_poll_iter=%u,mclkctrla=0x%02X,mclkctrlb=0x%02X,mclkstatus=0x%02X",
               (unsigned int)handoff_diag.preSwitchDelayApplied,
               (unsigned int)handoff_diag.soscClearPollSucceeded,
               (unsigned int)handoff_diag.soscClearPollIterations,
               (unsigned int)handoff_diag.mclkctrla,
               (unsigned int)handoff_diag.mclkctrlb,
               (unsigned int)handoff_diag.mclkstatus);
  if (n > 0) sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry, StatusCode::ProgressUpdate, line);
#endif
  releaseStatusLineBuf();
}
#else
void emitStatusClockDiagnostics() {}
#endif

void emitStatusSerialDiagnostics() {
  char* line = prepareStatusLineBuf();
  if (!line) return;
  const int n = snprintf(line,
                         CSV_PAYLOAD_MAX,
                         "serial_diag,fmt_acq_fail=%lu,fmt_acq_fail_required=%lu,queue_reject=%lu,tx_reentry_drop=%lu,required_drop=%lu,tx_partial=%lu,tx_partial_completed=%lu,tx_partial_fenced=%lu,swing_emit_retry=%lu,swing_transport_drop=%lu",
                         (unsigned long)serialFormatAcquireFailures(),
                         (unsigned long)serialRequiredFormatAcquireFailures(),
                         (unsigned long)serialQueueRejectsInvalidArgs(),
                         (unsigned long)serialTxReentryDrops(),
                         (unsigned long)serialRequiredDrops(),
                         (unsigned long)serialPartialWrites(),
                         (unsigned long)serialPartialWriteCompletions(),
                         (unsigned long)serialPartialWriteFences(),
                         (unsigned long)periodAssemblerEmitAttemptFailedCount(),
                         (unsigned long)periodAssemblerTransportDropCount());
  if (n > 0) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry,
                              StatusCode::ProgressUpdate,
                              line,
                              EmissionReliability::Required);
  }
  releaseStatusLineBuf();
}

// Version 1 uses registry order, frozen by the wire regression. Reuse the
// shared formatter. No second configuration copy or per-setting UART line.
void emitActiveSettings() {
  char* line = prepareStatusLineBuf();
  if (!line) return;
  int used = snprintf(line, CSV_PAYLOAD_MAX, "settings,1,%lu", (unsigned long)configSequence());
  for (const TunableDescriptor* it=tunableRegistryBegin(); it!=tunableRegistryEnd(); ++it) {
    referenceDrainRx();
    if (used <= 0 || used >= (int)CSV_PAYLOAD_MAX) break;
    const int n = snprintf(line+used, CSV_PAYLOAD_MAX-used, ",%ld", (long)it->currentValue());
    if (n <= 0) { used = 0; break; }
    used += n;
  }
  if (used > 0 && used < (int)CSV_PAYLOAD_MAX) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry,
                              StatusCode::ProgressUpdate, line, EmissionReliability::Required);
  }
  releaseStatusLineBuf();
}

// Identity and effective settings precede parser readiness even on late attach.
void emitStatusProtocolReplayRequired() {
  emitBuildIdentity();
  emitActiveSettings();
  emitSchemaHeader();
  emitStatusSampleConfig();
}

// Retained forensic tools have independent opt-in gates; standard builds omit them.
void emitStatusBootDiagnostics() {
#if ENABLE_RESTART_BREADCRUMBS
  char* line = prepareStatusLineBuf();
  if (line && restartBreadcrumbsFormatPrevBootLine(line, CSV_PAYLOAD_MAX)) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry,
                             StatusCode::ProgressUpdate, line,
                             EmissionReliability::Required);
  }
  releaseStatusLineBuf();
#endif
  emitStatusClockDiagnostics();
}

void emitStatusBootHeaders() {
  emitStatusProtocolReplayRequired();
  emitStatusBootDiagnostics();
}

void emitResetCause() {
  const bool early_valid = latchedResetCauseEarlyValid();
  const uint8_t rstfr_early = early_valid ? resetCauseEarlyRaw() : 0;
  const uint8_t rstfr_late = getLateObservedResetCause();
  const bool mismatch = latchedResetCauseMismatch();
  const char* source = latchedResetCauseUsesEarlyCapture() ? "early" : "late";
  const unsigned int vlm_armed = (unsigned int)(
#if ENABLE_RESTART_BREADCRUMBS
      restartBreadcrumbsVlmArmed() ? 1U : 0U
#else
      0U
#endif
      );
  char flags_early[48];
  char flags_late[48];
  if (early_valid) {
    formatResetFlagsFromRaw(rstfr_early, flags_early, sizeof(flags_early));
  } else {
    strncpy(flags_early, "INVALID", sizeof(flags_early));
    flags_early[sizeof(flags_early) - 1] = '\0';
  }
  formatResetFlagsFromRaw(rstfr_late, flags_late, sizeof(flags_late));
  // Stack-sensitive telemetry section: reuse shared formatter buffer (main-loop only).
  char* line = prepareStatusLineBuf();
  if (!line) return;
  const int n = snprintf(line,
                         CSV_PAYLOAD_MAX,
                         "rstfr,boot_seq=%u,rstfr_early_valid=%u,rstfr_source=%s,rstfr_early_raw=0x%02X,rstfr_early_flags=%s,rstfr_late_raw=0x%02X,rstfr_late_flags=%s,rstfr_mismatch=%u,early_cap_count=%u,vlma=%u",
                         (unsigned int)g_boot_sequence_for_telemetry,
                         (unsigned int)early_valid,
                         source,
                         (unsigned int)rstfr_early,
                         flags_early,
                         (unsigned int)rstfr_late,
                         flags_late,
                         (unsigned int)mismatch,
                         (unsigned int)resetCauseEarlyCaptureCount(),
                         vlm_armed);
  if (n > 0) sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry, StatusCode::ProgressUpdate, line);
  releaseStatusLineBuf();
}

void emitResetCauseOncePerBoot() {
  if (g_reset_cause_emitted_once_this_boot) return;
  g_reset_cause_emitted_once_this_boot = true;
  emitResetCause();
}

void emitSetupEntryNoneIfLatchedResetFlagsNone() {
  if (g_setup_entry_none_emitted_once_this_boot) return;
  // Uses already-latched reset cause; emits once/boot only when flags format to NONE (raw 0x00).
  if (getLatchedResetCause() != 0U) return;
  char* line = prepareStatusLineBuf();
  if (!line) return;
  const int n = snprintf(line,
                         CSV_PAYLOAD_MAX,
                         "setup_entry_none,boot_seq=%u",
                         (unsigned int)g_boot_sequence_for_telemetry);
  if (n > 0) {
    g_setup_entry_none_emitted_once_this_boot = true;
    sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry,
                              StatusCode::ProgressUpdate,
                              line,
                              EmissionReliability::Required);
  }
  releaseStatusLineBuf();
}

void emitEepromLoadStatus() {
  char* line = prepareStatusLineBuf();
  if (!line) return;
  const EepromLoadDiag& d = getEepromLoadDiag();
  char sequence[11] = "-";
  if (d.hasSequence) {
    snprintf(sequence, sizeof(sequence), "%lu", (unsigned long)d.sequence);
  }
  const int n = snprintf(line,
                         CSV_PAYLOAD_MAX,
                         "eep,src=%c,a=%s,b=%s,seq=%s,sch=%u,loaded=%u,migrate=%u,protected=%u,pps_hz=%lu,pps_slots=%u",
                         d.source,
                         eepromSlotCodeToStr(d.slotA),
                         eepromSlotCodeToStr(d.slotB),
                         sequence,
                         (unsigned int)d.schema, (unsigned)d.loadedSchema,
                         (unsigned)d.migrationPending, (unsigned)d.writeProtected,
                         (unsigned long)ppsCheckpointHz(), (unsigned)validPpsCheckpoints());
  if (n > 0) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::StatusTelemetry,
                              StatusCode::ProgressUpdate,
                              line,
                              EmissionReliability::Required);
  }
  releaseStatusLineBuf();
}
