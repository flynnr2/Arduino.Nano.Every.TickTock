// The test runner supplies the actual production globals, reset and process_pps
// functions. Only capture I/O, serial emission, and wall-clock reads are mocked.
#include <cassert>
#include <deque>
#include <string>
#include <vector>
#include "Config.h"
#include "EEPROMConfig.h"
#include "DiagnosticEventQueue.h"
#include "PendulumProtocol.h"
#include "PendulumCapture.h"
#include "PpsDiagnostics.h"
#include "PpsValidator.h"
#include "PpsEdgeFilter.h"
#include "FreqDiscipliner.h"
#include "PpsFreshness.h"
#include "SerialParser.h"
#include "TimingReference.h"

static uint32_t test_ms, seen, test_tick, test_tick_ms;
static bool test_reference_allowed = true;
static uint16_t test_reference_failures = 0;
static unsigned discarded;
bool referencePpsAllowed() { return test_reference_allowed; }
uint16_t referenceFailureMask() { return test_reference_failures; }
static std::deque<PpsCapture> queue;
static std::vector<CanonicalPpsSample> raw;
#if GNSS_HAS_RECEIVER
bool referenceObservePps(uint32_t seq,uint32_t tick,uint32_t now,bool,bool published) {
  assert(published && !raw.empty() && raw.back().seq==seq && raw.back().edge_tcb0==tick && now==test_ms);
  return false;
}
bool referenceTakeDisciplineLoss(uint32_t) { return false; }
void referencePpsDiscontinuity() {}
#endif
static std::vector<std::string> diagnostics;
static bool diagnostic_buffer_available, diagnostic_tx_available, diagnostic_buffer_owned;
static unsigned diagnostic_tx_attempts;
static char diagnostic_buffer[CSV_LINE_MAX];
char* tryAcquireFormatBuffer(FormatBufferOwner owner) {
  assert(owner == FormatBufferOwner::PendulumCore && !diagnostic_buffer_owned);
  if (!diagnostic_buffer_available) return nullptr;
  diagnostic_buffer_owned = true;
  return diagnostic_buffer;
}
void releaseFormatBuffer(FormatBufferOwner owner) {
  assert(owner == FormatBufferOwner::PendulumCore && diagnostic_buffer_owned);
  diagnostic_buffer_owned = false;
}
bool trySendStatusFromOwnedBuffer(FormatBufferOwner owner, StatusCode code, char* line) {
  assert(owner == FormatBufferOwner::PendulumCore && diagnostic_buffer_owned);
  assert(code == StatusCode::ProgressUpdate && line == diagnostic_buffer);
  assert(std::string(line).size() < CSV_PAYLOAD_MAX);
  ++diagnostic_tx_attempts;
  if (!diagnostic_tx_available) return false;
  diagnostics.emplace_back(line);
  return true;
}
uint32_t platformMillis() { return test_ms; }
uint32_t tcb0NowCoherentMainLoop() {
  return test_tick + (test_ms - test_tick_ms) * (MAIN_CLOCK_HZ / 1000U);
}
uint32_t capturePpsSeen() { return seen; }
uint32_t captureDroppedPpsEvents() { return 0; }
void periodAssemblerReset() {}
void captureResetAndReinit() { queue.clear(); seen = 0; }
void captureDiscardPendingPps() { ++discarded; queue.clear(); }
bool captureTryPopPps(PpsCapture* cap) {
  if (queue.empty()) return false;
  *cap = queue.front();
  queue.pop_front();
  return true;
}
bool sendCanonicalPpsSample(const CanonicalPpsSample& cap) {
  raw.push_back(cap);
  return true;
}
void emitMetadataNow() {}
void emitStartupNow() {}

static unsigned saveAttempts;
static bool writeSucceeds;
static uint32_t storedHz;
static uint8_t storedCopies;
uint8_t validPpsCheckpoints() { return storedCopies; }
uint32_t loadPpsCheckpointHz() { return storedHz; }
bool savePpsCheckpointHz(uint32_t hz) {
  ++saveAttempts;
  if (writeSucceeds) {
    storedHz = hz;
    if (storedCopies < PPS_CHECKPOINT_SLOTS) ++storedCopies;
  }
  return writeSucceeds;
}

#include "pps_runtime_under_test.inc"

static const uint64_t Hz = MAIN_CLOCK_HZ;
static void reset() {
  resetRuntimeStateAfterTunablesChange();
  raw.clear();
  diagnostics.clear();
  pps_diagnostic_events = {};
  pps_diagnostic_current.seq = 0;
  last_pps_diagnostic_ms = 0;
  pps_diagnostic_retry_pending = false;
  diagnostic_buffer_available = diagnostic_tx_available = true;
  diagnostic_buffer_owned = false;
  diagnostic_tx_attempts = 0;
  test_ms = 0;
  test_tick = test_tick_ms = 0;
  startup_output_ready = true;
  test_reference_allowed = true;
  test_reference_failures = 0;
}
static PpsCapture enqueue(uint64_t tick) {
  PpsCapture cap{};
  cap.seq = ++seen;
  cap.edge32 = (uint32_t)tick;
#if CPS_HAS_CAPTURE_DIAGNOSTICS || ENABLE_RESTART_BREADCRUMBS
  cap.now32 = cap.edge32 + 151;
#endif
#if CPS_HAS_CAPTURE_DIAGNOSTICS
  cap.cap16 = (uint16_t)tick;
  cap.latency16 = 151;
#endif
  queue.push_back(cap);
  test_tick = cap.edge32;
  test_tick_ms = (uint32_t)(tick * 1000 / Hz);
  return cap;
}

static void feed(uint64_t tick) {
  const PpsCapture cap = enqueue(tick);
  test_ms = test_tick_ms;
  process_pps(8);
  servicePpsDiagnostics(test_ms);
  assert(last_pps_processed_ms == test_ms);
  assert(raw.size() == seen);
  assert(raw.back().seq == cap.seq);
  assert(raw.back().edge_tcb0 == cap.edge32);
#if CPS_HAS_CAPTURE_DIAGNOSTICS
  assert(raw.back().now32 == cap.now32);
  assert(raw.back().cap16 == cap.cap16);
  assert(raw.back().latency16 == cap.latency16);
#endif
}
static uint64_t warm(uint64_t start = 0) {
  reset();
  // Start a serviced foreground loop at the synthetic clock value.
  pps_queue_time_known_ms = uint32_t(start * 1000 / Hz);
  for (unsigned i = 0; i <= 70; ++i) feed(start + i * Hz);
  assert(gPpsValidator.isValid());
  assert(gPpsValidator.referenceTicks() == Hz);
  assert(gFreqDiscipliner.state() == FreqDiscipliner::DiscState::DISCIPLINED);
  return start + 70 * Hz;
}
static void extra_capture(uint32_t offset, uint64_t start = 0) {
  uint64_t t = warm(start);
  const uint32_t event_seq = pps_diagnostic_current.seq;
  feed(t + offset);
  assert(gPpsValidator.referenceTicks() == Hz);
  assert(gFreqDiscipliner.state() == FreqDiscipliner::DiscState::DISCIPLINED);
  assert(gFreqDiscipliner.fast() == Hz && gFreqDiscipliner.slow() == Hz);
  assert(pps_diagnostic_current.seq == event_seq);
  feed(t + Hz);
  assert(gPpsValidator.okStreak() > 60);
  assert(gPpsValidator.isValid());
  assert(gFreqDiscipliner.fast() == Hz && gFreqDiscipliner.slow() == Hz);
}

static void expectDiagnostic(const std::string& expected_fragment) {
  assert(!diagnostics.empty());
  auto comparable=diagnostics.back();
#if GNSS_HAS_RECEIVER
  const auto maskVersion=comparable.find(",rv=2");
  assert(maskVersion!=std::string::npos);
  comparable.erase(maskVersion,5);
#endif
  assert(comparable.find(expected_fragment) != std::string::npos);
}

static void testFreshnessDiagnostics() {
  reset();
  test_ms = Tunables::ppsIsrStaleMsActive();
  process_pps(0);
  assert(pps_diagnostic_current.seq == 0);
  ++test_ms;
  process_pps(0);
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",fail=21,lost=0,to=0");
  expectDiagnostic(",isr_age=2201,proc_age=-1,dt=0,cls=255,streak=0,hg=0,rej=00,prev=20,from=0");

  // Let both timers cross their limit on the first poll after lock. The
  // snapshot keeps the streak that was erased by the validator reset.
  uint64_t t = warm();
  test_ms += Tunables::ppsStaleMsActive() + 1U;
  process_pps(8);
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",fail=23,lost=0,to=3");
  expectDiagnostic(",isr_age=2201,proc_age=2201,dt=0,cls=255,streak=70,hg=0,rej=00,prev=00,from=2");
  assert(gPpsValidator.okStreak() == 0);
  const uint32_t event_seq = pps_diagnostic_current.seq;
  ++test_ms;
  process_pps(8);
  servicePpsDiagnostics(test_ms);
  assert(pps_diagnostic_current.seq == event_seq);
  feed(t + 3 * Hz);
  expectDiagnostic(",fail=20,lost=0,to=3");
  expectDiagnostic(",isr_age=0,proc_age=0,dt=0,cls=255,streak=0,hg=0,rej=00,prev=23,from=3");

  // ISR freshness and foreground processing can fail independently.
  t = warm();
  const auto old_processing_limit = Tunables::ppsStaleMs;
  Tunables::ppsStaleMs = 4500;
  test_ms += 2201U;
  process_pps(8);
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",fail=21,lost=0,to=3");
  expectDiagnostic(",prev=00,from=2");
  Tunables::ppsStaleMs = old_processing_limit;

  t = warm();
  test_ms += 2201U;
  ++seen;
  process_pps(0);
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",fail=22,lost=0,to=3");
  expectDiagnostic(",isr_age=0,proc_age=2201,");
  expectDiagnostic(",prev=00,from=2");
  ++test_ms;
  process_pps(0);
  assert(ppsDiagnosticFailureMask() == (PpsFailure::ProcessingStale | PpsFailure::AwaitingValidStreak));

  // Both timestamps use unsigned subtraction across the millis rollover.
  warm((UINT32_MAX - 71000ULL) * Hz / 1000U);
  test_ms += 2201U;
  process_pps(8);
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",ms=1200,fail=23,");
  expectDiagnostic(",isr_age=2201,proc_age=2201,");

#if GNSS_HAS_RECEIVER
  // A late poll can pass through HOLDOVER and expire it in one foreground pass.
  warm();
  test_ms += 300000U;
  process_pps(8);
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",ms=370000,fail=23,lost=0,to=3");
  expectDiagnostic(",streak=70,hg=0,rej=00,prev=00,from=2");
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",ms=370000,fail=23,lost=0,to=0");
  expectDiagnostic(",streak=70,hg=0,rej=00,prev=23,from=3");
#endif
}

static void testIntervalDiagnostics() {
  uint64_t t = warm();
  feed(t + 2 * Hz);
  expectDiagnostic(",fail=24,lost=0,to=3");
  expectDiagnostic(",dt=32000000,cls=1,streak=0,hg=0,rej=02,prev=00,from=2");
  for (unsigned i = 3; i < 7; ++i) feed(t + i * Hz);
  assert(ppsDiagnosticFailureMask() == (PpsFailure::FilteredIntervalGap | PpsFailure::AwaitingValidStreak));
  feed(t + 7 * Hz);
  expectDiagnostic(",fail=00,lost=0,to=1");
  expectDiagnostic(",prev=24,from=3");

  t = warm();
  const uint64_t hard = Hz + PpsValidator::kHardTicks() + 1U;
  const uint32_t event_seq = pps_diagnostic_current.seq;
  feed(t + hard);
  assert(gPpsValidator.isValid() && pps_diagnostic_current.seq == event_seq);
  feed(t + 2 * hard);
  expectDiagnostic(",fail=28,lost=0,to=3");
  expectDiagnostic(",dt=16020001,cls=3,streak=0,hg=2,rej=02,prev=00,from=2");
  for (unsigned i = 1; i <= PpsValidator::kValid(); ++i) feed(t + 2 * hard + i * Hz);
  expectDiagnostic(",fail=08,lost=0,to=3");
  expectDiagnostic(",prev=28,from=3");
  for (unsigned i = PpsValidator::kValid() + 1; i < PpsValidator::W_RATE; ++i) {
    feed(t + 2 * hard + i * Hz);
  }
  assert(ppsDiagnosticFailureMask() == 0 && gPpsValidator.hardGlitches() == 1);

}

static void testStartupAndRecovery() {
  reset();
  uint64_t unstable = 0;
  feed(unstable);
  for (unsigned i = 0; i < 10; ++i) {
    unstable += (i % 2 ? 95 : 105) * Hz / 100;
    feed(unstable);
    assert(!gPpsValidator.referenceTicks() && !gPpsValidator.isValid());
  }

  reset();
  feed(0);
  feed(Hz);
  feed(2 * Hz);
  feed(2994 * Hz / 1000);
  assert(!gPpsValidator.isValid() && gpsStatus == GpsStatus::NO_PPS);
  for (unsigned sec = 3; sec <= 12; ++sec) feed(sec * Hz);
  assert(gPpsValidator.referenceTicks() == Hz && gPpsValidator.isValid());

  for (unsigned sec = 13; sec <= 70; ++sec) feed(sec * Hz);
  assert(gpsStatus == GpsStatus::LOCKED);

  // A coherent but wrong initial cadence can seed the wide nominal band.
  // Real PPS intervals must recover whether the old reference is high or low.
  for (uint64_t first : {95 * Hz / 100, 105 * Hz / 100}) {
    reset();
    for (unsigned i = 0; i <= PpsValidator::startupSeedRequired(); ++i) feed(i * first);
    assert(gPpsValidator.referenceTicks() == first && !gPpsValidator.isValid());
    uint64_t t = PpsValidator::startupSeedRequired() * first;
    feed(t + Hz);
    assert(gPpsValidator.referenceTicks() == first);
    feed(t + Hz + first);
    assert(gPpsValidator.referenceTicks() == first);
    t += Hz + first;
    for (unsigned i = 1; i < PpsValidator::recoverySeedRequired(); ++i) feed(t + i * Hz);
    // Isolate the reseed from previous rejections in this reporting window.
    pps_diagnostic_current.rejections = 0;
    diagnostics.clear();
    feed(t + PpsValidator::recoverySeedRequired() * Hz);
    expectDiagnostic(first > Hz ? ",rej=01" : ",rej=02");
    assert(gPpsValidator.seedDiagnostics().source == PpsValidator::RefSeedSource::RECOVERY);
    assert(gPpsValidator.referenceTicks() == Hz && !gPpsValidator.isValid());
    assert(ppsDiagnosticFailureMask() & PpsFailure::RecoveryReseed);
    for (unsigned i = PpsValidator::recoverySeedRequired() + 1; i <= 65; ++i) feed(t + i * Hz);
    assert(gPpsValidator.referenceTicks() == Hz && gPpsValidator.isValid());
  }
}

static void testStaleBacklog() {
  for (const bool wrap : {false, true}) {
    const uint64_t t = warm();
    for (unsigned i = 1; i <= 7; ++i) enqueue(t + i * Hz);
    test_ms += wrap ? uint32_t((1ULL << 32) * 1000 / Hz) + 7500 : 11000;
    const size_t before = raw.size();
    process_pps(4);
    process_pps(4);
    assert(queue.empty() && raw.size() == before + 7);
    assert(!pps_primed && !gPpsValidator.isValid());
    assert(gFreqDiscipliner.state() != FreqDiscipliner::DiscState::ACQUIRE);
    const uint64_t fresh = test_ms * (Hz / 1000);
    for (unsigned i = 1; i <= 8; ++i) feed(fresh + i * Hz);
    assert(pps_primed && gPpsValidator.isValid());
  }

  const uint64_t t = warm();
  enqueue(t + Hz);
  const PpsCapture fresh = enqueue(t + 4 * Hz);
  test_ms = test_tick_ms;
  process_pps(4);
  assert(raw.back().seq == fresh.seq && pps_primed);
  assert(gPpsValidator.okStreak() == 0 && !gPpsValidator.isValid());

  // A delayed but still eligible capture carries its remaining freshness.
  reset();
  enqueue(0);
  test_ms = 2000;
  process_pps(4);
  assert(pps_primed && last_pps_processed_ms == 0);
  test_ms = 2201;
  process_pps(4);
  assert(!pps_primed && !gPpsValidator.isValid());
}

static void testDiagnosticDelivery() {
  reset();
  servicePpsDiagnostics(4999);
  assert(diagnostic_tx_attempts == 0);
  diagnostic_tx_available = false;
  servicePpsDiagnostics(5000);
  servicePpsDiagnostics(5001);
  assert(diagnostic_tx_attempts == 1);
  diagnostic_tx_available = true;
  servicePpsDiagnostics(10000);
  expectDiagnostic("PPS_DIAG,v=1,seq=0,ms=10000,fail=20,lost=0,state=0");
  expectDiagnostic(",proc_age=-1,dt=0,cls=255,streak=0,hg=0");
  assert(diagnostics.back().find(",prev=") == std::string::npos);

  const PpsDiagnosticRecord maximum{UINT32_MAX, UINT32_MAX, 0, 0, UINT32_MAX,
      UINT16_MAX, UINT16_MAX, PpsValidator::W_RATE, PPS_DIAGNOSTIC_NO_SAMPLE,
      0x7F, 3, true, 0x7F, 3, 0x03};
  assert(emitPpsDiagnostic(maximum, true));
  expectDiagnostic("PPS_EVT,v=1,seq=4294967295,ms=4294967295,fail=7F");
  expectDiagnostic(",ref=FFFF,isr_age=4294967295,proc_age=4294967295,dt=4294967295");
  expectDiagnostic(",cls=255,streak=65535,hg=60,rej=03,prev=7F,from=3");

#if GNSS_HAS_RECEIVER
  warm();
  const uint32_t base_seq = pps_diagnostic_current.seq;
  const unsigned base_tx_attempts = diagnostic_tx_attempts;
  const size_t base_received = diagnostics.size();
  diagnostic_tx_available = false;
  for (unsigned i = 0; i < 6; ++i) {
    ++test_ms;
    test_reference_allowed = (i % 2 != 0);
    test_reference_failures = test_reference_allowed ? 0 : 0x0411;
    process_pps(0);
    servicePpsDiagnostics(test_ms);
  }
  assert(pps_diagnostic_current.seq == base_seq + 6 && pps_diagnostic_events.lost() == 3);
  assert(diagnostic_tx_attempts == base_tx_attempts + 1 && diagnostics.size() == base_received);
  assert(gFreqDiscipliner.state() == FreqDiscipliner::DiscState::DISCIPLINED);
  diagnostic_buffer_available = false;
  servicePpsDiagnostics(test_ms + 100U);
  assert(diagnostic_tx_attempts == base_tx_attempts + 1);
  diagnostic_buffer_available = diagnostic_tx_available = true;
  servicePpsDiagnostics(test_ms + 199U);
  assert(diagnostic_tx_attempts == base_tx_attempts + 1);
  servicePpsDiagnostics(test_ms + 200U);
  expectDiagnostic("PPS_EVT,v=1,seq=" + std::to_string(base_seq + 1) + ",ms=70001");
  expectDiagnostic(",fail=40,lost=3,to=2,ref=0411,isr_age=1,proc_age=1,dt=0,cls=255");
  expectDiagnostic(",prev=00,from=2");
  servicePpsDiagnostics(test_ms + 200U);
  expectDiagnostic("PPS_EVT,v=1,seq=" + std::to_string(base_seq + 2) + ",ms=70002");
  servicePpsDiagnostics(test_ms + 200U);
  expectDiagnostic("PPS_EVT,v=1,seq=" + std::to_string(base_seq + 3) + ",ms=70003");
  assert(!pps_diagnostic_events.front());
  servicePpsDiagnostics(test_ms + 5000U);
  expectDiagnostic("PPS_DIAG,v=1,seq=" + std::to_string(base_seq + 6));
  expectDiagnostic(",fail=00,lost=3,state=2,ref=0000");
#endif
}

static void testDiagnosticVerbosity() {
  reset();
  Tunables::verbosity = 0;
  servicePpsDiagnostics(5000);
  assert(diagnostics.empty());

  // A real PPS failure transition still produces its event at Quiet.
  test_ms = 5001;
  process_pps(0);
  servicePpsDiagnostics(test_ms);
  expectDiagnostic("PPS_EVT,v=1,seq=1,ms=5001,fail=21");
  servicePpsDiagnostics(10000);
  assert(diagnostics.size() == 1);

  Tunables::verbosity = 1;
  servicePpsDiagnostics(15000);
  assert(diagnostics.size() == 2);
  expectDiagnostic("PPS_DIAG,v=1,seq=1,ms=15000,fail=21");
  Tunables::verbosity = 2;
  servicePpsDiagnostics(20000);
  assert(diagnostics.size() == 3);
  expectDiagnostic("PPS_DIAG,v=1,seq=1,ms=20000,fail=21");

  // Changing level during a locked run must preserve every measurement.
  Tunables::verbosity = 0;
  auto tick = warm();
  for (const uint8_t level : {1, 2, 0, 2}) {
    Tunables::verbosity = level;
    tick += Hz;
    feed(tick);
    assert(gFreqDiscipliner.state() == FreqDiscipliner::DiscState::DISCIPLINED);
  }
}

static void testRejectionDiagnostics() {
  const uint64_t t = warm();
  const uint32_t event_seq = pps_diagnostic_current.seq;
  const uint16_t streak = gPpsValidator.okStreak();
  feed(t + Hz - PpsValidator::kHardTicks() - 1U);
  assert(gPpsValidator.okStreak() == streak && ppsDiagnosticFailureMask() == 0);
  for (unsigned i = 1; i <= 5; ++i) feed(t + i * Hz);
  expectDiagnostic("PPS_DIAG,v=1,seq=" + std::to_string(event_seq));
  expectDiagnostic(",hg=0,rej=01");

  const uint64_t late = t + 6 * Hz + PpsValidator::kHardTicks() + 1U;
  feed(late);
  assert(gPpsValidator.isValid() && gPpsValidator.hardGlitches() == 1);
  assert(gFreqDiscipliner.state() == FreqDiscipliner::DiscState::DISCIPLINED);
  assert(pps_diagnostic_current.seq == event_seq && ppsDiagnosticFailureMask() == 0);
  for (unsigned i = 1; i <= 9; ++i) feed(late + i * Hz);
  expectDiagnostic("PPS_DIAG,v=1,seq=" + std::to_string(event_seq));
  expectDiagnostic(",hg=1,rej=03");
  assert(diagnostics.back().find(",prev=") == std::string::npos);
  assert(pps_diagnostic_events.lost() == 0);

  reset();
  servicePpsDiagnostics(5000);
  expectDiagnostic(",hg=0,rej=00");
}

#if GNSS_HAS_RECEIVER
static void testQueuedRejectionEvidence() {
  const uint64_t t = warm();
  const uint32_t event_seq = pps_diagnostic_current.seq;
  diagnostic_tx_available = false;
  const auto reference_allowed = [](bool allowed) {
    test_reference_allowed = allowed;
    process_pps(0);
    servicePpsDiagnostics(test_ms);
  };

  feed(t + Hz / 2);
  reference_allowed(false);  // Slots 1–3 hold distinct snapshots.
  reference_allowed(true);
  reference_allowed(false);
  feed(t + Hz + PpsValidator::kHardTicks() + 1U);  // HOLDOVER event cannot queue.
  assert(pps_diagnostic_current.seq == event_seq + 4 && pps_diagnostic_events.lost() == 1);

  const unsigned blocked_attempts = diagnostic_tx_attempts;
  diagnostic_tx_available = true;
  servicePpsDiagnostics(test_ms + 99);
  assert(diagnostic_tx_attempts == blocked_attempts);
  test_ms += 100;
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",rej=01,prev=00,from=2");
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",rej=00,prev=40,from=2");
  servicePpsDiagnostics(test_ms);
  expectDiagnostic(",rej=00,prev=00,from=2");
  assert(!pps_diagnostic_events.front());
  reference_allowed(true);  // The dropped event's evidence still gets recorded.
  expectDiagnostic(",rej=02,prev=40,from=3");
  assert(pps_diagnostic_current.seq == event_seq + 5 && pps_diagnostic_events.lost() == 1);
  assert(pps_diagnostic_current.rejections == 0);
}
#endif

static void testFrequencyCheckpoint() {
  reset();
  writeSucceeds = true;
  assert(!ppsCheckpointHz() && gFreqDiscipliner.slow() == Hz);
  uint64_t tick = 0;
  auto seconds = [&](unsigned count, uint32_t rate) {
    for (unsigned i = 0; i < count; ++i) {
      tick += rate;
      feed(tick);
    }
  };
  const uint32_t initial = Hz + 12;
  seconds(100, initial);
  assert(gpsStatus == GpsStatus::LOCKED);
  seconds(1100, initial);
  // A spurious extra edge restarts the clean interval even if lock survives.
  feed(tick + Hz / 4);
  seconds(1200, initial);
  assert(!saveAttempts);
  seconds(1, initial);
  assert(saveAttempts == 1 && storedHz == initial && ppsCheckpointHz() == initial);

  // A reboot and the GNSS startup reset both retain the seed but need new PPS.
  reset();
  tick = 0;
  assert(gFreqDiscipliner.fast() == initial && gFreqDiscipliner.slow() == initial);
  resetPpsRuntimeAfterSettingsChange();
  assert(gFreqDiscipliner.applied() == initial && gFreqDiscipliner.fast() == initial);
  assert(gpsStatus == GpsStatus::NO_PPS && !gPpsValidator.isValid());
  assert(!gFreqDiscipliner.lockStreak() && !gFreqDiscipliner.holdoverAgeMs());
  seconds(30, initial);
  assert(gpsStatus == GpsStatus::ACQUIRING);
  // A perfectly steady clock still fills both remaining slots, one per hour.
  seconds(3569, initial);
  assert(saveAttempts == 1 && storedCopies == 1);
  seconds(1, initial);
  assert(saveAttempts == 2 && storedCopies == 2 && storedHz == initial);
  seconds(3599, initial);
  assert(saveAttempts == 2);
  seconds(1, initial);
  assert(saveAttempts == 3 && storedCopies == 3 && storedHz == initial);
  seconds(3600, initial);
  seconds(1200, initial - 3);
  assert(saveAttempts == 3 && gFreqDiscipliner.slow() == initial - 3);

  // Loss near a due save must clear the qualifying history.
  test_ms += 3000;
  process_pps(8);
  assert(!cleanLockedEdges && gpsStatus != GpsStatus::LOCKED);
  tick += 3 * Hz;
  seconds(1200, initial - 4);
  assert(saveAttempts == 3);
  writeSucceeds = false;
  seconds(100, initial - 4);
  assert(saveAttempts == 4 && ppsCheckpointHz() == initial);
  writeSucceeds = true;
  seconds(3600, initial - 4);
  assert(saveAttempts == 5 && storedHz == initial - 4);

  // Unsigned elapsed time preserves the throttle across millis() rollover.
  lastCheckpointAttemptMs = UINT32_MAX - 15000;
  gFreqDiscipliner.reset(initial);
  checkpointLockedFrequency(lastCheckpointAttemptMs + 3599999U);
  assert(saveAttempts == 5);
  checkpointLockedFrequency(lastCheckpointAttemptMs + 3600000U);
  assert(saveAttempts == 6 && storedHz == initial);
  storedHz = 0;
  storedCopies = 0;
}

int main() {
  testFrequencyCheckpoint();
  testFreshnessDiagnostics();
  testIntervalDiagnostics();
  testStartupAndRecovery();
  testStaleBacklog();
  testDiagnosticDelivery();
  testDiagnosticVerbosity();
  testRejectionDiagnostics();
#if GNSS_HAS_RECEIVER
  testQueuedRejectionEvidence();
#endif

  // Every raw capture is emitted, including rejected extras and counter wraps.
  for (uint32_t offset : {0U, 1U, 16000U, 3200000U, 6400000U, 9600000U,
                          14400000U, 15979999U}) {
    extra_capture(offset);
    extra_capture(offset, 0xFFFFFFFFULL - 70 * Hz - Hz / 2);
  }

  uint64_t t = warm();
  for (uint32_t offset : {1U, 16000U, 6400000U, 9600000U}) feed(t + offset);
  assert(gPpsValidator.referenceTicks() == Hz);
  feed(t + Hz);
  assert(gPpsValidator.okStreak() > 60);

  // Early extras affect neither lock health nor the frequency estimate.
  reset();
  const uint64_t drifted_hz = Hz + 8000;
  for (unsigned i = 0; i <= 70; ++i) feed(i * drifted_hz);
  t = 70 * drifted_hz;
  const uint32_t old_fast = gFreqDiscipliner.fast();
  const uint32_t old_slow = gFreqDiscipliner.slow();
  assert(old_fast != Hz);
  feed(t + Hz * 4 / 10);
  feed(t + Hz * 6 / 10);
  assert(gPpsValidator.isValid());
  assert(gFreqDiscipliner.fast() == old_fast && gFreqDiscipliner.slow() == old_slow);
  feed(t + drifted_hz);
  assert(gPpsValidator.okStreak() > 60);

  reset();
  feed(0);
  feed(Hz * 4 / 10);
  for (unsigned i = 1; i <= 8; ++i) feed(i * Hz);
  assert(gPpsValidator.referenceTicks() == Hz && gPpsValidator.isValid());

  // Missing pulses and a phase jump require a plausible pair for recovery.
  t = warm();
  feed(t + 2 * Hz);
  assert(gPpsValidator.health().gap == 1);
  assert(gFreqDiscipliner.fast() == Hz && gFreqDiscipliner.slow() == Hz);
  feed(t + 3 * Hz);
  assert(gPpsValidator.okStreak() == 1);
  for (unsigned i = 4; i <= 8; ++i) feed(t + i * Hz);
  assert(gPpsValidator.isValid());

  t = warm();
  feed(t + Hz + PpsValidator::kHardTicks() + 1);
  feed(t + 2 * Hz + PpsValidator::kHardTicks() + 1);
  assert(gPpsValidator.referenceTicks() == Hz);
  assert(gPpsValidator.okStreak() == 1);

  for (int offset : {-20000, 20000}) {
    t = warm();
    feed(t + Hz + offset);
    assert(gPpsValidator.okStreak() > 1);
    assert(pps_diagnostic_current.rejections == 0);
  }

  // Freshness clears health across an outage longer than a complete wrap.
  t = warm();
  test_ms += 300000;
  process_pps(8);
  assert(!pps_primed);
  assert(gpsStatus == GpsStatus::NO_PPS); // 300s already exceeds holdover.
#if GNSS_HAS_RECEIVER
  assert(gFreqDiscipliner.state()==FreqDiscipliner::DiscState::FREE_RUN);
#endif
  feed(t + 300 * Hz);
  assert(!gPpsValidator.isValid());
  for (unsigned i = 301; i <= 310; ++i) feed(t + i * Hz);
  assert(gPpsValidator.isValid());

  t = warm();
  const uint64_t resumed = t + (1ULL << 32) - 3 * Hz;
  test_ms += 260000;
  process_pps(8);
  feed(resumed);
  feed(resumed + Hz);
  assert(gPpsValidator.okStreak() == 1);
  for (unsigned i = 2; i <= 8; ++i) feed(resumed + i * Hz);
  assert(gPpsValidator.referenceTicks() == Hz && gPpsValidator.isValid());
#if GNSS_HAS_RECEIVER
  // A stable unqualified source can establish pulse continuity from cold boot,
  // but must never drive the frequency discipliner into acquisition.
  reset();test_reference_allowed=false;
  for(unsigned i=0;i<=70;++i)feed(i*Hz);
  assert(pps_primed && gPpsValidator.isValid());
  assert(gFreqDiscipliner.state()==FreqDiscipliner::DiscState::FREE_RUN);
  assert(gpsStatus!=GpsStatus::LOCKED);

  // Source eligibility gates the discipliner only: the same stable pulse
  // stream continues through the existing interval-health algorithm.
  t=warm();const uint32_t last_fast=gFreqDiscipliner.fast();
  const uint32_t last_slow=gFreqDiscipliner.slow();
  const auto old_streak=gPpsValidator.okStreak();
  test_reference_allowed=false;
  feed(t+Hz);assert(gpsStatus==GpsStatus::HOLDOVER);
  assert(pps_primed && gPpsValidator.isValid());
  assert(gPpsValidator.okStreak()>=old_streak);
  assert(gFreqDiscipliner.fast()==last_fast && gFreqDiscipliner.slow()==last_slow);
  feed(t+2*Hz);assert(raw.back().gps_status==GpsStatus::HOLDOVER);
  assert(gPpsValidator.isValid() && pps_primed);
  const unsigned hold_s=Tunables::ppsHoldoverMsActive()/1000+3;
  for(unsigned i=3;i<=hold_s;++i)feed(t+uint64_t(i)*Hz);
  assert(gpsStatus==GpsStatus::NO_PPS);
  assert(gFreqDiscipliner.state()==FreqDiscipliner::DiscState::FREE_RUN);
  assert(gPpsValidator.isValid() && pps_primed);
  assert(gFreqDiscipliner.fast()==last_fast && gFreqDiscipliner.slow()==last_slow);

  // Requalification neither drops queued captures nor resets interval health;
  // the next valid PPS returns the discipliner to ordinary acquisition.
  t=warm();test_reference_allowed=false;feed(t+Hz);
  assert(gpsStatus==GpsStatus::HOLDOVER && gPpsValidator.isValid());
  PpsCapture queued=enqueue(t+2*Hz);
  const size_t raw_before=raw.size();const unsigned discarded_before=discarded;
  const auto streak_before=gPpsValidator.okStreak();
  test_reference_allowed=true;test_ms+=1000;process_pps(8);
  assert(queue.empty() && discarded==discarded_before && raw.size()==raw_before+1);
  assert(raw.back().seq==queued.seq && raw.back().gps_status==GpsStatus::HOLDOVER);
  assert(pps_primed && gPpsValidator.isValid() && gPpsValidator.okStreak()>=streak_before);
  assert(gFreqDiscipliner.state()==FreqDiscipliner::DiscState::ACQUIRE);

  // A settings/source reset discards pending PPS and resets only PPS state;
  // monotonic time and the ISR capture count do not restart.
  t=warm();const uint32_t previous_seen=seen, previous_time=test_ms;
  queued.seq=seen+1;queue.push_back(queued);const unsigned reset_discards=discarded;
  resetPpsRuntimeAfterSettingsChange();
  servicePpsDiagnostics(test_ms);
  assert(queue.empty() && discarded==reset_discards+1);
  assert(seen==previous_seen && test_ms==previous_time && pps_seen_prev==seen);
  assert(!pps_primed && gpsStatus==GpsStatus::NO_PPS);
  expectDiagnostic(",fail=20,lost=0,to=0");
  expectDiagnostic(",proc_age=0,dt=0,cls=255,streak=70,hg=0,rej=00,prev=00,from=2");

  // Continued foreground servicing during a long outage must expire holdover.
  t=warm();for(unsigned i=1;i<=3000;++i){test_ms+=100;process_pps(8);}
  assert(gpsStatus==GpsStatus::NO_PPS);
  assert(gFreqDiscipliner.state()==FreqDiscipliner::DiscState::FREE_RUN);
#endif

}
