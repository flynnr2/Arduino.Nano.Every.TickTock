#include <cassert>
#include <cstdlib>
#include "CaptureInit.h"
#include "CaptureEvctrl.h"
#include "PeriodAssembler.h"
namespace Tunables { uint8_t opticalBlockedHigh = 1; }
#include "capture_under_test.inc"

FakeTcb TCB0, TCB1, TCB2;
FakeEvsys EVSYS{};
uint8_t SREG = 0x80;

// A physical transition fires only when the real init/ISR register writes arm
// its polarity. Do not inject semantic EdgeEvents: that masked the startup bug.
static bool transition(uint32_t ticks, bool rising) {
  if (((TCB1.EVCTRL & TCB_EDGE_bm) == 0) != rising) return false;
  const uint32_t filtered = ticks + captureFilterDelayTicks(TCB1.EVCTRL);
  const uint32_t sample = filtered + 10;
  const uint32_t tcb0Sample = sample - CAPTURE_SAMPLE_SKEW_TICKS;
  tcb0Ovf = tcb0Sample >> 16;
  TCB0.CNT = static_cast<uint16_t>(tcb0Sample);
  TCB0.INTFLAGS = 0;
  TCB1.CCMP = static_cast<uint16_t>(filtered);
  TCB1.CNT = static_cast<uint16_t>(sample);
  TCB1.INTFLAGS = TCB_CAPT_bm;
  TCB1_INT_vect();
  return true;
}

static void expectPeaks(uint8_t expectedIr, uint8_t expectedPps, uint8_t expectedTrace) {
  uint8_t ir = UINT8_MAX, pps = UINT8_MAX, trace = UINT8_MAX;
  captureBufferHighWater(ir, pps, trace);
  assert(ir == (ENABLE_BUFFER_DIAGNOSTICS ? expectedIr : 0));
  assert(pps == (ENABLE_BUFFER_DIAGNOSTICS ? expectedPps : 0));
  assert(trace == (ENABLE_BUFFER_DIAGNOSTICS ? expectedTrace : 0));
}

static void exerciseQueuePeaks() {
  captureResetAndReinit();
  const auto pushIr = [](uint16_t index) {
    assert(transition(120000U + index * 16U, (TCB1.EVCTRL & TCB_EDGE_bm) == 0));
  };
  for (uint8_t i = 0; i < 12; ++i) pushIr(i);
  for (uint8_t i = 0; i < 6; ++i) {
    EdgeEvent edge{};
    TcbLatencyTraceEvent trace{};
    assert(captureTryPopEdge(&edge));
    assert(captureTryPopTcbLatencyTrace(&trace));
  }
  for (uint8_t i = 0; i < 5; ++i) ppsData_push_isr(i, 0, 0, 0, 0);
  for (uint8_t i = 0; i < 3; ++i) {
    PpsCapture pps{};
    assert(captureTryPopPps(&pps) && pps.seq == i);
  }
  expectPeaks(12, 5, 12);

  // The producer head wraps before reaching full occupancy again.
  for (uint8_t i = 12; i < 38; ++i) pushIr(i);
  for (uint8_t i = 5; i < 11; ++i) ppsData_push_isr(i, 0, 0, 0, 0);
  expectPeaks(31, 7, 15);
  assert(captureDroppedIrEvents() == 1);
  assert(captureDroppedPpsEvents() == 1);
  assert(captureDroppedTcbLatencyTraceEvents() == 17);

  captureResetOptical();
  captureDiscardPendingPps();
  expectPeaks(31, 7, 15);
  captureResetAndReinit();
  expectPeaks(31, 7, 15);
  assert(captureDroppedIrEvents() == 0);
  assert(captureDroppedPpsEvents() == 0);
  assert(captureDroppedTcbLatencyTraceEvents() == 0);
}

static void exerciseIrGap(uint8_t droppedEdges) {
  periodAssemblerReset();
  captureResetAndReinit();
  const auto ticks = [](uint8_t index) { return 120000U + index * 16U; };
  const auto pushIr = [&](uint8_t index) {
    assert(transition(ticks(index), (TCB1.EVCTRL & TCB_EDGE_bm) == 0));
  };

  // Start the full ring with an unused tock, so it can be drained to free one
  // slot while every pre-gap period remains queued ahead of the marker.
  EdgeEvent unused{};
  pushIr(0);
  assert(captureTryPopEdge(&unused) && unused.type == 0);
  for (uint8_t i = 1; i < CAPTURE_EDGE_BUFFER_SIZE; ++i) pushIr(i);
  const uint8_t firstRetained = CAPTURE_EDGE_BUFFER_SIZE + droppedEdges;
  for (uint8_t i = CAPTURE_EDGE_BUFFER_SIZE; i < firstRetained; ++i) pushIr(i);
  assert(captureDroppedIrEvents() == droppedEdges);
  assert(captureTryPopEdge(&unused) && unused.type == 1);
  pushIr(firstRetained);
  periodAssemblerProcessEdges();

  uint32_t lastSequence = 0;
  PeriodRecord row{};
  for (uint8_t i = 2; i + 4U < CAPTURE_EDGE_BUFFER_SIZE; i += 4) {
    assert(periodAssemblerTryPeekOldest(&row));
    if (lastSequence) assert(row.period_seq == lastSequence + 1);
    lastSequence = row.period_seq;
    assert(row.edge0_tcb0 == ticks(i) && row.edge1_tcb0 == ticks(i + 1));
    assert(row.edge2_tcb0 == ticks(i + 2) && row.edge3_tcb0 == ticks(i + 3));
    assert(row.edge4_tcb0 == ticks(i + 4));
    assert(periodAssemblerRetireOldest());
  }
  assert(!periodAssemblerTryPeekOldest(&row));

  const uint8_t firstTick = firstRetained + (firstRetained & 1U);
  for (uint8_t i = firstRetained + 1; i <= firstTick + 4U; ++i) {
    pushIr(i);
    periodAssemblerProcessEdges();
    if (i < firstTick + 4U) assert(!periodAssemblerTryPeekOldest(&row));
  }
  assert(periodAssemblerTryPeekOldest(&row));
  assert(row.period_seq == lastSequence + 2);
  assert(row.edge0_tcb0 == ticks(firstTick) && row.edge1_tcb0 == ticks(firstTick + 1));
  assert(row.edge2_tcb0 == ticks(firstTick + 2) && row.edge3_tcb0 == ticks(firstTick + 3));
  assert(row.edge4_tcb0 == ticks(firstTick + 4));
  assert(periodAssemblerRetireOldest());
  assert(!periodAssemblerTryPeekOldest(&row));
  assert(captureDroppedPeriodRecords() == 0);
}

static void exerciseExtendedTimebase() {
  constexpr uint64_t oldLimit = UINT64_C(1) << 48;
  const auto checkTime = [](uint64_t expected) {
    assert(tcb0NowCoherent64() == expected);
    assert(tcb0NowCoherentMainLoop() == static_cast<uint32_t>(expected));
  };
  const auto serviceOverflow = [] {
    TCB0_INT_vect();
    assert(TCB0.INTFLAGS == TCB_CAPT_bm);
    TCB0.INTFLAGS = 0;  // Emulate hardware write-one-to-clear.
  };

  tcb0WrapDetected = UINT16_MAX;
  tcb0Ovf = UINT16_MAX - 1U;
  TCB0.CNT = 7;
  TCB0.INTFLAGS = TCB_CAPT_bm;
  checkTime(oldLimit - 65536U + 7);
  serviceOverflow();
  assert(tcb0WrapDetected == UINT16_MAX && tcb0Ovf == UINT16_MAX);
  checkTime(oldLimit - 65536U + 7);

  TCB0.CNT = UINT16_MAX;
  checkTime(oldLimit - 1);
  TCB0.CNT = 3;
  TCB0.INTFLAGS = TCB_CAPT_bm;
  checkTime(oldLimit + 3);
  checkTime(oldLimit + 3);
  assert(tcb0WrapDetected == UINT16_MAX && tcb0Ovf == UINT16_MAX);
  serviceOverflow();
  assert(tcb0WrapDetected == 65536UL && tcb0Ovf == 0);
  checkTime(oldLimit + 3);

  captureMarkHardwareInitialized();
  captureResetAndReinit();
  TCB0.INTFLAGS = 0;  // Emulate hardware write-one-to-clear.
  checkTime(0);
}

int main(int argc, char** argv) {
  assert(argc == 4);
  const bool reinit = std::atoi(argv[1]) != 0;
  const bool initiallyBlocked = std::atoi(argv[2]) != 0;
  const bool blockedHigh = std::atoi(argv[3]) != 0;
  Tunables::opticalBlockedHigh = blockedHigh;
  const bool exitRising = !blockedHigh;
  const uint8_t exitEvctrl = exitRising ? EVCTRL_CAPTURE_EDGE_LOW_TO_HIGH : EVCTRL_CAPTURE_EDGE_HIGH_TO_LOW;
  const uint8_t entryEvctrl = exitRising ? EVCTRL_CAPTURE_EDGE_HIGH_TO_LOW : EVCTRL_CAPTURE_EDGE_LOW_TO_HIGH;
  captureResetAndReinit();  // Software-only reset before setup.
  expectPeaks(0, 0, 0);
  tcb0_init_free_running();
  tcb1_init_IR_capt();
  tcb2_init_PPS_capt();
  assert(TCB1.EVCTRL == exitEvctrl);
  if (reinit) {
    captureMarkHardwareInitialized();
    assert(transition(20, exitRising));
    assert(transition(60, !exitRising));
    assert(transition(80, exitRising));  // Leave capture armed for beam entry.
    assert(TCB1.EVCTRL == entryEvctrl);
    captureResetAndReinit();
    assert(TCB1.EVCTRL == exitEvctrl);
    assert(TCB0.CNT == 0 && TCB1.CNT == 0 && TCB2.CNT == 0);
    assert(TCB1.CTRLA == TCB1_ENABLE && TCB1.INTCTRL == TCB_CAPT_bm);
    assert(SREG == 0x80);
    EdgeEvent discarded{};
    assert(!captureTryPopEdge(&discarded));
    expectPeaks(3, 0, 3);
  }
  TcbLatencyTraceEvent trace{};
  assert(!captureTryPopTcbLatencyTrace(&trace));
  // Start with the beam either open or blocked. An entry before the initial
  // exit must be ignored by hardware, with no incorrectly labelled first edge.
  if (!initiallyBlocked) assert(!transition(99000, !exitRising));
  const uint32_t edges[] = {100000, 107000, 107500, 115000, 115500};
  for (unsigned i = 0; i < 5; ++i) {
    assert(transition(edges[i], (i & 1U) ? !exitRising : exitRising));
    assert(captureTryPopTcbLatencyTrace(&trace));
    assert(trace.tcb == 1 && trace.seq_or_edge_index == i + 1);
    assert(trace.edge_kind == ((i & 1U) ? TCB_LATENCY_EDGE_TOCK : TCB_LATENCY_EDGE_TICK));
    assert(trace.edge32 == edges[i]);
    assert(trace.cap16 == static_cast<uint16_t>(edges[i] + 4));
    assert(trace.latency16 == 10);
    assert(!captureTryPopTcbLatencyTrace(&trace));
    periodAssemblerProcessEdges();
  }
  PeriodRecord row{};
  assert(periodAssemblerTryPeekOldest(&row));
  assert(row.period_seq == 1);
  assert(row.edge0_tcb0 == edges[0] && row.edge1_tcb0 == edges[1]);
  assert(row.edge2_tcb0 == edges[2] && row.edge3_tcb0 == edges[3]);
  assert(row.edge4_tcb0 == edges[4]);
  // Both first-row blocked intervals are short; the former mismatch stretched
  // the first one across almost an entire swing.
  assert(row.edge2_tcb0 - row.edge1_tcb0 == 500);
  assert(row.edge4_tcb0 - row.edge3_tcb0 == 500);
  exerciseQueuePeaks();
  exerciseIrGap(1);
  exerciseIrGap(2);
  exerciseExtendedTimebase();
}
