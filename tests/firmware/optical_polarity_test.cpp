#include <cassert>
#include <cstdint>
#include "PendulumCapture.h"
#include "PeriodAssembler.h"
#include "OpticalPolarity.h"
#include <util/atomic.h>

// Register simulation: production control, ISR and queue logic are included below.
struct Timer { uint8_t CTRLA, CTRLB, EVCTRL, INTCTRL, INTFLAGS; uint16_t CNT, CCMP; };
static Timer TCB0{}, TCB1{}, TCB2{};
constexpr uint8_t TCB_CAPT_bm=1, TCB_EDGE_bm=2, TCB_CNTMODE_CAPT_gc=3;
constexpr uint8_t EVCTRL_CAPTURE_EDGE_LOW_TO_HIGH=4, EVCTRL_CAPTURE_EDGE_HIGH_TO_LOW=6, TCB1_ENABLE=8;
#define ISR(v) void v()
#define TCB1_INT_vect tcb1Isr
#define _SFR_MEM_ADDR(x) 0
namespace Tunables { uint8_t opticalBlockedHigh=1; }
enum Tcb1CaptureSide : uint8_t { TCB1_CAPTURE_SIDE_TICK=0, TCB1_CAPTURE_SIDE_TOCK=1 };
static volatile uint8_t tcb1CaptureSide=0;
static volatile uint8_t TCB1_EVCTRL_FOR_NEXT_SIDE[2]={6,4};
static EdgeEvent evbuf[CAPTURE_EDGE_BUFFER_SIZE];
static volatile uint8_t ev_head=0, ev_tail=0;
#if ENABLE_BUFFER_DIAGNOSTICS
static volatile uint8_t irHighWater=0;
#endif
static volatile uint32_t droppedIrEvents=0;
static bool captureHardwareInitialized=true;
struct CaptureMathResult { uint32_t now32; uint16_t latency16; uint32_t edge32; };
template <uint16_t, uint8_t> CaptureMathResult capture_math_from_regs_isr_only(uint16_t ccmp) {
  return {ccmp, 0, ccmp};
}
static void droppedIrEvents_inc_isr() { ++droppedIrEvents; }
static uint32_t droppedRows=0;
void captureRecordPeriodDrop() { ++droppedRows; }
#include "optical_under_test.inc"

static void edge(uint16_t tick, bool rising) {
  assert((TCB1.EVCTRL & TCB_EDGE_bm) == (rising ? 0 : TCB_EDGE_bm));
  TCB1.INTFLAGS=TCB_CAPT_bm; TCB1.CCMP=tick; tcb1Isr();
}
static void cycle(uint16_t first, bool blockedHigh) {
  for (uint8_t n=0; n<5; ++n) {
    edge(first+n*10, opticalEdgeRising(blockedHigh,n%2));
    periodAssemblerProcessEdges();
  }
}
int main() {
  TCB0={11,12,13,14,15,1234,5678}; TCB2={21,22,23,24,25,2345,6789};
  const Timer original0=TCB0, original2=TCB2;
  for (uint8_t high=0; high<2; ++high) {
    Tunables::opticalBlockedHigh=high;
    tcb1_init_IR_capt();
    assert((TCB1.EVCTRL & TCB_EDGE_bm)==(high ? TCB_EDGE_bm : 0));
    captureResetOptical(); periodAssemblerReset();
    cycle(100+high*100, high);
    PeriodRecord row{}; assert(periodAssemblerTryPeekOldest(&row));
    assert(row.edge0_tcb0==100+high*100 && row.edge1_tcb0==110+high*100);
    assert(row.edge2_tcb0==120+high*100 && row.edge3_tcb0==130+high*100 && row.edge4_tcb0==140+high*100);
    assert(periodAssemblerRetireOldest());
  }
  // Leave a partial frame, a completed frame and an unprocessed edge at the boundary.
  captureResetOptical(); periodAssemblerReset();
  cycle(400,true);
  PeriodRecord before{}; assert(periodAssemblerTryPeekOldest(&before));
  edge(450,true); periodAssemblerProcessEdges();
  edge(460,false);
  const auto oldIrDrops=droppedIrEvents, oldRowDrops=droppedRows;
  Tunables::opticalBlockedHigh=0; captureResetOptical(); periodAssemblerReset();
  assert(droppedIrEvents==oldIrDrops+1 && droppedRows==oldRowDrops+1);
  PeriodRecord row{}; assert(!periodAssemblerTryPeekOldest(&row));
  cycle(500,false);
  assert(periodAssemblerTryPeekOldest(&row));
  assert(row.edge0_tcb0==500 && row.edge4_tcb0==540);
  assert(row.period_seq > before.period_seq + 1);
  assert(TCB0.CTRLA==original0.CTRLA && TCB0.CNT==original0.CNT && TCB0.INTFLAGS==original0.INTFLAGS);
  assert(TCB2.CTRLA==original2.CTRLA && TCB2.CNT==original2.CNT && TCB2.INTFLAGS==original2.INTFLAGS);
}
