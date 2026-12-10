#include <cassert>
#include <deque>
#include "DiagnosticEventQueue.h"
#include "PendulumCapture.h"
#include "PeriodAssembler.h"

static std::deque<EdgeEvent> edges;
static uint32_t dropped = 0;
bool captureTryPopEdge(EdgeEvent* out) {
  if (edges.empty()) return false;
  *out = edges.front();
  edges.pop_front();
  return true;
}
void captureRecordPeriodDrop() { ++dropped; }
static void feed(uint32_t tick, uint8_t type) {
  edges.push_back(EdgeEvent{tick, type});
  periodAssemblerProcessEdges();
}
int main() {
  DiagnosticEventQueue<uint8_t, 2> events;
  assert(events.highWater() == 0);
  auto* reserved = events.append();
  assert(reserved != nullptr);
  *reserved = 10;
  assert(events.highWater() == (ENABLE_BUFFER_DIAGNOSTICS ? 1 : 0));
  assert(events.push(11));
  assert(!events.push(12) && events.lost() == 1 && *events.front() == 10);
  events.pop();
  assert(events.push(13) && *events.front() == 11);
  events.pop();
  assert(*events.front() == 13);
  events.pop();
  assert(!events.front() && events.highWater() == (ENABLE_BUFFER_DIAGNOSTICS ? 2 : 0));

  static_assert(sizeof(PeriodRecord) == 6 * sizeof(uint32_t), "Capture boundaries only");
  assert(periodBufferHighWater() == 0);
  PeriodRecord row{};
  assert(!periodAssemblerTryPeekOldest(&row));
  assert(!periodAssemblerTryPeekOldest(nullptr));
  feed(50, 1); // Ignore the wrong initial polarity.
  const uint32_t start = UINT32_MAX - 15;
  feed(start, 0);
  feed(start + 4, 1);
  feed(start + 8, 0);
  feed(start + 12, 1);
  assert(!periodAssemblerTryPeekOldest(&row));
  feed(start + 20, 0); // Counter wrap is preserved exactly.
  assert(periodAssemblerTryPeekOldest(&row));
  assert(periodBufferHighWater() == (ENABLE_BUFFER_DIAGNOSTICS ? 1 : 0));
  assert(row.period_seq == 1 && row.edge0_tcb0 == start && row.edge4_tcb0 == 4);
  assert(row.edge1_tcb0 == start + 4 && row.edge2_tcb0 == start + 8 && row.edge3_tcb0 == start + 12);
  periodAssemblerRecordEmitAttemptFailed();
  PeriodRecord again{};
  assert(periodAssemblerTryPeekOldest(&again));
  assert(again.period_seq == row.period_seq && again.edge4_tcb0 == row.edge4_tcb0);
  assert(periodAssemblerEmitAttemptFailedCount() == 1);
  assert(periodAssemblerRetireOldest());
  assert(!periodAssemblerRetireOldest());

  // Keep the oldest row under backpressure and count newly completed losses.
  for (uint32_t n = 0; n < 9; ++n) {
    const uint32_t base = 4 + n * 20;
    feed(base + 4, 1); feed(base + 8, 0); feed(base + 12, 1); feed(base + 20, 0);
  }
  assert(dropped == 2 && periodAssemblerTransportDropCount() == 2);
  assert(periodBufferHighWater() == (ENABLE_BUFFER_DIAGNOSTICS ? 7 : 0));
  for (uint32_t n = 0; n < 7; ++n) {
    assert(periodAssemblerTryPeekOldest(&row));
    assert(row.period_seq == n + 2);
    assert(row.edge0_tcb0 == 4 + n * 20);
    assert(row.edge4_tcb0 == row.edge0_tcb0 + 20);
    assert(periodAssemblerRetireOldest());
  }
  assert(!periodAssemblerTryPeekOldest(&row));
  feed(188, 1); feed(192, 0); feed(196, 1); feed(204, 0);
  assert(periodAssemblerTryPeekOldest(&row));
  assert(row.period_seq == 11 && row.edge0_tcb0 == 184);
  periodAssemblerReset();
  assert(!periodAssemblerTryPeekOldest(&row));
  assert(dropped == 3 && periodAssemblerTransportDropCount() == 2);
  assert(periodBufferHighWater() == (ENABLE_BUFFER_DIAGNOSTICS ? 7 : 0));
}
