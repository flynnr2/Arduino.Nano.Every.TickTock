#pragma once

#include "Config.h"

#if ENABLE_TCB_LATENCY_DIAG
#include "PendulumCapture.h"

struct TcbLatencyStats {
  uint32_t count = 0;
  uint16_t last = 0;
  uint16_t min = UINT16_MAX;
  uint16_t max = 0;
  uint32_t spikes = 0;
};

constexpr uint8_t TCB_LATENCY_CHANNELS=3;
void emit_tcb_latency_trace_event(uint32_t now_ms, const TcbLatencyTraceEvent& event);
void emit_tcb_latency_summary(uint32_t now_ms, uint32_t dropped,
                             const TcbLatencyStats (&stats)[TCB_LATENCY_CHANNELS]);
#endif
