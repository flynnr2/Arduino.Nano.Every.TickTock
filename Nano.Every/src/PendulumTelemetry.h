#pragma once

#include "Config.h"

#if ENABLE_TCB_LATENCY_DIAG
#include "PendulumCapture.h"

void emit_tcb_latency_trace_event(uint32_t now_ms, const TcbLatencyTraceEvent& event);
void emit_tcb_latency_summary(uint32_t now_ms,
                              uint32_t dropped,
                              uint32_t tick_n, uint16_t tick_last, uint16_t tick_min, uint16_t tick_max, uint32_t tick_spikes,
                              uint32_t tock_n, uint16_t tock_last, uint16_t tock_min, uint16_t tock_max, uint32_t tock_spikes,
                              uint32_t pps_n, uint16_t pps_last, uint16_t pps_min, uint16_t pps_max, uint32_t pps_spikes);
#endif
