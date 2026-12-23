#include "Config.h"

#include <util/atomic.h>

#include "PendulumCapture.h"
#include "PendulumProtocol.h"
#include "PeriodAssembler.h"

namespace {

constexpr uint8_t PERIOD_RING_SIZE = RING_SIZE_PERIOD_RECORDS;
static_assert((PERIOD_RING_SIZE & (PERIOD_RING_SIZE - 1U)) == 0U, "PERIOD_RING_SIZE must be power-of-two for mask arithmetic");

PeriodRecord period_buf[PERIOD_RING_SIZE];
volatile uint8_t period_head = 0;
volatile uint8_t period_tail = 0;
#if ENABLE_BUFFER_DIAGNOSTICS
uint8_t periodHighWater = 0;
#endif
uint32_t period_seq = 0;
uint8_t period_state = 0;
PeriodRecord curr{};
volatile uint32_t period_emit_attempt_failures = 0;
volatile uint32_t period_transport_drops = 0;

// SRAM guardrails: rows are produced at pendulum cadence (much slower than edge ISR
// cadence), so this queue should stay compact on ATmega4809.
static_assert(sizeof(PeriodRecord) == 24U, "PeriodRecord grew unexpectedly; revisit SRAM budget");
static_assert(sizeof(period_buf) <= 256U, "Period record ring exceeds SRAM budget");

static inline uint8_t period_mask(uint8_t v) { return v & (PERIOD_RING_SIZE - 1); }

static inline void period_push(const PeriodRecord &s) {
  uint8_t n = period_mask(period_head + 1);
  const uint8_t tail = period_tail;
  if (n != tail) {
    period_buf[period_head] = s;
    period_head = n;
#if ENABLE_BUFFER_DIAGNOSTICS
    const uint8_t depth = period_mask(n - tail);
    if (depth > periodHighWater) periodHighWater = depth;
#endif
  } else {
    // Ring full under serial backpressure: preserve existing pending rows and
    // drop this newly completed row explicitly/countably.
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
      period_transport_drops++;
    }
    captureRecordPeriodDrop();
  }
}

} // namespace

bool periodAssemblerTryPeekOldest(PeriodRecord* out) {
  if (out == nullptr) {
    return false;
  }

  // Period records are produced and consumed only by the foreground loop. Capture
  // ISRs publish EdgeEvent/PpsCapture records, but never touch this ring. Take
  // the volatile queue-index snapshot atomically, then copy the large row with
  // interrupts enabled. The selected slot cannot change until this same
  // foreground caller later retires it.
  uint8_t tail_snapshot = 0U;
  bool peeked = false;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    if (period_tail != period_head) {
      tail_snapshot = period_tail;
      peeked = true;
    }
  }
  if (peeked) {
    *out = period_buf[tail_snapshot];
  }
  return peeked;
}

bool periodAssemblerRetireOldest() {
  bool retired = false;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    if (period_tail != period_head) {
      period_tail = period_mask(period_tail + 1);
      retired = true;
    }
  }
  return retired;
}

void periodAssemblerRecordEmitAttemptFailed() {
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    period_emit_attempt_failures++;
  }
}

uint32_t periodAssemblerEmitAttemptFailedCount() {
  uint32_t count = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    count = period_emit_attempt_failures;
  }
  return count;
}

uint32_t periodAssemblerTransportDropCount() {
  uint32_t count = 0;
  ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
    count = period_transport_drops;
  }
  return count;
}

void periodAssemblerReset() {
  while (periodAssemblerRetireOldest()) captureRecordPeriodDrop();
  period_state=0;
  curr=PeriodRecord{};
  ++period_seq; // Explicit continuity break; never pair across a polarity change.
}

uint8_t periodBufferHighWater() {
#if ENABLE_BUFFER_DIAGNOSTICS
  return periodHighWater;
#else
  return 0;
#endif
}

void periodAssemblerProcessEdges() {

  EdgeEvent e;
  while (captureTryPopEdge(&e)) {
    if (e.type & EDGE_GAP_BEFORE) {
      // Abandon the partial period and its sequence number. Queued complete
      // periods remain valid, and the first post-gap tick starts a fresh one.
      period_state = 0;
      e.type &= ~EDGE_GAP_BEFORE;
    }
    // Capture phases are normalised: 0 opens the beam, 1 blocks it.
    // Adjacent periods share edge4/edge0 regardless of electrical polarity.
    switch (period_state) {
      case 0:
        if (e.type == 0) {
          curr.period_seq = ++period_seq;
          curr.edge0_tcb0 = e.ticks;
          period_state = 1;
        }
        break;
      case 1:
        if (e.type == 1) {
          curr.edge1_tcb0 = e.ticks;
          period_state = 2;
        }
        break;
      case 2:
        if (e.type == 0) {
          curr.edge2_tcb0 = e.ticks;
          period_state = 3;
        }
        break;
      case 3:
        if (e.type == 1) {
          curr.edge3_tcb0 = e.ticks;
          period_state = 4;
        }
        break;
      case 4:
        if (e.type == 0) {
          curr.edge4_tcb0 = e.ticks;
          period_push(curr);
          curr.period_seq = ++period_seq;
          curr.edge0_tcb0 = e.ticks;
          period_state = 1;
        }
        break;
    }
  }
}
