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
#if ENABLE_GNSS_CONTROL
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
      "PPS_%s,v=1,seq=%lu,ms=%lu,fail=%02X,lost=%lu,%s=%u,ref=%04X,isr_age=%lu,proc_age=%s%lu,dt=%lu,cls=%u,streak=%u,hg=%u,prev=%02X,from=%u",
      is_event ? "EVT" : "DIAG", (unsigned long)record.seq, (unsigned long)record.ms,
      (unsigned)record.failure_mask, (unsigned long)pps_diagnostic_events.lost(),
      is_event ? "to" : "state", (unsigned)record.state, (unsigned)record.reference_failures,
      (unsigned long)elapsed32(record.ms, record.last_isr_ms), record.has_processed ? "" : "-",
      record.has_processed ? (unsigned long)elapsed32(record.ms, record.last_processed_ms) : 1UL,
      (unsigned long)record.interval_ticks, (unsigned)record.sample_class, (unsigned)record.ok_streak,
      (unsigned)record.hard_glitches, (unsigned)record.previous_failure_mask,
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
  } else if (elapsed32(now_ms, last_pps_diagnostic_ms) >= 5000UL) {
    last_pps_diagnostic_ms = now_ms;
    stagePpsDiagnosticEvidence();
    refreshPpsDiagnosticContext(now_ms);
    emitPpsDiagnostic(pps_diagnostic_current, false);
  }
}

void resetRuntimeStateAfterTunablesChange() {
  gpsStatus = GpsStatus::NO_PPS;
  captureResetAndReinit();
  periodAssemblerReset();
  gPpsValidator.reset();
  gFreqDiscipliner.reset((uint32_t)MAIN_CLOCK_HZ);
  pps_primed = false;
  pps_seen_prev = 0;
  last_pps_isr_change_ms = 0;
  last_pps_processed_ms = 0;
  pps_diagnostic_current.has_processed = false;
  pps_diagnostic_current.failure_mask = PpsFailure::AwaitingValidStreak;
  pps_diagnostic_current.state = uint8_t(FreqDiscipliner::DiscState::FREE_RUN);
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
  // emit meta stays intentionally narrow for parser/schema recovery only.
  // Emit only the metadata contract in strict order:
  //   1) CFG metadata row
  //   2) capture schema declarations (SCH)
  emitStatusSampleConfig();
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
  //      - REQUIRED protocol replay (always compiled): schema+CFG
  //      - optional diagnostics (build/flags/clock/tunables/forensics)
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

  pinMode(ledPin, OUTPUT);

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
  gFreqDiscipliner.reset((uint32_t)MAIN_CLOCK_HZ);
  gpsStatus=GpsStatus::NO_PPS;
  last_pps_processed_ms=0;
  last_pps_isr_change_ms=now;
  pps_seen_prev=capturePpsSeen();
  pps_diagnostic_freshness_failures = 0;
  observePpsDiagnosticTransition(now, true);
}

static uint32_t process_pps(uint8_t budget_remaining) {
  const uint32_t now_ms = platformMillis();
  const uint32_t pps_seen_now = capturePpsSeen();
  if (pps_seen_now != pps_seen_prev) {
    const uint32_t pps_seen_delta = (uint32_t)(pps_seen_now - pps_seen_prev);
    pps_seen_prev = pps_seen_now;
    last_pps_isr_change_ms = now_ms;
    #if ENABLE_RESTART_BREADCRUMBS
    restartBreadcrumbsNotifyPpsIsrEdge(now_ms, pps_seen_delta);
#endif
  }

  // Freshness is tracked in two domains:
  // - ppsIsrStaleMs: raw ISR edge activity via capturePpsSeen()
  // - ppsStaleMs: processed PPS samples making it through the main-loop queue
  PpsFreshnessInputs pps_freshness_inputs;
  pps_freshness_inputs.now_ms = now_ms;
  pps_freshness_inputs.last_pps_isr_change_ms = last_pps_isr_change_ms;
  pps_freshness_inputs.last_pps_processed_ms = last_pps_processed_ms;
  pps_freshness_inputs.pps_isr_stale_ms = Tunables::ppsIsrStaleMsActive();
  pps_freshness_inputs.pps_processing_stale_ms = Tunables::ppsStaleMsActive();
  pps_freshness_inputs.pps_primed = pps_primed;
  const PpsFreshnessResult pps_freshness = evaluatePpsFreshness(pps_freshness_inputs);
  if (pps_freshness.pps_isr_stale) pps_diagnostic_freshness_failures |= PpsFailure::IsrEdgeStale;
  else pps_diagnostic_freshness_failures &= ~PpsFailure::IsrEdgeStale;
  // After the freshness reset, the processing predicate is disabled until the
  // next prime. Keep the observed timeout visible until a capture is processed.
  if (pps_freshness.pps_processing_stale) pps_diagnostic_freshness_failures |= PpsFailure::ProcessingStale;
  if (pps_freshness.pps_isr_stale || pps_freshness.pps_processing_stale) {
    #if ENABLE_RESTART_BREADCRUMBS
    restartBreadcrumbsSetFlag(RESTART_BC_FLAG_PPS_STALE);
#endif
  }
  if (pps_freshness.shouldResetToNoPps()) {
    stagePpsDiagnosticEvidence();
    // Reset PPS health tracking across an outage (including timer wraps).
    // Resume from a fresh candidate, then require a plausible interval.
    pps_primed = false;
    gPpsValidator.reset();
#if ENABLE_GNSS_CONTROL
    // A delayed foreground pass must not start a new holdover clock after an
    // outage has already exceeded it. Anchor loss to the freshness boundary.
    if (gFreqDiscipliner.state()==FreqDiscipliner::DiscState::DISCIPLINED) {
      const uint32_t elapsed=now_ms-last_pps_processed_ms;
      const uint32_t timeout=Tunables::ppsStaleMsActive();
      const uint32_t lost_at=elapsed>timeout ? now_ms-(elapsed-timeout) : now_ms;
      gFreqDiscipliner.observe(PpsValidator::SampleClass::GAP,false,(uint32_t)MAIN_CLOCK_HZ,lost_at,true);
      observePpsDiagnosticTransition(now_ms, true);
    }
#endif
    gFreqDiscipliner.observe(PpsValidator::SampleClass::GAP, false, (uint32_t)MAIN_CLOCK_HZ, now_ms, true);
#if ENABLE_GNSS_CONTROL
    gpsStatus = gFreqDiscipliner.state()==FreqDiscipliner::DiscState::HOLDOVER
        ? GpsStatus::HOLDOVER : GpsStatus::NO_PPS;
#else
    gpsStatus = GpsStatus::NO_PPS;
#endif
    observePpsDiagnosticTransition(now_ms, true);
  }

  // Re-emit startup metadata exactly once from the runtime path after startup
  // settles, so consumers can recover if the initial boot burst was missed.
  // Keep this deterministic/minimal (CFG + SCH only) to avoid recovery noise.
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
  while (budget_remaining-- > 0U && captureTryPopPps(&cap)) {
    uint32_t t = cap.edge32;
    if (startup_output_ready) {
      CanonicalPpsSample canonicalPps{};
      canonicalPps.seq = cap.seq;
      canonicalPps.edge_tcb0 = cap.edge32;
      canonicalPps.now32 = cap.now32;
      canonicalPps.cap16 = cap.cap16;
      canonicalPps.latency16 = cap.latency16;
      canonicalPps.gps_status = gpsStatus;
      canonicalPps.holdover_age_ms = gFreqDiscipliner.holdoverAgeMs();
      canonicalPps.drop_pps = captureDroppedPpsEvents();
#if ENABLE_GNSS_CONTROL
      if (sendCanonicalPpsSample(canonicalPps)) referenceNotePpsCapture(cap.seq, t, now_ms);
#else
      (void)sendCanonicalPpsSample(canonicalPps);
#endif
    }

    if (!pps_primed) {
      pps_primed = true;
      gPpsEdgeFilter.prime(t);
      last_pps_processed_ms = now_ms;
      notePpsDiagnosticProcessed(now_ms);
      #if ENABLE_RESTART_BREADCRUMBS
      restartBreadcrumbsNotifyPpsProcessed(now_ms);
#endif
      observePpsDiagnosticTransition(now_ms);
      continue;
    }

    last_pps_processed_ms = now_ms;
    notePpsDiagnosticProcessed(now_ms);
#if ENABLE_RESTART_BREADCRUMBS
    restartBreadcrumbsNotifyPpsProcessed(now_ms);
#endif

    const PpsEdgeFilter::Sample filtered = gPpsEdgeFilter.observe(t, gPpsValidator);
    const uint32_t pps_dt32_ticks = filtered.interval_ticks;
    const PpsValidator::SampleClass cls = filtered.cls;
    if (filtered.early_extra) {
      // PCPS was already emitted above. Do not update calibration, health or
      // lock streaks for an edge outside the expected pulse window.
      continue;
    }
    gPpsValidator.observe(cls, pps_dt32_ticks, now_ms);
    if (cls == PpsValidator::SampleClass::OK) {
      #if ENABLE_RESTART_BREADCRUMBS
      restartBreadcrumbsNotifyAcceptedPpsSample(cap.seq, cap.edge32, cap.now32, now_ms);
#endif
    }

    // Exactly one existing PPS interval-health algorithm serves every source.
    // Receiver/source assurance only gates use of that health for disciplining.
    const bool pps_valid = gPpsValidator.isValid()
#if ENABLE_GNSS_CONTROL
        && referencePpsAllowed()
#endif
        ;
    const bool anomaly = (cls != PpsValidator::SampleClass::OK);
    gFreqDiscipliner.observe(cls, pps_valid, pps_dt32_ticks, now_ms, anomaly);
    stagePpsDiagnosticEvidence(pps_dt32_ticks, uint8_t(cls));
    observePpsDiagnosticTransition(now_ms, true);


    switch (gFreqDiscipliner.state()) {
      case FreqDiscipliner::DiscState::DISCIPLINED: gpsStatus = GpsStatus::LOCKED; break;
      case FreqDiscipliner::DiscState::ACQUIRE: gpsStatus = GpsStatus::ACQUIRING; break;
      case FreqDiscipliner::DiscState::HOLDOVER: gpsStatus = GpsStatus::HOLDOVER; break;
      default: gpsStatus = GpsStatus::NO_PPS; break;
    }
  }
  // The source gate can change on a pass with no validator sample.
  observePpsDiagnosticTransition(now_ms);
  return now_ms;
}

#if ENABLE_TCB_LATENCY_DIAG
static void processTcbLatencyDiagnostics(uint32_t now_ms) {
  struct Bucket {
    uint32_t count = 0;
    uint16_t last = 0;
    uint16_t min = 0xFFFFu;
    uint16_t max = 0;
    uint32_t spikes = 0;
  };
  static Bucket tick;
  static Bucket tock;
  static Bucket pps;

  TcbLatencyTraceEvent ev{};
  while (captureTryPopTcbLatencyTrace(&ev)) {
    Bucket* bucket = (ev.tcb == 2U) ? &pps : ((ev.edge_kind == TCB_LATENCY_EDGE_TICK) ? &tick : &tock);
    bucket->count++;
    bucket->last = ev.latency16;
    if (ev.latency16 < bucket->min) bucket->min = ev.latency16;
    if (ev.latency16 > bucket->max) bucket->max = ev.latency16;
    const bool is_spike = ev.latency16 >= (uint16_t)TCB_LATENCY_SPIKE_THRESHOLD_CYCLES;
    if (is_spike) bucket->spikes++;
    if (ENABLE_TCB_LATENCY_TRACE_ALL || is_spike) {
      emit_tcb_latency_trace_event(now_ms, ev);
    }
  }

  if ((uint32_t)(now_ms - tcb_latency_last_summary_ms) >= (uint32_t)TCB_LATENCY_SUMMARY_PERIOD_MS) {
    tcb_latency_last_summary_ms = now_ms;
    emit_tcb_latency_summary(now_ms, captureDroppedTcbLatencyTraceEvents(),
                             tick.count, tick.last, tick.count ? tick.min : 0U, tick.max, tick.spikes,
                             tock.count, tock.last, tock.count ? tock.min : 0U, tock.max, tock.spikes,
                             pps.count, pps.last, pps.count ? pps.min : 0U, pps.max, pps.spikes);
    tick = Bucket{};
    tock = Bucket{};
    pps = Bucket{};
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
#if ENABLE_GNSS_CONTROL
  referenceService();
  if(referenceConsumeReset())resetPpsRuntimeAfterSettingsChange();
#endif
  #if ENABLE_RESTART_BREADCRUMBS
  restartBreadcrumbsSetLoopPhase(RESTART_BC_LOOP_PHASE_PPS_PROCESS);
#endif
  const uint32_t pps_now_ms = process_pps(PPS_PROCESS_BUDGET_PER_LOOP);
#if ENABLE_GNSS_CONTROL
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
  if (startup_output_ready &&
      (uint32_t)(now_ms - last_serial_diag_telemetry_ms) >= (uint32_t)SERIAL_DIAG_PERIOD_MS) {
    last_serial_diag_telemetry_ms = now_ms;
    emitStatusSerialDiagnostics();
  }
#endif
  servicePpsDiagnostics(pps_now_ms);
}
