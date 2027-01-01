#include <cassert>
#include <cstdio>
#include <iostream>
#include "PendulumTelemetry.h"

namespace Tunables { uint8_t verbosity = 2; }

// These checks execute extracted production functions on a host, not an MCU emulator.
#define ATOMIC_RESTORESTATE 0
#define ATOMIC_BLOCK(x) for (bool once=true; once; once=false)
static TcbLatencyTraceEvent tcbLatencyTraceBuffer[TCB_LATENCY_TRACE_RING_SIZE];
static volatile uint8_t tcbLatencyTraceHead=0, tcbLatencyTraceTail=0;
#if ENABLE_BUFFER_DIAGNOSTICS
static volatile uint8_t traceHighWater=0;
#endif
static volatile uint32_t droppedTcbLatencyTraceEvents=0;
static uint32_t tcb_latency_last_summary_ms=0;
constexpr size_t CSV_PAYLOAD_MAX=512;
static char lineBuffer[CSV_PAYLOAD_MAX];
enum class FormatBufferOwner { PendulumCore };
enum class StatusCode { ProgressUpdate };
static char* telemetryEmitLineBuf() { return lineBuffer; }
static void telemetryReleaseLineBuf() {}
static void sendStatusFromOwnedBuffer(FormatBufferOwner owner, StatusCode code, const char* line) {
  assert(owner == FormatBufferOwner::PendulumCore && code == StatusCode::ProgressUpdate);
  std::cout << line << '\n';
}
#include "latency_under_test.inc"

static void wrapEvent(uint8_t index) {
  const uint16_t latency=index < 8 ? 50+index : 100+index-8;
  tcbLatencyTracePushIsr(1, TCB_LATENCY_EDGE_TICK, index, 400000+index,
                         4000+index, 4000+index+latency, latency);
}
int main() {
  static_assert(ENABLE_TCB_LATENCY_DIAG == 1, "Exercise the production default");
  static_assert(TCB_LATENCY_TRACE_RING_SIZE == 16, "Default ring has fifteen usable slots");
  static_assert(TCB_LATENCY_SUMMARY_PERIOD_MS == 5000, "Production summary period");
  TcbLatencyTraceEvent out{};
  assert(!captureTryPopTcbLatencyTrace(nullptr));
  assert(!captureTryPopTcbLatencyTrace(&out));
  tcbLatencyTracePushIsr(1, TCB_LATENCY_EDGE_TICK, 11, 100001, 1000, 1020, 20);
  tcbLatencyTracePushIsr(1, TCB_LATENCY_EDGE_TOCK, 22, 200002, 2000, 2200, 200);
  tcbLatencyTracePushIsr(2, TCB_LATENCY_EDGE_PPS, 33, 300003, 3000, 3040, 40);
  tcbLatencyTracePushIsr(1, TCB_LATENCY_EDGE_TICK, 44, 100004, 1000, 1161, 161);
  tcbLatencyTracePushIsr(1, TCB_LATENCY_EDGE_TOCK, 55, 200005, 2000, 2159, 159);
  tcbLatencyTracePushIsr(2, TCB_LATENCY_EDGE_PPS, 66, 300006, 3000, 3160, 160);
  processTcbLatencyDiagnostics(100);
  assert(tcbLatencyTraceTail == TCB_LATENCY_BUDGET_PER_LOOP);
  processTcbLatencyDiagnostics(100);
  assert(!captureTryPopTcbLatencyTrace(&out));
  processTcbLatencyDiagnostics(4999);
  processTcbLatencyDiagnostics(5000);
  processTcbLatencyDiagnostics(10000);

  // The shared ring discards new events at capacity, preserving all earlier fields.
  for (uint8_t i=0; i<18; ++i)
    tcbLatencyTracePushIsr(i%2+1, i%3, 100+i, 500000+i, 5000+i, 5020+i, 20+i);
  assert(captureDroppedTcbLatencyTraceEvents() == 3);
  for (uint8_t i=0; i<15; ++i) {
    assert(captureTryPopTcbLatencyTrace(&out));
    assert(out.seq_or_edge_index == 100U+i && out.edge32 == 500000U+i);
    assert(out.cap16 == 5000+i && out.cnt16 == 5020+i && out.latency16 == 20+i);
    assert(out.tcb == i%2+1 && out.edge_kind == i%3);
  }
  assert(!captureTryPopTcbLatencyTrace(&out));
  processTcbLatencyDiagnostics(15000);

  // Interleaved pops and pushes cross the circular boundary without loss/reordering.
  for (uint8_t i=0; i<8; ++i) wrapEvent(i);
  for (uint8_t i=0; i<5; ++i) {
    assert(captureTryPopTcbLatencyTrace(&out));
    assert(out.seq_or_edge_index == i && out.latency16 == 50+i);
  }
  for (uint8_t i=8; i<16; ++i) wrapEvent(i);
  assert(captureDroppedTcbLatencyTraceEvents() == 3);
  processTcbLatencyDiagnostics(19999);
  processTcbLatencyDiagnostics(19999);
  processTcbLatencyDiagnostics(20000);
  assert(!captureTryPopTcbLatencyTrace(&out));
  processTcbLatencyDiagnostics(25000);

  TcbLatencyStats maxStats[TCB_LATENCY_CHANNELS];
  for (auto& bucket : maxStats) {
    bucket.count=UINT32_MAX;
    bucket.last=bucket.min=bucket.max=UINT16_MAX;
    bucket.spikes=UINT32_MAX;
  }
  emit_tcb_latency_summary(UINT32_MAX,UINT32_MAX,maxStats);

  // The wire output must contain neither a spike nor a summary below Full.
  Tunables::verbosity = 1;
  tcbLatencyTracePushIsr(1, TCB_LATENCY_EDGE_TICK, 17, 100000, 1000, 1200, 200);
  processTcbLatencyDiagnostics(30000);
  Tunables::verbosity = 0;
  tcbLatencyTracePushIsr(1, TCB_LATENCY_EDGE_TICK, 18, 100000, 1000, 1200, 200);
  processTcbLatencyDiagnostics(35000);
}
