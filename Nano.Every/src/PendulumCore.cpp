#include "Config.h"

#include <Arduino.h>
#include <stdio.h>
#include "PendulumProtocol.h"
#include "SerialParser.h"
#include "EEPROMConfig.h"
#include "PendulumCore.h"
#include "PendulumCapture.h"
#include "PeriodAssembler.h"
#include "StatusTelemetry.h"
#include "CaptureInit.h"
#include "PpsValidator.h"
#include "PpsEdgeFilter.h"
#include "PpsDiagnostics.h"
#include "DiagnosticEventQueue.h"
#include "FreqDiscipliner.h"
#include "PlatformTime.h"
#include "PpsFreshness.h"
#include "PendulumTelemetry.h"
#include "RestartBreadcrumbs.h"
#include "TimingReference.h"

static_assert(sizeof(uint16_t) == 2, "Expected 16-bit capture modulo domain");
static_assert(sizeof(uint32_t) == 4, "Expected 32-bit PPS tick domain");

static inline uint32_t elapsed32(uint32_t now, uint32_t then) {
  return (uint32_t)(now - then);
}

GpsStatus gpsStatus = GpsStatus::NO_PPS;

uint8_t ppsReferenceStatus() { return uint8_t(gpsStatus); }

static PpsValidator gPpsValidator;
bool ppsHealthValid() { return gPpsValidator.isValid(); }
static PpsEdgeFilter gPpsEdgeFilter;
static FreqDiscipliner gFreqDiscipliner;

// A checkpoint seeds only the frequency filters. All PPS evidence starts fresh.
static uint32_t savedPpsHz;
static uint32_t lastCheckpointAttemptMs;
static uint16_t cleanLockedEdges;
constexpr uint32_t checkpointIntervalMs = 3600000UL;

uint32_t ppsCheckpointHz() { return savedPpsHz; }

static void resetFrequencyTracking() {
  cleanLockedEdges = 0;
  gFreqDiscipliner.reset(savedPpsHz ? savedPpsHz : MAIN_CLOCK_HZ);
}

static void checkpointLockedFrequency(uint32_t now) {
  // The first locked edge anchors the next 1,200 qualified one-second intervals.
  constexpr uint16_t requiredEdges = 1201;
  if (cleanLockedEdges < requiredEdges) ++cleanLockedEdges;
  if (cleanLockedEdges < requiredEdges ||
      elapsed32(now, lastCheckpointAttemptMs) < checkpointIntervalMs) return;

  const uint32_t hz = gFreqDiscipliner.slow();
  const uint32_t change = hz > savedPpsHz ? hz - savedPpsHz : savedPpsHz - hz;
  if (validPpsCheckpoints() == PPS_CHECKPOINT_SLOTS && change < 4) return;
  // Bound retries even if a cell fails verification.
  lastCheckpointAttemptMs = now;
  if (savePpsCheckpointHz(hz)) savedPpsHz = hz;
}

static bool metadata_reemit_pending = false;
static bool startup_output_ready = false;
static bool startup_replay_requested = false;
static bool command_activity_seen = false;
static bool startup_auto_retry_pending = false;
static uint32_t startup_ready_ms = 0;
static bool pps_primed = false;
static uint32_t pps_seen_prev = 0;
static uint32_t last_pps_isr_change_ms = 0;
static uint32_t last_pps_processed_ms = 0;
static uint32_t pps_queue_time_known_ms = 0;
static uint32_t pps_ambiguous_through = 0;
static bool pps_ambiguous_backlog = false;
static DiagnosticEventQueue<PpsDiagnosticRecord, 3> pps_diagnostic_events;
static PpsDiagnosticRecord pps_diagnostic_current;
static uint32_t last_pps_diagnostic_ms = 0;
static uint32_t last_pps_diagnostic_failure_ms = 0;
static bool pps_diagnostic_retry_pending = false;
static uint8_t pps_diagnostic_freshness_failures = 0;
#if ENABLE_PERIODIC_SERIAL_DIAG_STS
static uint32_t last_serial_diag_telemetry_ms = 0;
#endif
#if ENABLE_TCB_LATENCY_DIAG
static uint32_t tcb_latency_last_summary_ms = 0;
#endif

static uint8_t ppsDiagnosticFailureMask() {
  uint8_t failures = pps_diagnostic_freshness_failures | gPpsValidator.diagnosticFailureMask();
#if GNSS_HAS_RECEIVER
  if (!referencePpsAllowed()) failures |= PpsFailure::ReferenceIneligible;
#endif
  return failures;
}

static void refreshPpsDiagnosticContext(uint32_t now_ms) {
  auto& record = pps_diagnostic_current;
  record.ms = now_ms;
  record.last_isr_ms = last_pps_isr_change_ms;
  record.reference_failures = referenceFailureMask();
}

static void stagePpsDiagnosticEvidence(uint32_t interval_ticks = 0U,
                                       uint8_t sample_class = PPS_DIAGNOSTIC_NO_SAMPLE) {
  auto& record = pps_diagnostic_current;
  record.interval_ticks = interval_ticks;
  record.ok_streak = gPpsValidator.okStreak();
  record.hard_glitches = gPpsValidator.hardGlitches();
  record.sample_class = sample_class;
}

static void observePpsDiagnosticTransition(uint32_t now_ms, bool staged_evidence = false) {
  auto& record = pps_diagnostic_current;
  const uint8_t failure_mask = ppsDiagnosticFailureMask();
  const uint8_t state = uint8_t(gFreqDiscipliner.state());
  if (failure_mask == record.failure_mask && state == record.state) return;

  ++record.seq;
  record.previous_failure_mask = record.failure_mask;
  record.previous_state = record.state;
  record.failure_mask = failure_mask;
  record.state = state;
  if (auto* event = pps_diagnostic_events.append()) {
    if (!staged_evidence) stagePpsDiagnosticEvidence();
    refreshPpsDiagnosticContext(now_ms);
    *event = record;
    record.rejections = 0;
  }
}

static void notePpsDiagnosticProcessed(uint32_t now_ms) {
  pps_diagnostic_current.has_processed = true;
  pps_diagnostic_current.last_processed_ms = now_ms;
  pps_diagnostic_freshness_failures &= ~PpsFailure::ProcessingStale;
}

#define PPS_DIAG_SNPRINTF(buffer, size, format, ...) snprintf(buffer, size, format, __VA_ARGS__)

static bool emitPpsDiagnostic(const PpsDiagnosticRecord& record, bool is_event) {
  constexpr FormatBufferOwner owner = FormatBufferOwner::PendulumCore;
  char* line = tryAcquireFormatBuffer(owner);
  if (!line) return false;

  const int len = PPS_DIAG_SNPRINTF(line, CSV_PAYLOAD_MAX,
      "PPS_%s,v=1,seq=%lu,ms=%lu,fail=%02X,lost=%lu,%s=%u,ref=%04X,isr_age=%lu,proc_age=%s%lu,dt=%lu,cls=%u,streak=%u,hg=%u,rej=%02X"
#if GNSS_HAS_RECEIVER
      ",rv=2"
#endif
      ",prev=%02X,from=%u",
      is_event ? "EVT" : "DIAG", (unsigned long)record.seq, (unsigned long)record.ms,
      (unsigned)record.failure_mask, (unsigned long)pps_diagnostic_events.lost(),
      is_event ? "to" : "state", (unsigned)record.state, (unsigned)record.reference_failures,
      (unsigned long)elapsed32(record.ms, record.last_isr_ms), record.has_processed ? "" : "-",
      record.has_processed ? (unsigned long)elapsed32(record.ms, record.last_processed_ms) : 1UL,
      (unsigned long)record.interval_ticks, (unsigned)record.sample_class, (unsigned)record.ok_streak,
      (unsigned)record.hard_glitches, (unsigned)record.rejections, (unsigned)record.previous_failure_mask,
      (unsigned)record.previous_state);
  bool sent = false;
  constexpr int event_suffix_len = sizeof(",prev=00,from=0") - 1;
  if (len > event_suffix_len && len < int(CSV_PAYLOAD_MAX)) {
    // Version 1 masks are two hex digits and states are single digits.
    if (!is_event) line[len - event_suffix_len] = '\0';
    sent = trySendStatusFromOwnedBuffer(owner, StatusCode::ProgressUpdate, line);
  }
  releaseFormatBuffer(owner);
  return sent;
}

#undef PPS_DIAG_SNPRINTF

static void servicePpsDiagnostics(uint32_t now_ms) {
  if (!startup_output_ready) return;
  const auto* event = pps_diagnostic_events.front();
  if (event) {
    if (pps_diagnostic_retry_pending && elapsed32(now_ms, last_pps_diagnostic_failure_ms) < 100UL) return;
    last_pps_diagnostic_failure_ms = now_ms;
    pps_diagnostic_retry_pending = !emitPpsDiagnostic(*event, true);
    if (!pps_diagnostic_retry_pending) pps_diagnostic_events.pop();
  } else if (Tunables::periodicTimingReports() && elapsed32(now_ms, last_pps_diagnostic_ms) >= 5000UL) {
    last_pps_diagnostic_ms = now_ms;
    stagePpsDiagnosticEvidence();
    refreshPpsDiagnosticContext(now_ms);
    emitPpsDiagnostic(pps_diagnostic_current, false);
  }
}

static void updateGpsStatus() {
  switch (gFreqDiscipliner.state()) {
    case FreqDiscipliner::DiscState::DISCIPLINED: gpsStatus = GpsStatus::LOCKED; break;
    case FreqDiscipliner::DiscState::ACQUIRE: gpsStatus = GpsStatus::ACQUIRING; break;
    case FreqDiscipliner::DiscState::HOLDOVER: gpsStatus = GpsStatus::HOLDOVER; break;
    default: gpsStatus = GpsStatus::NO_PPS; break;
  }
}

#if GNSS_HAS_RECEIVER
static void serviceReferenceDiscipline(uint32_t now) {
  if (referenceTakeDisciplineLoss(now)) {
    cleanLockedEdges = 0;
    gFreqDiscipliner.observe(PpsValidator::SampleClass::GAP,false,MAIN_CLOCK_HZ,now,true);
    updateGpsStatus();
  }
}
#endif

static void servicePpsFreshness(uint32_t now_ms, uint16_t isr_timeout, uint16_t processing_timeout) {
  PpsFreshnessInputs inputs;
  inputs.now_ms = now_ms;
  inputs.last_pps_isr_change_ms = last_pps_isr_change_ms;
  inputs.last_pps_processed_ms = last_pps_processed_ms;
  inputs.pps_isr_stale_ms = isr_timeout;
  inputs.pps_processing_stale_ms = processing_timeout;
  inputs.pps_primed = pps_primed;
  const PpsFreshnessResult freshness = evaluatePpsFreshness(inputs);
  if (freshness.pps_isr_stale) pps_diagnostic_freshness_failures |= PpsFailure::IsrEdgeStale;
  else pps_diagnostic_freshness_failures &= ~PpsFailure::IsrEdgeStale;
  // Keep a processing timeout visible until a fresh capture is consumed.
  if (freshness.pps_processing_stale) pps_diagnostic_freshness_failures |= PpsFailure::ProcessingStale;
  if (!freshness.shouldResetToNoPps()) return;
#if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsSetFlag(RESTART_BC_FLAG_PPS_STALE);
#endif
  stagePpsDiagnosticEvidence();
  cleanLockedEdges = 0;
  pps_primed = false;
  gPpsValidator.reset();
#if GNSS_HAS_RECEIVER
  referencePpsDiscontinuity();
#endif
  // Anchor loss to the freshness deadline even if the foreground is late.
  if (gFreqDiscipliner.state() == FreqDiscipliner::DiscState::DISCIPLINED) {
    const uint32_t lost_at = freshness.pps_processing_stale
        ? last_pps_processed_ms + processing_timeout : last_pps_isr_change_ms + isr_timeout;
    gFreqDiscipliner.observe(PpsValidator::SampleClass::GAP, false, MAIN_CLOCK_HZ, lost_at, true);
    observePpsDiagnosticTransition(now_ms, true);
  }
  gFreqDiscipliner.observe(PpsValidator::SampleClass::GAP, false, MAIN_CLOCK_HZ, now_ms, true);
#if GNSS_HAS_RECEIVER
  gpsStatus = gFreqDiscipliner.state() == FreqDiscipliner::DiscState::HOLDOVER
      ? GpsStatus::HOLDOVER : GpsStatus::NO_PPS;
#else
  gpsStatus = GpsStatus::NO_PPS;
#endif
  observePpsDiagnosticTransition(now_ms, true);
}

void resetRuntimeStateAfterTunablesChange() {
  gpsStatus = GpsStatus::NO_PPS;
#if GNSS_HAS_RECEIVER
  referencePpsDiscontinuity();
#endif
  captureResetAndReinit();
  periodAssemblerReset();
  savedPpsHz = loadPpsCheckpointHz();
  // With an existing record, allow a full hour after reboot before writing.
  lastCheckpointAttemptMs = savedPpsHz ? 0 : uint32_t(0U - checkpointIntervalMs);
  gPpsValidator.reset();
  resetFrequencyTracking();
  pps_primed = false;
  pps_seen_prev = 0;
  last_pps_isr_change_ms = 0;
  last_pps_processed_ms = 0;
  pps_queue_time_known_ms = 0;
  pps_ambiguous_backlog = false;
  pps_diagnostic_current.has_processed = false;
  pps_diagnostic_current.failure_mask = PpsFailure::AwaitingValidStreak;
  pps_diagnostic_current.state = uint8_t(FreqDiscipliner::DiscState::FREE_RUN);
  pps_diagnostic_current.rejections = 0;
  pps_diagnostic_freshness_failures = 0;
  startup_output_ready = false;
  startup_replay_requested = false;
  command_activity_seen = false;
  startup_auto_retry_pending = false;
  startup_ready_ms = 0;
#if ENABLE_PERIODIC_SERIAL_DIAG_STS
  last_serial_diag_telemetry_ms = 0;
#endif
#if ENABLE_TCB_LATENCY_DIAG
  tcb_latency_last_summary_ms = 0;
#endif
}

void emitMetadataNow() {
  if (!startup_output_ready) {
    // Queue metadata until startup emission has completed.
    metadata_reemit_pending = true;
    return;
  }
  // A late-attaching collector needs the same provenance as a boot reader.
  emitStatusProtocolReplayRequired();
  printCsvHeader();
}

void emitStartupNow() {
  if (!startup_output_ready) {
    // Defer parser-recovery metadata until startup emission has completed.
    metadata_reemit_pending = true;
    return;
  }
  // Authoritative full startup replay contract (safe to re-emit within one boot):
  //   1) reset-cause / boot-sequence status
  //   2) startup status rows:
  //      - required identity, settings, schema and CFG
  //      - optional clock and forensic diagnostics
  //   3) current EEPROM slot health
  //   4) capture schema declarations (SCH)
  emitResetCause();
  emitStatusBootHeaders();
  emitEepromLoadStatus();
  printCsvHeader();
}

void noteSerialCommandActivity() { command_activity_seen = true; }

void noteExplicitStartupReplayRequest() {
  command_activity_seen = true;
  startup_replay_requested = true;
}

uint8_t ppsDiagnosticBufferHighWater() { return pps_diagnostic_events.highWater(); }

void pendulumSetup() {
  latchResetCauseOnceAtBoot();
  advanceBootSequenceForBoot();
  #if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsInitAtBoot();
  restartBreadcrumbsInitVlmEarly();
#endif

  gpsStatus = GpsStatus::NO_PPS;
  DATA_SERIAL.begin(SERIAL_BAUD_NANO);
  if (&CMD_SERIAL != &DATA_SERIAL) {
    CMD_SERIAL.begin(SERIAL_BAUD_NANO);
  }
  emitSetupEntryNoneIfLatchedResetFlagsNone();

  TunableConfig cfg = {};
  if (loadConfig(cfg)) {
    applyConfig(cfg);
    if (!migrateEepromConfig()) sendStatus(StatusCode::InternalError, "EEPROM migration failed; legacy record retained");
  }

  resetRuntimeStateAfterTunablesChange();

  metadata_reemit_pending = true;
  cli();
  evsys_init();
  tcb0_init_free_running();
  tcb1_init_IR_capt();
  tcb2_init_PPS_capt();
  captureMarkHardwareInitialized();
  sei();

  platformDelayMs((uint32_t)STARTUP_SERIAL_SETTLE_MS);
  startup_output_ready = true;
  startup_ready_ms = platformMillis();
  referenceBegin(); // Start transaction deadlines after the serial settle delay.
  startup_auto_retry_pending = true;

  emitResetCauseOncePerBoot();
  sendStatus(StatusCode::ProgressUpdate, "Begin setup() ...");
  emitStatusBootHeaders();
  emitEepromLoadStatus();
  sendStatus(StatusCode::ProgressUpdate, "... end setup()");
  printCsvHeader();
  metadata_reemit_pending = true;
}

void resetPpsRuntimeAfterSettingsChange() {
  const uint32_t now=platformMillis();
  stagePpsDiagnosticEvidence();
  captureDiscardPendingPps();
  pps_primed=false;
  gPpsValidator.reset();
  resetFrequencyTracking();
  gpsStatus=GpsStatus::NO_PPS;
  last_pps_processed_ms=0;
  last_pps_isr_change_ms=now;
  pps_queue_time_known_ms=now;
  pps_ambiguous_backlog=false;
  pps_seen_prev=capturePpsSeen();
  pps_diagnostic_freshness_failures = 0;
  observePpsDiagnosticTransition(now, true);
}

static uint32_t process_pps(uint8_t budget_remaining) {
  const uint32_t now_ms = platformMillis();
  const uint32_t pps_seen_now = capturePpsSeen();
  constexpr uint32_t ticks_per_ms = MAIN_CLOCK_HZ / 1000UL;
  constexpr uint32_t ambiguous_after_ms = UINT32_MAX / ticks_per_ms - 1U;
  if (now_ms - pps_queue_time_known_ms >= ambiguous_after_ms) {
    // A queued 32-bit timestamp can alias after a full capture-clock wrap.
    // Retain raw rows while marking the old sequence prefix ineligible.
    pps_ambiguous_through = pps_seen_now;
    pps_ambiguous_backlog = true;
    pps_queue_time_known_ms = now_ms;
  }
  if (pps_seen_now != pps_seen_prev) {
    const uint32_t pps_seen_delta = (uint32_t)(pps_seen_now - pps_seen_prev);
    pps_seen_prev = pps_seen_now;
    last_pps_isr_change_ms = now_ms;
    #if ENABLE_RESTART_BREADCRUMBS
    restartBreadcrumbsNotifyPpsIsrEdge(now_ms, pps_seen_delta);
#endif
  }

  const uint16_t isr_timeout = Tunables::ppsIsrStaleMsActive();
  const uint16_t processing_timeout = Tunables::ppsStaleMsActive();
  servicePpsFreshness(now_ms, isr_timeout, processing_timeout);

#if GNSS_HAS_RECEIVER
  serviceReferenceDiscipline(now_ms);
#endif

  // Replay the recording contract once after startup settles.
  const bool startup_reemit_due =
      now_ms >= (uint32_t)Tunables::ppsConfigReemitDelayMsActive();
  if (startup_output_ready && metadata_reemit_pending && startup_reemit_due) {
    emitMetadataNow();
    metadata_reemit_pending = false;
  }

  // Backup only: one bounded full startup replay retry after boot.
  // Suppress once host command traffic appears or host explicitly requests replay.
  if (startup_output_ready && startup_auto_retry_pending) {
    if (command_activity_seen || startup_replay_requested) {
      startup_auto_retry_pending = false;
    } else if (elapsed32(now_ms, startup_ready_ms) >= (uint32_t)STARTUP_FULL_REPLAY_RETRY_DELAY_MS) {
      emitStartupNow();
      startup_auto_retry_pending = false;
    }
  }

  PpsCapture cap{};
  while (budget_remaining && captureTryPopPps(&cap)) {
    --budget_remaining;
    const uint32_t t = cap.edge32;
#if GNSS_HAS_RECEIVER
    serviceReferenceDiscipline(platformMillis());
    bool published = false;
#endif
    if (startup_output_ready) {
      CanonicalPpsSample canonicalPps{};
      canonicalPps.seq = cap.seq;
      canonicalPps.edge_tcb0 = cap.edge32;
#if CPS_HAS_CAPTURE_DIAGNOSTICS
      canonicalPps.now32 = cap.now32;
      canonicalPps.cap16 = cap.cap16;
      canonicalPps.latency16 = cap.latency16;
#endif
      canonicalPps.gps_status = gpsStatus;
      canonicalPps.holdover_age_ms = gFreqDiscipliner.holdoverAgeMs();
      canonicalPps.drop_pps = captureDroppedPpsEvents();
#if GNSS_HAS_RECEIVER
      published = sendCanonicalPpsSample(canonicalPps);
#else
      (void)sendCanonicalPpsSample(canonicalPps);
#endif
    }

    // A cooperative writer can block after the entry freshness check.
    const uint32_t assessed_ms = platformMillis();
    if (assessed_ms - pps_queue_time_known_ms >= ambiguous_after_ms) {
      pps_ambiguous_through = capturePpsSeen();
      pps_ambiguous_backlog = true;
      pps_queue_time_known_ms = assessed_ms;
    }
    const int32_t beyond_boundary = int32_t(cap.seq - pps_ambiguous_through);
    const bool ambiguous = pps_ambiguous_backlog && beyond_boundary <= 0;
    if (beyond_boundary >= 0) pps_ambiguous_backlog = false;
    const uint32_t age_ms = (tcb0NowCoherentMainLoop() - t) / ticks_per_ms;
    const uint32_t capture_ms = assessed_ms - age_ms;
    if (cap.seq == capturePpsSeen())
      last_pps_isr_change_ms = ambiguous ? assessed_ms - isr_timeout - 1U : capture_ms;
    if (ambiguous || age_ms > processing_timeout || age_ms > isr_timeout) {
      servicePpsFreshness(assessed_ms, isr_timeout, processing_timeout);
      continue;
    }
    last_pps_processed_ms = capture_ms;
    notePpsDiagnosticProcessed(capture_ms);
#if ENABLE_RESTART_BREADCRUMBS
    restartBreadcrumbsNotifyPpsProcessed(assessed_ms);
#endif

    if (!pps_primed) {
      pps_primed = true;
      gPpsEdgeFilter.prime(t);
      observePpsDiagnosticTransition(assessed_ms);
      continue;
    }

    // A recovery sample replaces the reference before we record its direction.
    const uint32_t prior_ref = gPpsValidator.referenceTicks();
    const PpsEdgeFilter::Sample filtered = gPpsEdgeFilter.observe(t, gPpsValidator);
    const uint32_t pps_dt32_ticks = filtered.interval_ticks;
    const PpsValidator::SampleClass cls = filtered.cls;
    const bool anomaly = (cls != PpsValidator::SampleClass::OK);
    if (filtered.early_extra) {
      cleanLockedEdges = 0;
#if GNSS_HAS_RECEIVER
      referencePpsDiscontinuity();
      serviceReferenceDiscipline(assessed_ms);
#endif
      pps_diagnostic_current.rejections |= PpsRejection::Early;
      // PCPS was already emitted above. Do not update calibration, health or
      // lock streaks for an edge outside the expected pulse window.
      continue;
    }
    if (anomaly) {
      pps_diagnostic_current.rejections |= pps_dt32_ticks < prior_ref
          ? PpsRejection::Early : PpsRejection::Late;
    }
    gPpsValidator.observe(cls, pps_dt32_ticks, assessed_ms);
    if (cls == PpsValidator::SampleClass::OK) {
      #if ENABLE_RESTART_BREADCRUMBS
      restartBreadcrumbsNotifyAcceptedPpsSample(cap.seq, cap.edge32, cap.now32, now_ms);
#endif
    }

    // Exactly one interval-health algorithm serves every source. A managed
    // receiver can resume a corroborated reporting hold on this good edge.
    bool resume = false;
#if GNSS_HAS_RECEIVER
    // Canonical output can cooperatively drain NMEA. Apply a frame's veto
    // before using this sample, without changing the emitted pre-edge row.
    serviceReferenceDiscipline(assessed_ms);
    resume=referenceObservePps(cap.seq,t,assessed_ms,!anomaly,published);
    serviceReferenceDiscipline(assessed_ms);
#endif
    const bool pps_valid=gPpsValidator.isValid()
#if GNSS_HAS_RECEIVER
        && referencePpsAllowed()
#endif
        ;
    gFreqDiscipliner.observe(cls,pps_valid,pps_dt32_ticks,assessed_ms,anomaly,resume);
    updateGpsStatus();
    if (gpsStatus == GpsStatus::LOCKED && !anomaly && !gFreqDiscipliner.unlockStreak()) {
      checkpointLockedFrequency(assessed_ms);
    } else {
      cleanLockedEdges = 0;
    }
    stagePpsDiagnosticEvidence(pps_dt32_ticks,uint8_t(cls));
    observePpsDiagnosticTransition(assessed_ms,true);
  }
  // The source gate can change on a pass with no validator sample.
  const uint32_t completed_ms=platformMillis();
  // A budget-limited pass can leave older captures behind.
  if (budget_remaining) pps_queue_time_known_ms = completed_ms;
  observePpsDiagnosticTransition(completed_ms);
  return completed_ms;
}

#if ENABLE_TCB_LATENCY_DIAG
static void processTcbLatencyDiagnostics(uint32_t now_ms) {
  static TcbLatencyStats stats[TCB_LATENCY_CHANNELS];

  TcbLatencyTraceEvent ev{};
  // Each trace can block on UART space while ISRs refill the ring. Leave
  // unprocessed events queued and return to optical/PPS work every pass.
  uint8_t budget = TCB_LATENCY_BUDGET_PER_LOOP;
  while (budget-- && captureTryPopTcbLatencyTrace(&ev)) {
    auto* bucket = (ev.tcb == 2U) ? &stats[2] :
        (ev.edge_kind == TCB_LATENCY_EDGE_TICK) ? &stats[0] : &stats[1];
    bucket->count++;
    bucket->last = ev.latency16;
    if (ev.latency16 < bucket->min) bucket->min = ev.latency16;
    if (ev.latency16 > bucket->max) bucket->max = ev.latency16;
    const bool is_spike = ev.latency16 >= (uint16_t)TCB_LATENCY_SPIKE_THRESHOLD_CYCLES;
    if (is_spike) bucket->spikes++;
    // Keep draining the capture ring even when trace output is muted.
    if (Tunables::fullDiagnostics() && (ENABLE_TCB_LATENCY_TRACE_ALL || is_spike)) {
      emit_tcb_latency_trace_event(now_ms, ev);
    }
  }

  if ((uint32_t)(now_ms - tcb_latency_last_summary_ms) >= (uint32_t)TCB_LATENCY_SUMMARY_PERIOD_MS) {
    tcb_latency_last_summary_ms = now_ms;
    if (Tunables::fullDiagnostics()) {
      emit_tcb_latency_summary(now_ms, captureDroppedTcbLatencyTraceEvents(), stats);
    }
    for (auto& bucket : stats) bucket = TcbLatencyStats{};
  }
}
#endif

void pendulumLoop() {
  const uint32_t now_ms = platformMillis();
  #if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsSetLoopPhase(RESTART_BC_LOOP_PHASE_LOOP_TOP);
  restartBreadcrumbsMainloopTick(now_ms);
#endif
  #if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsSetLoopPhase(RESTART_BC_LOOP_PHASE_SERIAL_COMMANDS);
#endif
  processSerialCommands();
#if GNSS_HAS_RECEIVER
  referenceService();
  if(referenceConsumeReset())resetPpsRuntimeAfterSettingsChange();
#endif
  #if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsSetLoopPhase(RESTART_BC_LOOP_PHASE_PPS_PROCESS);
#endif
  const uint32_t pps_now_ms = process_pps(PPS_PROCESS_BUDGET_PER_LOOP);
#if GNSS_HAS_RECEIVER
  referencePublishPpsUtc();
#endif
#if ENABLE_TCB_LATENCY_DIAG
  processTcbLatencyDiagnostics(now_ms);
#endif
  #if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsSetLoopPhase(RESTART_BC_LOOP_PHASE_PERIOD_EDGE_SCAN);
#endif
  periodAssemblerProcessEdges();

  #if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsSetLoopPhase(RESTART_BC_LOOP_PHASE_PERIOD_POP_EMIT);
#endif
  uint8_t period_budget = PERIOD_PROCESS_BUDGET_PER_LOOP;
  PeriodRecord record{};
  while (period_budget-- > 0U && periodAssemblerTryPeekOldest(&record)) {

    if (!startup_output_ready) {
      break;
    }
    CanonicalSwingSample canonical{};
    canonical.seq = record.period_seq;
    canonical.edge0_tcb0 = record.edge0_tcb0;
    canonical.edge1_tcb0 = record.edge1_tcb0;
    canonical.edge2_tcb0 = record.edge2_tcb0;
    canonical.edge3_tcb0 = record.edge3_tcb0;
    canonical.edge4_tcb0 = record.edge4_tcb0;
    canonical.drop_ir = captureDroppedIrEvents();
    canonical.drop_pps = captureDroppedPpsEvents();
    canonical.drop_swing = captureDroppedPeriodRecords();
    const bool emitted = sendCanonicalPeriodSample(canonical);

    if (!emitted) {
      // Keep oldest row pending for retry on a later pass.
      periodAssemblerRecordEmitAttemptFailed();
      break;
    }
    if (!periodAssemblerRetireOldest()) {
      // Defensive consistency guard: treat as transient failure and retry later.
      periodAssemblerRecordEmitAttemptFailed();
      break;
    }
  }

  #if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsSetLoopPhase(RESTART_BC_LOOP_PHASE_PERIODIC_TELEMETRY);
#endif
#if ENABLE_PERIODIC_SERIAL_DIAG_STS
  if (startup_output_ready && Tunables::fullDiagnostics() &&
      (uint32_t)(now_ms - last_serial_diag_telemetry_ms) >= (uint32_t)SERIAL_DIAG_PERIOD_MS) {
    last_serial_diag_telemetry_ms = now_ms;
    emitStatusSerialDiagnostics();
  }
#endif
  servicePpsDiagnostics(pps_now_ms);
}
