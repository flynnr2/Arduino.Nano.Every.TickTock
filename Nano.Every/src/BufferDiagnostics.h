#pragma once
#include <stdint.h>
#include "BufferDiagnosticsConfig.h"

#if ENABLE_BUFFER_DIAGNOSTICS
void bufferDiagnosticsReportAfterLoop();
#else
inline void bufferDiagnosticsReportAfterLoop() {}
#endif
uint8_t ppsDiagnosticBufferHighWater();
uint8_t referenceBufferHighWater();
void referenceFrameHighWater(uint16_t& ubxRx, uint8_t& ubxTx, uint8_t& pmtkRx);
