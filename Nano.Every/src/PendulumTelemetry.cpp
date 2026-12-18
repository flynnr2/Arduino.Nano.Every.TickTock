#include "PendulumTelemetry.h"

#if ENABLE_TCB_LATENCY_DIAG
#include "PendulumProtocol.h"
#include "SerialParser.h"

#include <stdio.h>

namespace {

char* telemetryEmitLineBuf() {
  return tryAcquireFormatBuffer(FormatBufferOwner::PendulumCore);
}

void telemetryReleaseLineBuf() {
  releaseFormatBuffer(FormatBufferOwner::PendulumCore);
}

} // namespace

void emit_tcb_latency_trace_event(uint32_t now_ms, const TcbLatencyTraceEvent& event) {
  char* line = telemetryEmitLineBuf();
  if (!line) return;
  const char edge_code =
      (event.edge_kind == TCB_LATENCY_EDGE_TICK) ? 'T' :
      (event.edge_kind == TCB_LATENCY_EDGE_TOCK) ? 'K' : 'P';
  const int n = snprintf(line,
                         CSV_PAYLOAD_MAX,
                         "LT,m=%lu,s=%lu,t=%u,e=%c,x=%lu,l=%u,c=%u,n=%u",
                         (unsigned long)now_ms,
                         (unsigned long)event.seq_or_edge_index,
                         (unsigned int)event.tcb,
                         edge_code,
                         (unsigned long)event.edge32,
                         (unsigned int)event.latency16,
                         (unsigned int)event.cap16,
                         (unsigned int)event.cnt16);
  if (n > 0) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::PendulumCore, StatusCode::ProgressUpdate, line);
  }
  telemetryReleaseLineBuf();
}

void emit_tcb_latency_summary(uint32_t now_ms, uint32_t dropped,
                             const TcbLatencyStats (&stats)[TCB_LATENCY_CHANNELS]) {
  // Each channel can use 75 characters: 40 for keys and 35 for values.
  static_assert(CSV_PAYLOAD_MAX >= 30U + 75U * TCB_LATENCY_CHANNELS,
                "Latency summary must fit the format buffer");
  char* line = telemetryEmitLineBuf();
  if (!line) return;

  static constexpr char channels[TCB_LATENCY_CHANNELS][4] = {"t1t", "t1k", "t2p"};
  int used = snprintf(line, CSV_PAYLOAD_MAX, "LTS,m=%lu,d=%lu",
                      (unsigned long)now_ms, (unsigned long)dropped);
  for (uint8_t i = 0; used > 0 && i < TCB_LATENCY_CHANNELS; ++i) {
    const auto& bucket = stats[i];
    const char* tag = channels[i];
    const int count = snprintf(line + used, CSV_PAYLOAD_MAX - used,
        ",%s_n=%lu,%s_l=%u,%s_min=%u,%s_max=%u,%s_sp=%lu",
        tag, (unsigned long)bucket.count, tag, (unsigned int)bucket.last,
        tag, (unsigned int)(bucket.count ? bucket.min : 0U), tag,
        (unsigned int)bucket.max, tag, (unsigned long)bucket.spikes);
    used = count > 0 ? used + count : count;
  }
  if (used > 0) {
    sendStatusFromOwnedBuffer(FormatBufferOwner::PendulumCore, StatusCode::ProgressUpdate, line);
  }
  telemetryReleaseLineBuf();
}
#endif
